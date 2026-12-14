"""Tail entries and causal next-session exits use an isolated paper ledger."""
from datetime import datetime
from pathlib import Path
import shutil
from types import SimpleNamespace
import uuid

import pytest

import db
import paper_trader as pt


CODE = "sh.600519"


def _time(value):
    return datetime.fromisoformat(value).replace(tzinfo=pt._CHINA_TZ)


@pytest.fixture
def tail_env(monkeypatch):
    directory = Path(__file__).resolve().parents[1] / ".pytest_tmp" / uuid.uuid4().hex
    directory.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", directory / "tail.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    manager = pt.PaperTradingManager()
    monkeypatch.setattr(pt, "_MANAGER", manager)
    env = SimpleNamespace(now=_time("2026-12-11 14:45:00"), price=10., patch={}, manager=manager, scans=0)
    monkeypatch.setattr(pt, "_now_cn", lambda: env.now)
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})
    monkeypatch.setattr(pt, "send_wechat_notify", lambda *a, **kw: pytest.fail("test sent a notification"))

    def quotes(codes, live=True):
        return {code: {**dict(price=env.price, pctChg=2., date=env.now.date().isoformat(),
                             quote_ts=env.now.strftime("%Y%m%d%H%M%S"), source="腾讯行情", tradable=True,
                             limit_up=15., limit_down=7.), **env.patch} for code in codes}

    monkeypatch.setattr(manager, "_latest_prices_for", quotes)
    env.quotes = quotes
    env.item = dict(code=CODE, name="测试标的", score=110., strategies=["测试策略"], amount_yi=3.,
                    strategy_main="测试策略", reason="测试信号", stop_loss=8., take_profit=None,
                    draw_note="", signal_date="2026-12-11", score_components=[])

    def picks(**kwargs):
        env.scans += 1
        return {"date": env.now.date().isoformat(), "items": [dict(env.item)]}

    monkeypatch.setattr(pt, "select_good_stocks", picks)
    monkeypatch.setattr(manager, "refresh_picks", picks)
    # Entry timing and accounting are under test; selection approval has its own suite.
    monkeypatch.setattr(pt, "_buy_approval", lambda item, quote, cfg, cash, remaining:
                        pt._size_buy(quote["price"], cfg, cash, remaining, item["stop_loss"], None,
                                     quote["limit_up"], quote["limit_down"], code=item["code"]))
    pt.save_config({"enabled": True, "tail_nextday_enabled": True, "tail_buy_start": "14:45",
                    "tail_buy_end": "14:55", "tail_profit_activate_pct": 2., "tail_profit_drawdown_pct": 1.,
                    "tail_exit_time": "14:50", "tail_reserve_slots": 0, "tail_reserve_cash_pct": 0.,
                    "max_positions": 1, "min_score": 1,
                    "initial_cash": 100000., "slippage_bps": 0., "trailing_activate_pct": 8.,
                    "trailing_drop_pct": 2.5, "notify_enabled": False})
    try:
        yield env
    finally:
        db._invalidate_status_cache()
        shutil.rmtree(directory, ignore_errors=True)


def _seed_position(*, plan="", day="2026-12-11", code=CODE):
    db.paper_account_get()
    pos = dict(code=code, name="测试标的", shares=100, cost_price=10., buy_fee=5.01,
               buy_date=day, buy_strategy="测试策略", high_water=10., stop_loss=8., take_profit=None,
               exit_plan=plan)
    trade = dict(code=code, name=pos["name"], shares=100, price=10., amount=1000., fee=5.01,
                 trade_date=day, trade_time="14:45:00")
    db.paper_execute_buy(pos, trade, round(db.paper_account_get()["cash"] - 1005.01, 2))
    return pos


def test_legacy_position_migration_preserves_the_existing_ledger(tail_env, monkeypatch):
    _seed_position()
    before = (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    with db.connect() as conn:
        conn.execute("ALTER TABLE paper_positions DROP COLUMN exit_plan")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._init_cache()
    assert before == (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())


@pytest.mark.parametrize("clock, expected", [("14:44:59", False), ("14:45:00", True),
                                             ("14:54:59", True), ("14:55:00", False)])
def test_tail_entry_window_is_half_open_in_shared_cycle(tail_env, clock, expected):
    tail_env.now = _time("2026-12-11 " + clock)
    tail_env.manager.run_cycle(manual=True, mode="tail")
    positions = db.paper_positions_load()
    assert bool(positions) is expected
    assert len(db.paper_trades_load()) == int(expected)
    if expected:
        assert positions[0]["exit_plan"]


@pytest.mark.parametrize("clock, stamp", [("14:45:00", "20261211144459"),
                                         ("14:46:00", "20261211144544")])
def test_tail_entry_rejects_quote_before_window_or_older_than_15_seconds(tail_env, clock, stamp):
    tail_env.now = _time("2026-12-11 " + clock)
    tail_env.patch["quote_ts"] = stamp
    tail_env.manager.run_cycle(manual=True, mode="tail")
    assert not db.paper_positions_load() and not db.paper_trades_load()


def test_tail_entry_rechecks_window_after_slow_stock_scan(tail_env, monkeypatch):
    tail_env.now = _time("2026-12-11 14:54:59")
    def slow_scan(**kwargs):
        tail_env.now = _time("2026-12-11 14:55:00")
        return {"date": "2026-12-11", "items": [tail_env.item]}
    monkeypatch.setattr(pt, "select_good_stocks", slow_scan)
    tail_env.manager.run_cycle(manual=True, mode="tail")
    assert not db.paper_positions_load() and not db.paper_trades_load()


def test_tail_buy_cannot_sell_or_arm_peak_on_entry_day(tail_env):
    initial_plan = pt._new_tail_exit_plan(pt.get_config())
    _seed_position(plan=initial_plan)
    for clock, price in [("14:46:00", 11.), ("14:51:00", 10.5)]:
        tail_env.now, tail_env.price = _time("2026-12-11 " + clock), price
        tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    pos, = db.paper_positions_load()
    assert pos["exit_plan"] == initial_plan
    assert len(db.paper_trades_load()) == 1


def test_next_session_observed_peak_survives_restart_and_parameter_changes(tail_env, monkeypatch):
    _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:00"), 10.4
    tail_env.patch["high"] = 99.  # A daily/earlier high must not manufacture an observed peak.
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    assert len(db.paper_trades_load()) == 1
    persisted_plan = db.paper_positions_load()[0]["exit_plan"]
    assert persisted_plan

    # Changing defaults must not rewrite an existing exit plan.
    pt.save_config({"tail_profit_activate_pct": 30.,
                    "tail_profit_drawdown_pct": 10., "tail_exit_time": "14:56"})
    manager = pt.PaperTradingManager()
    monkeypatch.setattr(manager, "_latest_prices_for", tail_env.quotes)
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:05"), 10.29
    manager.run_cycle(allow_buy=False, mode="tail")
    assert not db.paper_positions_load()
    sell, buy = db.paper_trades_load()
    assert buy["action"] == "BUY" and sell["action"] == "SELL" and sell["price"] == 10.29
    assert sell["trade_date"] == "2026-12-14"
    assert sell["pnl"] == pytest.approx(1029. - pt.calc_sell_fee(1029., pt.get_config()) - 1005.01)
    manager.run_cycle(allow_buy=False, mode="tail")
    assert len(db.paper_trades_load()) == 2


@pytest.mark.parametrize("clock, expected_sell", [("14:49:59", False), ("14:50:00", True)])
def test_next_session_deadline_exits_even_without_profit(tail_env, clock, expected_sell):
    _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    tail_env.now, tail_env.price = _time("2026-12-14 " + clock), 9.9
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    assert bool(db.paper_positions_load()) is not expected_sell
    assert len(db.paper_trades_load()) == (2 if expected_sell else 1)


@pytest.mark.parametrize("patch", [{"quote_ts": "20261214093444"}, {"source": "本地日线"},
                                   {"quote_ts": None}, {"tradable": False}])
def test_tail_exit_requires_a_fresh_verified_quote(tail_env, patch):
    _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:00"), 10.4
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    before = db.paper_positions_load()[0]["exit_plan"]
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:05"), 10.2
    tail_env.patch.update(patch)
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    assert len(db.paper_trades_load()) == 1
    assert db.paper_positions_load()[0]["exit_plan"] == before


@pytest.mark.parametrize("stamp", ["20261214093504", "20261214093505"])
def test_tail_exit_rejects_older_or_conflicting_same_timestamp_quote(tail_env, stamp):
    _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:05"), 10.4
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    before = db.paper_positions_load()[0]["exit_plan"]
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:10"), 10.2
    tail_env.patch["quote_ts"] = stamp
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    assert len(db.paper_trades_load()) == 1
    assert db.paper_positions_load()[0]["exit_plan"] == before


def test_missed_deadline_retries_after_limit_down_at_next_tradable_quote(tail_env):
    _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    tail_env.now, tail_env.price = _time("2026-12-14 14:50:00"), 7.
    tail_env.patch.update(pctChg=-10., limit_down=7.)
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    assert len(db.paper_trades_load()) == 1
    tail_env.now, tail_env.price = _time("2026-12-15 09:35:00"), 9.9
    tail_env.patch.clear()
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    assert not db.paper_positions_load() and len(db.paper_trades_load()) == 2


def test_existing_ordinary_position_keeps_normal_exit_rules(tail_env):
    _seed_position()
    tail_env.now, tail_env.price = _time("2026-12-14 14:50:00"), 10.1
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    pos, = db.paper_positions_load()
    assert pos["exit_plan"] == "" and len(db.paper_trades_load()) == 1


def test_manual_buy_is_not_restricted_to_tail_window_or_tagged(tail_env):
    tail_env.now = _time("2026-12-11 10:00:00")
    ok, message = tail_env.manager.manual_buy(CODE)
    assert ok, message
    pos, = db.paper_positions_load()
    assert pos["exit_plan"] == "" and len(db.paper_trades_load()) == 1


def test_ordinary_replay_is_independent_of_tail_switch(tail_env, monkeypatch):
    import json
    def replay(days, config_json, *args):
        cfg = json.loads(config_json)
        assert cfg["tail_nextday_enabled"] is False
        assert cfg["strategies"] == pt.get_config()["strategies"]
        return {"ordinary": True}
    monkeypatch.setattr(pt, "_completed_market_day", lambda: "2026-12-10")
    monkeypatch.setattr(pt, "_run_backtest_cached", replay)
    assert pt.run_backtest(days=60) == {"ordinary": True}
    assert pt.get_config()["tail_nextday_enabled"] is True


def test_fast_exit_scheduler_throttles_even_failed_market_scans(tail_env, monkeypatch):
    pt.save_config({"enabled": False})
    clocks = ["14:45:00", "14:45:05", "14:46:00"]
    ticks = [1000., 1005., 1060.]
    calls, waits = [], []
    state = {"index": 0}
    tail_env.now = _time("2026-12-11 " + clocks[0])
    monkeypatch.setattr(pt.time, "monotonic", lambda: ticks[state["index"]])
    def cycle(*, manual, allow_buy, mode):
        assert mode == "tail"
        calls.append(allow_buy)
        if len(calls) == 1:
            raise RuntimeError("temporary scan failure")
    monkeypatch.setattr(tail_env.manager, "run_cycle", cycle)
    def wait(timeout):
        waits.append(timeout)
        if state["index"] == len(clocks) - 1:
            tail_env.manager._stop.set()
        else:
            state["index"] += 1
            tail_env.now = _time("2026-12-11 " + clocks[state["index"]])
    monkeypatch.setattr(tail_env.manager._wake, "wait", wait)
    tail_env.manager._loop()
    assert calls == [True, False, True] and waits == [5., 5., 5.]


def test_corrupt_exit_plan_cannot_silently_change_to_ordinary_exit_rules(tail_env):
    _seed_position(plan="not valid JSON")
    tail_env.now, tail_env.price = _time("2026-12-14 14:50:00"), 7.9
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    pos, = db.paper_positions_load()
    assert pos["exit_plan"] == "not valid JSON" and len(db.paper_trades_load()) == 1


@pytest.mark.parametrize("patch", [{"tail_nextday_enabled": "true"}, {"tail_buy_start": "14:55"},
                                   {"tail_buy_end": "14:57"}, {"tail_exit_time": "11:30"},
                                   {"tail_profit_activate_pct": float("nan")},
                                   {"tail_profit_drawdown_pct": True}])
def test_invalid_strategy_configuration_preserves_the_saved_settings(tail_env, patch):
    before = pt.get_config()
    with pytest.raises(ValueError):
        pt.save_config(patch)
    assert pt.get_config() == before


def test_decimal_activation_and_pullback_thresholds_are_inclusive(tail_env):
    pos = _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:00"), 10.2
    updated, reason = pt._tail_exit_signal(pos, tail_env.quotes([CODE])[CODE], tail_env.now)
    assert reason == ""
    pos["exit_plan"] = updated
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:05"), 10.10
    updated, reason = pt._tail_exit_signal(pos, tail_env.quotes([CODE])[CODE], tail_env.now)
    assert reason == ""  # 10.10 is above the exact 10.098 pullback threshold.
    pos["exit_plan"] = updated
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:10"), 10.09
    _, reason = pt._tail_exit_signal(pos, tail_env.quotes([CODE])[CODE], tail_env.now)
    assert reason

    cfg = {**pt.get_config(), "tail_profit_activate_pct": 5., "tail_profit_drawdown_pct": 2.}
    pos["exit_plan"] = pt._new_tail_exit_plan(cfg)
    tail_env.now, tail_env.price = _time("2026-12-14 09:36:00"), 10.5
    pos["exit_plan"], reason = pt._tail_exit_signal(pos, tail_env.quotes([CODE])[CODE], tail_env.now)
    assert reason == ""
    tail_env.now, tail_env.price = _time("2026-12-14 09:36:05"), 10.29
    _, reason = pt._tail_exit_signal(pos, tail_env.quotes([CODE])[CODE], tail_env.now)
    assert reason  # Exactly 10.5 * .98, with no binary float boundary drift.


def test_ordinary_trailing_activation_includes_exact_boundary(tail_env):
    tail_env.price = 9.75
    assert tail_env.manager.manual_buy(CODE)[0]
    tail_env.now, tail_env.price = _time("2026-12-14 09:35:00"), 10.53  # Exactly +8%.
    tail_env.manager.run_cycle(allow_buy=False)
    tail_env.now, tail_env.price = _time("2026-12-14 09:36:00"), 10.26
    tail_env.manager.run_cycle(allow_buy=False)
    assert not db.paper_positions_load()
    assert "移动止盈" in db.paper_trades_load()[0]["reason"]


def test_tail_pause_stops_its_exits_before_touching_quotes(tail_env, monkeypatch):
    _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    pt.save_config({"tail_nextday_enabled": False})
    tail_env.now, tail_env.price = _time("2026-12-14 14:50:00"), 9.9
    before = (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    monkeypatch.setattr(tail_env.manager, "_latest_prices_for", lambda *a, **kw: pytest.fail("paused cycle fetched quotes"))
    tail_env.manager.run_cycle(mode="tail")
    assert before == (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())


def test_ordinary_pause_does_not_pause_tail_exit(tail_env):
    _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    pt.save_config({"enabled": False})
    tail_env.now, tail_env.price = _time("2026-12-14 14:50:00"), 9.9
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    assert not db.paper_positions_load()
    assert len(db.paper_trades_load()) == 2


def test_tail_never_updates_or_sells_an_ordinary_holding(tail_env):
    _seed_position()
    tail_env.now, tail_env.price = _time("2026-12-14 14:50:00"), 7.9
    before = (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    tail_env.manager.run_cycle(allow_buy=False, mode="tail")
    assert before == (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    pt.save_config({"tail_nextday_enabled": False})
    tail_env.manager.run_cycle(allow_buy=False)
    assert not db.paper_positions_load() and len(db.paper_trades_load()) == 2


def test_ordinary_never_updates_or_sells_a_tail_holding(tail_env):
    _seed_position(plan=pt._new_tail_exit_plan(pt.get_config()))
    pt.save_config({"tail_nextday_enabled": False})
    tail_env.now, tail_env.price = _time("2026-12-14 14:50:00"), 7.9
    before = (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    tail_env.manager.run_cycle(allow_buy=False)
    assert before == (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())


def test_each_mode_uses_its_own_strategies_and_candidate_state(tail_env, monkeypatch):
    ordinary, tail = list(pt.DEFAULT_STRATEGIES)[:2]
    pt.save_config({"strategies": [ordinary], "tail_strategies": [tail], "enabled": False})
    configs = []
    def scan(cfg, **kw):
        configs.append(cfg)
        return {"items": [], "strategy": cfg["strategies"]}
    monkeypatch.setattr(pt, "select_good_stocks", scan)
    tail_env.manager.run_cycle(mode="tail")
    assert configs[0]["strategies"] == [tail]
    assert tail_env.manager._last_picks is None and tail_env.manager._last_buy_day == ""
    assert tail_env.manager._last_tail_picks["strategy"] == [tail]
    tail_env.now = _time("2026-12-11 10:00:00")
    tail_env.manager.run_cycle(manual=True)
    assert configs[1]["strategies"] == [ordinary] and not configs[1]["tail_nextday_enabled"]
    assert pt.get_config()["strategies"] == [ordinary] and pt.get_config()["tail_strategies"] == [tail]


@pytest.mark.parametrize("first_mode", ["ordinary", "tail"])
def test_shared_position_limit_prevents_duplicate_or_cross_owner_buys(tail_env, first_mode):
    tail_env.manager.run_cycle(mode=first_mode)
    before = (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    tail_env.manager.run_cycle(mode="tail" if first_mode == "ordinary" else "ordinary")
    assert before == (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    assert bool(before[1][0]["exit_plan"]) == (first_mode == "tail")
    assert before[0]["cash"] >= 0


def test_both_modes_keep_separate_holdings_and_share_exact_cash(tail_env):
    pt.save_config({"max_positions": 2})
    tail_env.manager.run_cycle(mode="ordinary")
    tail_env.item["code"] = "sz.000001"
    tail_env.manager.run_cycle(mode="tail")
    positions = db.paper_positions_load()
    trades = db.paper_trades_load()
    assert len(positions) == 2 and len(trades) == 2
    assert {p["code"]: bool(p["exit_plan"]) for p in positions} == {CODE: False, "sz.000001": True}
    assert db.paper_account_get()["cash"] == pytest.approx(100000. - sum(t["amount"] + t["fee"] for t in trades))
    assert all(p["shares"] > 0 and p["shares"] % 100 == 0 for p in positions)


def test_two_concurrent_modes_cannot_spend_the_same_slot_or_cash(tail_env):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(tail_env.manager.run_cycle, mode=mode) for mode in ("ordinary", "tail")]
        for result in results:
            result.result(timeout=10)
    assert len(db.paper_positions_load()) == 1 and len(db.paper_trades_load()) == 1
    trade, = db.paper_trades_load()
    assert db.paper_account_get()["cash"] == pytest.approx(100000. - trade["amount"] - trade["fee"])


@pytest.mark.parametrize("value", [[], "海龟突破策略", ["不存在"], [None]])
def test_invalid_tail_selection_never_falls_back_to_ordinary(tail_env, monkeypatch, value):
    import json
    before = pt.get_config()
    with pytest.raises(ValueError):
        pt.save_config({"tail_strategies": value})
    assert pt.get_config() == before
    db._setting_set("paper_config", json.dumps({**before, "tail_strategies": value}))
    monkeypatch.setattr(tail_env.manager, "_latest_prices_for", lambda *a, **kw: pytest.fail("invalid configuration fetched quotes"))
    with pytest.raises(ValueError):
        tail_env.manager.run_cycle(mode="tail")
    assert not db.paper_trades_load()


def test_same_stock_cannot_be_reassigned_when_account_has_a_free_slot(tail_env):
    pt.save_config({"max_positions": 2})
    tail_env.manager.run_cycle(mode="ordinary")
    before = (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    tail_env.manager.run_cycle(mode="tail")
    assert before == (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    assert tail_env.scans == 2


def test_stale_other_mode_valuation_blocks_buy_budget(tail_env, monkeypatch):
    _seed_position()
    pt.save_config({"max_positions": 2})
    tail_env.item["code"] = "sz.000001"
    quotes = tail_env.quotes
    def prices(codes, **kw):
        result = quotes(codes, **kw)
        if CODE in result:
            result[CODE]["quote_ts"] = "20261211140000"
        return result
    monkeypatch.setattr(tail_env.manager, "_latest_prices_for", prices)
    before = (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())
    result = tail_env.manager.run_cycle(mode="tail")
    assert any("无法核验买入预算" in action for action in result["actions"])
    assert before == (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load())


@pytest.mark.parametrize("switches, expected", [
    ({"enabled": False, "tail_nextday_enabled": True}, ["tail", "tail", "tail"]),
    ({"enabled": True, "tail_nextday_enabled": True}, ["tail", "ordinary", "tail", "tail", "ordinary"]),
    ({"enabled": True, "tail_nextday_enabled": False}, ["ordinary", "ordinary"]),
])
def test_scheduler_cadences_and_failures_are_independent(tail_env, monkeypatch, switches, expected):
    pt.save_config(switches)
    clocks = ["14:45:00", "14:45:05", "14:46:00"]
    state, calls = {"i": 0}, []
    monkeypatch.setattr(pt.time, "monotonic", lambda: [1000., 1005., 1060.][state["i"]])
    def cycle(*, manual, allow_buy, mode):
        calls.append(mode)
        if mode == "tail":
            raise RuntimeError("tail scan failed")
    monkeypatch.setattr(tail_env.manager, "run_cycle", cycle)
    def wait(timeout):
        if state["i"] == 2:
            tail_env.manager._stop.set()
        else:
            state["i"] += 1
            tail_env.now = _time("2026-12-11 " + clocks[state["i"]])
    monkeypatch.setattr(tail_env.manager._wake, "wait", wait)
    tail_env.manager._loop()
    assert calls == expected


def test_duplicate_tail_strategies_cannot_inflate_scores(tail_env):
    strategy = pt.DEFAULT_STRATEGIES[0]
    with pytest.raises(ValueError):
        pt.save_config({"tail_strategies": [strategy, strategy]})


def test_tail_quota_reservation_protects_slots_and_cash_both_ways(tail_env, monkeypatch):
    pt.save_config({"initial_cash": 30000., "max_positions": 3, "max_pos_pct": 45.,
                    "tail_reserve_slots": 1, "tail_reserve_cash_pct": 30.})
    db.paper_account_reset(30000.)
    candidates = [dict(tail_env.item, code=c, name=f"标的{i}", score=120. - i)
                  for i, c in enumerate(["sh.600001", "sh.600002", "sh.600003", "sh.600004"], 1)]
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: {"date": "2026-12-11", "items": list(candidates)})
    monkeypatch.setattr(tail_env.manager, "refresh_picks", lambda **kw: {"date": "2026-12-11", "items": list(candidates)})

    # Ordinary buys at most 2 stocks and leaves at least 30% (9,000) cash for Tail.
    tail_env.now = _time("2026-12-11 10:30:00")
    tail_env.manager.run_cycle(mode="ordinary")
    ord_positions = db.paper_positions_load()
    assert len(ord_positions) == 2 and all(not p["exit_plan"] for p in ord_positions)
    assert db.paper_account_get()["cash"] >= 9000. - 1.

    # Manual buy (ordinary path) must also respect the reserved slot.
    ok, msg = tail_env.manager.manual_buy("sh.600003")
    assert not ok and "预留" in msg

    # At 14:45, Tail uses its reserved slot and reserved 30% cash without touching Ordinary's slots.
    tail_env.now = _time("2026-12-11 14:45:00")
    tail_env.manager.run_cycle(mode="tail")
    all_positions = db.paper_positions_load()
    assert len(all_positions) == 3
    tail_pos = [p for p in all_positions if p["exit_plan"]]
    assert len(tail_pos) == 1 and tail_pos[0]["code"] == "sh.600003"
    assert tail_pos[0]["shares"] * tail_pos[0]["cost_price"] <= 9000. + 1e-6


def test_tail_quota_auto_releases_when_disabled_and_never_double_locks(tail_env, monkeypatch):
    pt.save_config({"initial_cash": 30000., "max_positions": 3, "max_pos_pct": 45.,
                    "tail_reserve_slots": 1, "tail_reserve_cash_pct": 30.})
    db.paper_account_reset(30000.)
    candidates = [dict(tail_env.item, code=c, name=f"标的{i}", score=120. - i)
                  for i, c in enumerate(["sh.600001", "sh.600002", "sh.600003"], 1)]
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: {"date": "2026-12-11", "items": list(candidates)})

    # Tail buys 1 stock (~8,900) first; Ordinary must still get 2 full slots without double-locking cash.
    tail_env.now = _time("2026-12-11 14:45:00")
    tail_env.manager.run_cycle(mode="tail")
    assert len([p for p in db.paper_positions_load() if p["exit_plan"]]) == 1
    tail_env.manager.run_cycle(mode="ordinary")
    positions = db.paper_positions_load()
    assert len(positions) == 3
    assert len([p for p in positions if not p["exit_plan"]]) == 2

    # When Tail is turned off on a fresh account, reservation is inactive and Ordinary gets all 3 slots.
    db.paper_account_reset(30000.)
    pt.save_config({"tail_nextday_enabled": False})
    tail_env.now = _time("2026-12-11 10:30:00")
    tail_env.manager.run_cycle(mode="ordinary")
    assert len(db.paper_positions_load()) == 3


@pytest.mark.parametrize("bad", [{"tail_reserve_slots": -1}, {"tail_reserve_slots": 1.5},
                                 {"tail_reserve_slots": True}, {"tail_reserve_slots": 4},
                                 {"tail_reserve_cash_pct": -1.}, {"tail_reserve_cash_pct": 101.},
                                 {"tail_reserve_cash_pct": float("nan")}])
def test_tail_quota_validation_and_max_positions_clamp(tail_env, bad):
    pt.save_config({"max_positions": 3, "tail_reserve_slots": 2, "tail_reserve_cash_pct": 30.})
    before = pt.get_config()
    with pytest.raises(ValueError):
        pt.save_config(bad)
    assert pt.get_config() == before
    # Lowering max_positions without touching tail_reserve_slots safely clamps instead of deadlocking.
    updated = pt.save_config({"max_positions": 1})
    assert updated["max_positions"] == 1 and updated["tail_reserve_slots"] == 1


def test_ordinary_zero_fill_scan_does_not_lock_last_buy_day(tail_env, monkeypatch):
    pt.save_config({"initial_cash": 30000., "max_positions": 3, "max_pos_pct": 45.,
                    "tail_reserve_slots": 0, "tail_reserve_cash_pct": 0.})
    db.paper_account_reset(100.)  # Too little cash to buy even 100 shares at 10.00.
    tail_env.now = _time("2026-12-11 09:40:00")
    tail_env.manager.run_cycle(mode="ordinary")
    assert not db.paper_positions_load()
    assert tail_env.manager._last_buy_day == ""
    # Once cash becomes available later in the morning, ordinary mode can buy and then marks today.
    db.paper_account_reset(30000.)
    tail_env.now = _time("2026-12-11 10:15:00")
    tail_env.manager.run_cycle(mode="ordinary")
    assert len(db.paper_positions_load()) == 1
    assert tail_env.manager._last_buy_day == "2026-12-11"
