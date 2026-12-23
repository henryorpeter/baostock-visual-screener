"""Tests for independent Board (打板) and Tail (爱坤战法独立仓) desks: strict fund isolation, one-word skip, T+1, limit-up hold, EOD exit, and API."""

import asyncio
from datetime import datetime, timedelta, timezone
import json

import pytest

import board_trader as bt
import db
import paper_trader as pt
import web_server


def _asgi_call(app, method, path, query_string="", json_body=None):
    body = b"" if json_body is None else json.dumps(json_body, ensure_ascii=False).encode("utf-8")
    headers = [(b"host", b"127.0.0.1:8506")]
    if json_body is not None:
        headers.append((b"content-type", b"application/json"))
    sent = {"done": False}
    out = {"status": 0, "body": bytearray()}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            out["body"].extend(msg.get("body", b""))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path,
        "query_string": query_string.encode("utf-8"),
        "headers": headers, "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8506),
    }
    asyncio.run(app(scope, receive, send))
    return out["status"], bytes(out["body"])


@pytest.fixture
def isolated_desk_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "desk_cache.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    bt._DESK_MANAGERS.clear()
    return tmp_path / "desk_cache.sqlite3"


def test_three_desks_have_strictly_isolated_funds_and_ledgers(isolated_desk_db, monkeypatch):
    now = datetime(2026, 12, 10, 10, 15, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(bt, "_now_cn", lambda: now)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)

    db.paper_account_reset(30000.0)
    board_mgr = bt.get_manager("board")
    tail_mgr = bt.get_manager("tail")
    board_mgr.reset_account(50000.0)
    tail_mgr.reset_account(80000.0)

    q = {
        "price": 10.80, "low": 10.10, "high": 10.90, "prev_close": 10.0, "pctChg": 8.0,
        "date": "2026-12-10", "source": "腾讯行情", "quote_ts": "20261210101500",
        "tradable": True, "is_st": False, "name": "打板股",
        "limit_up": 11.0, "limit_down": 9.0, "no_price_limit": False, "ask_vol": 500.0,
    }
    monkeypatch.setattr(board_mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(q) for c in codes})
    monkeypatch.setattr(tail_mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(q, name="爱坤股") for c in codes})

    ok_b, msg_b = board_mgr.manual_buy("sz.002361", "打板股", score=85)
    assert ok_b, msg_b
    # Buying in board desk must NOT touch main paper account or tail desk.
    assert db.paper_account_get()["cash"] == 30000.0
    assert db.paper_positions_load() == []
    assert db.desk_account_get("tail")["cash"] == 80000.0
    assert db.desk_positions_load("tail") == []
    assert db.desk_account_get("board")["cash"] < 50000.0
    assert len(db.desk_positions_load("board")) == 1

    # Tail desk buys independently.
    ok_t, msg_t = tail_mgr.manual_buy("sh.600519", "爱坤股", score=78)
    assert ok_t, msg_t
    assert db.desk_account_get("tail")["cash"] < 80000.0
    assert db.paper_account_get()["cash"] == 30000.0

    # Resetting board desk leaves paper and tail desks untouched.
    board_mgr.reset_account(60000.0)
    assert db.desk_account_get("board")["cash"] == 60000.0
    assert db.desk_positions_load("board") == []
    assert len(db.desk_positions_load("tail")) == 1
    assert db.paper_account_get()["cash"] == 30000.0


def test_board_one_word_skip_t1_limit_up_hold_and_broken_eod_exit(isolated_desk_db, monkeypatch):
    day1 = datetime(2026, 12, 10, 10, 0, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(bt, "_now_cn", lambda: day1)
    monkeypatch.setattr(pt, "_now_cn", lambda: day1)
    mgr = bt.get_manager("board")
    mgr.reset_account(50000.0)

    # 1. One-word board (low==high==limit_up) and zero-ask sealed board are rejected when skip_one_word=True.
    q_one = {
        "price": 11.0, "low": 11.0, "high": 11.0, "prev_close": 10.0, "pctChg": 10.0,
        "date": "2026-12-10", "source": "腾讯行情", "quote_ts": "20261210100000",
        "tradable": True, "is_st": False, "name": "一字板",
        "limit_up": 11.0, "limit_down": 9.0, "no_price_limit": False, "ask_vol": 0.0,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(q_one) for c in codes})
    ok_one, msg_one = mgr.manual_buy("sz.002361", "一字板")
    assert not ok_one and "一字板" in msg_one

    # 2. Normal open board succeeds; same-day sell is blocked by T+1.
    q_open = dict(q_one, price=10.85, low=10.2, high=10.95, pctChg=8.5, ask_vol=1200.0, name="冲板股")
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(q_open) for c in codes})
    ok_buy, _ = mgr.manual_buy("sz.002361", "冲板股", score=88)
    assert ok_buy
    ok_t1, msg_t1 = mgr.manual_sell("sz.002361")
    assert not ok_t1 and "T+1" in msg_t1

    # 3. Next day at 14:46: if still at limit-up -> HOLD (连板格局).
    day2 = datetime(2026, 12, 11, 14, 46, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(bt, "_now_cn", lambda: day2)
    monkeypatch.setattr(pt, "_now_cn", lambda: day2)
    monkeypatch.setattr(mgr, "_board_candidates", lambda cfg, **kw: [])
    q_lu2 = dict(q_open, price=11.94, prev_close=10.85, pctChg=10.05, date="2026-12-11",
                 quote_ts="20261211144600", limit_up=11.94, limit_down=9.77)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.002361": q_lu2})
    res_hold = mgr.run_cycle(manual=False)
    assert any("连板格局" in a for a in res_hold["actions"]), res_hold
    assert len(db.desk_positions_load("board")) == 1

    # 4. Next day at 14:46: if broken board (not at limit-up, small dip <2% from 11.94) -> EOD exit (断板尾盘兑现).
    q_brk = dict(q_lu2, price=11.80, pctChg=8.76)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.002361": q_brk})
    res_exit = mgr.run_cycle(manual=False)
    assert any("尾盘兑现" in a for a in res_exit["actions"]), res_exit
    assert db.desk_positions_load("board") == []


def test_desk_http_api_routes(isolated_desk_db):
    st_bad, _ = _asgi_call(web_server.web_app, "GET", "/api/desk/unknown/state")
    assert st_bad == 400
    for did in ("board", "tail", "leader"):
        st, raw = _asgi_call(web_server.web_app, "GET", f"/api/desk/{did}/state", query_string="live=0")
        assert st == 200
        data = json.loads(raw)
        assert data["desk_id"] == did and data["metrics"]["initial_cash"] == 50000.0
        st_cfg, raw_cfg = _asgi_call(web_server.web_app, "POST", f"/api/desk/{did}/config", json_body={"initial_cash": 60000})
        assert st_cfg == 200 and json.loads(raw_cfg)["state"]["metrics"]["initial_cash"] == 60000.0
        st_rst, raw_rst = _asgi_call(web_server.web_app, "POST", f"/api/desk/{did}/reset", json_body={"initial_cash": 40000})
        assert st_rst == 200 and json.loads(raw_rst)["state"]["metrics"]["cash"] == 40000.0
    st_bad_bool, _ = _asgi_call(web_server.web_app, "POST", "/api/desk/leader/config", json_body={"pause_on_ice_phase": "yes"})
    assert st_bad_bool == 400


def test_desk_auto_switch_persists_and_coordinates_resident(isolated_desk_db, monkeypatch):
    import resident

    calls = []
    monkeypatch.setattr(resident, "set_enabled", lambda enabled: calls.append(enabled) or {"installed": True, "enabled": enabled})
    board_mgr = bt.get_manager("board")
    paper_mgr = pt.get_manager()

    # Enabling board turns on OS resident and persists enabled=True in DB.
    board_mgr.configure({"enabled": True})
    assert bt.get_config("board")["enabled"] is True
    assert calls[-1] is True

    # Disabling main paper trader must NOT turn off resident while board is still enabled.
    paper_mgr.configure({"enabled": False})
    assert calls[-1] is True

    # Disabling board when paper & tail are also off turns off resident.
    board_mgr.configure({"enabled": False})
    assert bt.get_config("board")["enabled"] is False
    assert calls[-1] is False


def test_t0_high_water_isolated_and_tail_blocks_limit_up(isolated_desk_db, monkeypatch):
    def mk_q(name, price, pct, day, *, limit_up, limit_down, prev_close=10.0, ts_hhmm="100000"):
        return {
            "price": price, "low": min(price, prev_close), "high": max(price, prev_close),
            "prev_close": prev_close, "pctChg": pct, "date": day,
            "source": "腾讯行情", "quote_ts": f"{day.replace('-', '')}{ts_hhmm}",
            "tradable": True, "is_st": False, "name": name,
            "limit_up": limit_up, "limit_down": limit_down, "no_price_limit": False, "ask_vol": 500.0,
        }

    # 1. T+0 买入当日即使大涨，也不能刷高 high_water，避免次日平开误触发回撤止盈
    now_holder = {"dt": datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))}
    monkeypatch.setattr(bt, "_now_cn", lambda: now_holder["dt"])
    board_mgr = bt.get_manager("board")
    q_buy = {"sz.002361": mk_q("神剑股份", 10.00, 3.0, "2026-12-21", limit_up=10.70, limit_down=8.75, ts_hhmm="100000")}
    monkeypatch.setattr(board_mgr, "_latest_prices_for", lambda codes, live=True: q_buy)
    ok, _ = board_mgr.manual_buy("sz.002361", "神剑股份", score=80, strategy="冲板扫货")
    assert ok is True
    buy_cost = db.desk_positions_load("board")[0]["cost_price"]

    # 同日盘中拉升到 10.60（+6%），T+0 巡检不应抬高 high_water
    now_holder["dt"] = datetime(2026, 12, 21, 14, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    q_surge = {"sz.002361": mk_q("神剑股份", 10.60, 9.0, "2026-12-21", limit_up=10.70, limit_down=8.75, ts_hhmm="140000")}
    monkeypatch.setattr(board_mgr, "_latest_prices_for", lambda codes, live=True: q_surge)
    board_mgr.run_cycle(manual=False)
    assert db.desk_positions_load("board")[0]["high_water"] == buy_cost

    # 次日小幅高开 10.25（低于昨日 10.60 超 3%），不应误触发冲高回落止盈
    now_holder["dt"] = datetime(2026, 12, 22, 9, 35, 0, tzinfo=timezone(timedelta(hours=8)))
    q_next = {"sz.002361": mk_q("神剑股份", 10.25, 0.5, "2026-12-22", limit_up=11.20, limit_down=9.20, ts_hhmm="093500")}
    monkeypatch.setattr(board_mgr, "_latest_prices_for", lambda codes, live=True: q_next)
    board_mgr.run_cycle(manual=False)
    assert len(db.desk_positions_load("board")) == 1

    # 2. 爱坤战法遇到封死涨停标的必须拒买
    tail_mgr = bt.get_manager("tail")
    q_lu = {"sh.600519": mk_q("贵州茅台", 11.00, 10.0, "2026-12-22", limit_up=11.00, limit_down=9.00, prev_close=10.00, ts_hhmm="093500")}
    monkeypatch.setattr(tail_mgr, "_latest_prices_for", lambda codes, live=True: q_lu)
    ok_t, msg_t = tail_mgr.manual_buy("sh.600519", "贵州茅台", score=88, strategy="2560战法")
    assert ok_t is False and "涨停" in msg_t


def test_desk_trade_analysis_full_history_streaks_and_buckets(isolated_desk_db):
    # 写入 210 笔历史卖出 + 净值回撤，验证统计基于全量交割单而非 200 条列表截断
    db.desk_account_reset("board", 50000.0)
    with db.connect(timeout=15) as conn:
        rows = []
        # 前 205 笔：小亏 10 元（触发止损），验证连亏与全量汇总
        for i in range(205):
            rows.append(("board", "2026-11-01", f"10:{i // 60:02d}:{i % 60:02d}", "SELL", "sz.002361", "神剑股份", 10.0, 100, 1000.0, 5.0, -10.0, -1.0, "急速拉升", "触发止损位 9.50"))
        # 后 5 笔：3 连胜 + 1 亏 + 1 胜
        samples = [
            ("2026-11-02", "10:01:00", "sh.600519", "茅台测试", 500.0, 5.0, "冲板扫货", "冲高回落止盈（高点 10.80 回撤 2%）"),
            ("2026-11-02", "10:02:00", "sh.600519", "茅台测试", 300.0, 3.0, "冲板扫货", "冲高回落止盈（高点 10.50 回撤 2%）"),
            ("2026-11-02", "14:45:00", "sh.600036", "招商测试", 200.0, 2.0, "冲板扫货", "次日未连板 · 14:45 尾盘兑现"),
            ("2026-11-03", "10:05:00", "sh.600036", "招商测试", -150.0, -1.5, "急速拉升", "手动一键卖出"),
            ("2026-11-03", "14:45:00", "sh.600519", "茅台测试", 400.0, 4.0, "冲板扫货", "次日未连板 · 14:45 尾盘兑现"),
        ]
        for d, tm, code, name, pnl, pct, strat, rsn in samples:
            rows.append(("board", d, tm, "SELL", code, name, 10.0, 1000, 10000.0, 10.0, pnl, pct, strat, rsn))
        conn.executemany(
            "INSERT INTO desk_trades(desk_id,trade_date,trade_time,action,code,name,price,shares,amount,fee,pnl,pnl_pct,strategy,reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    db.desk_equity_upsert("board", "2026-11-01", 60000.0, 0.0, 60000.0, 20.0, 0)
    db.desk_equity_upsert("board", "2026-11-02", 54000.0, 0.0, 54000.0, 8.0, 0)

    state = bt.get_manager("board").get_state(with_live_quotes=False)
    assert len(state["trades"]) == 200  # 列表截断 200 条
    a = state["analysis"]
    assert a["closed_trades"] == 210  # 统计覆盖全量 210 条
    assert a["wins"] == 4 and a["losses"] == 206
    assert a["max_win_streak"] == 3 and a["max_loss_streak"] == 205
    assert a["max_drawdown_pct"] == 10.0  # (60000 - 54000) / 60000 = 10%
    assert a["best_trade"]["pnl"] == 500.0 and a["worst_trade"]["pnl"] == -150.0
    exits = {r["exit_type"]: r for r in a["by_exit"]}
    assert exits["冲高回落止盈"]["trades"] == 2 and exits["冲高回落止盈"]["pnl"] == 800.0
    assert exits["兜底止损"]["trades"] == 205
    assert exits["尾盘/到点退出"]["trades"] == 2
    assert exits["手动卖出"]["trades"] == 1
    stocks = {r["code"]: r for r in a["by_stock"]}
    assert stocks["sh.600519"]["pnl"] == 1200.0 and stocks["sh.600519"]["trades"] == 3
    assert len(a["by_day"]) == 3


def test_board_radar_linkage_prewarn_sector_assist_and_filters(isolated_desk_db, monkeypatch):
    import sync

    # 使用真实 IntradayRadar 实例验证 configure() 和 snapshot() 签名零报错联动
    radar = sync.IntradayRadar()
    monkeypatch.setattr(sync, "get_radar_singleton", lambda: radar)
    board_mgr = bt.get_manager("board")
    board_mgr.reset_account(50000.0)
    board_mgr.configure({"enabled": True, "min_amount_yi": 1.5, "prewarn_enabled": True, "prewarn_dist_pct": 4.0})
    assert radar._enabled is True and radar._scope == "all"

    # 本地写入行业档案：sz.002361 与 sz.002025 同属「军工」，且 sz.002025 已封板
    with db.connect(timeout=15) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO stock_profile(code,industries_json,region,concepts_json,themes_json,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            [
                ("sz.002361", '["军工","航天"]', "安徽", "[]", "[]", "2026-12-22"),
                ("sz.002025", '["军工"]', "贵州", "[]", "[]", "2026-12-22"),
                ("sh.600519", '["白酒"]', "贵州", "[]", "[]", "2026-12-22"),
                ("sh.600100", '["软件"]', "北京", "[]", "[]", "2026-12-22"),
            ],
        )

    radar._limit_up_codes.add("sz.002025")
    radar._alerts.extend([
        {
            "id": 1, "code": "sz.002361", "name": "神剑股份", "tag": "急速拉升",
            "rush_score": 76, "dist_limit": 3.2, "price": 10.66, "pctChg": 6.6,
            "amount_yi": 3.2, "limit_up": 11.00, "re_seal": True, "abr": 84,
            "time": "10:12:00", "quote_asof": "2026-12-22 10:12:00",
        },
        {
            "id": 2, "code": "sh.600100", "name": "冷门小票", "tag": "冲板扫货",
            "rush_score": 88, "dist_limit": 1.0, "price": 10.90, "pctChg": 9.0,
            "amount_yi": 0.4, "limit_up": 11.00, "re_seal": False, "abr": 90,
            "time": "10:12:05", "quote_asof": "2026-12-22 10:12:05",
        },
        {
            "id": 3, "code": "sh.600519", "name": "孤狼扫板", "tag": "冲板扫货",
            "rush_score": 82, "dist_limit": 1.2, "price": 10.87, "pctChg": 8.7,
            "amount_yi": 5.5, "limit_up": 11.00, "re_seal": False, "abr": 88,
            "time": "10:12:10", "quote_asof": "2026-12-22 10:12:10",
        },
    ])

    cands = board_mgr.refresh_candidates()
    by_code = {c["code"]: c for c in cands}
    # 冷门小票（0.4亿 < 1.5亿）被过滤
    assert "sh.600100" not in by_code
    # 神剑股份进入提前预警区，含回封、板块助攻×1 与条件单参数
    pw = by_code["sz.002361"]
    assert pw["stage"] == "prewarn" and pw["re_seal"] is True
    assert pw["sector"] == "军工" and pw["sector_limit_ups"] == 1
    assert pw["limit_up"] == 11.00 and pw["trigger_price"] == 10.98 and pw["suggested_shares"] == 2000
    # 孤狼扫板在未开「仅打板块助攻」时保留，开启后过滤
    assert by_code["sh.600519"]["stage"] == "strike" and by_code["sh.600519"]["sector_limit_ups"] == 0
    board_mgr.configure({"require_sector_assist": True})
    cands_assist = board_mgr.refresh_candidates()
    assert [c["code"] for c in cands_assist] == ["sz.002361"]

    # 自动巡检推提前预警卡片（带 `002361` 触发飞书同花顺按钮），不虚拟建仓，同股同日不重复推送
    pushed = []
    monkeypatch.setattr(bt, "_now_cn", lambda: datetime(2026, 12, 22, 10, 15, 0, tzinfo=timezone(timedelta(hours=8))))
    monkeypatch.setattr(pt, "get_config", lambda: {
        **pt.DEFAULT_CONFIG, "notify_enabled": True, "notify_channel": "feishu",
        "notify_token": "https://open.feishu.cn/open-apis/bot/v2/hook/test",
    })
    monkeypatch.setattr(pt.get_manager(), "_dispatch_notify_async", lambda title, body, cfg: pushed.append((title, body)))
    res1 = board_mgr.run_cycle(manual=False)
    assert any("提前预警" in a for a in res1["actions"])
    assert db.desk_positions_load("board") == []  # 提前预警绝不虚拟成交
    assert len(pushed) == 1
    title, body = pushed[0]
    assert "打板提前预警" in title and "002361" in title
    assert "`002361`" in body and "10.98" in body and "11.00" in body and "2000 股" in body and "板块助攻 ×1" in body and "炸板回封" in body

    # 同一天再次巡检，同股不重复刷屏
    board_mgr.run_cycle(manual=False)
    assert len(pushed) == 1


def test_board_floating_price_buy_mid_surge_and_on_board_allowed(isolated_desk_db, monkeypatch):
    now_dt = datetime(2026, 12, 23, 9, 40, 0, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(bt, "_now_cn", lambda: now_dt)
    mgr = bt.get_manager("board")
    mgr.reset_account(100000.0)
    mgr.configure({"slippage_bps": 10.0, "max_positions": 3})

    # 1. 冲板途中未封板：按实时卖一价 45.15 + 10bps 浮动成交（约 45.20），而不是定死涨停价 45.90
    q_float = {
        "price": 45.10, "best_ask": 45.15, "low": 42.00, "high": 45.20, "prev_close": 41.73,
        "pctChg": 8.08, "date": "2026-12-23", "source": "腾讯行情", "quote_ts": "20261223094000",
        "tradable": True, "is_st": False, "name": "浮动冲板", "limit_up": 45.90, "limit_down": 37.56,
        "no_price_limit": False, "ask_vol": 800.0,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.003043": q_float})
    ok1, msg1 = mgr.manual_buy("sz.003043", "浮动冲板", score=80)
    assert ok1, msg1
    p1 = next(p for p in db.desk_positions_load("board") if p["code"] == "sz.003043")
    assert 45.15 <= p1["cost_price"] < 45.90, f"expected floating fill below limit_up, got {p1['cost_price']}"

    # 2. 涨停板上但卖盘未封死（ask_vol > 0 且非一字板）：照常允许板上实时买入
    q_on_board = {
        **q_float, "price": 49.18, "best_ask": 49.18, "low": 46.50, "high": 49.18,
        "prev_close": 44.71, "pctChg": 10.0, "name": "板上开口", "limit_up": 49.18, "limit_down": 40.24,
        "ask_vol": 260.0,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.002338": q_on_board})
    ok2, msg2 = mgr.manual_buy("sz.002338", "板上开口", score=85)
    assert ok2, msg2
    p2 = next(p for p in db.desk_positions_load("board") if p["code"] == "sz.002338")
    assert p2["cost_price"] == 49.18

    # 3. 实时价已回落超出扫板区间（旧告警说距板 1%，实际已跌回距板 5%）：自动跳过不买
    monkeypatch.setattr(mgr, "_board_candidates", lambda cfg, **kw: [{
        "code": "sh.600519", "name": "回落股", "tag": "冲板扫货", "stage": "strike",
        "score": 82, "dist_limit": 1.0, "sector_limit_ups": 0, "re_seal": False,
    }])
    q_drop = {
        **q_float, "price": 10.45, "best_ask": 10.46, "low": 10.10, "high": 10.90,
        "prev_close": 10.00, "pctChg": 4.5, "name": "回落股", "limit_up": 11.00, "limit_down": 9.00,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.003043": q_float, "sz.002338": q_on_board, "sh.600519": q_drop,
    })
    res = mgr.run_cycle(manual=False)
    assert any("已超出扫板区间" in a for a in res["actions"]), res
    assert all(p["code"] != "sh.600519" for p in db.desk_positions_load("board"))


def test_leader_desk_candidates_sentiment_gate_vwap_and_ma5_exit(isolated_desk_db, monkeypatch):
    import sync

    phase_holder = {"phase": "活跃发酵"}

    def fake_leaders(days=5, force=False):
        return {
            "sentiment": {"phase": phase_holder["phase"], "phase_tone": "warn", "zt_count": 32, "zb_rate": 38.0, "max_lbc": 5},
            "items": [
                {"code": "sz.000573", "name": "粤宏远A", "live_price": 10.40, "live_pct": 4.0, "amt_yi": 4.13},
                {"code": "sz.002100", "name": "容量中军A", "live_price": 20.50, "live_pct": 2.5, "amt_yi": 22.0},
            ],
            "role_groups": [
                {"key": "height", "candidates": [{"code": "sz.000573", "name": "粤宏远A", "sector": "房地产开发", "current_lbc": 5, "turn": 9.7, "amt_yi": 4.13}]},
                {"key": "capacity", "candidates": [{"code": "sz.002100", "name": "容量中军A", "sector": "人形机器人", "theme": "人形机器人", "current_lbc": 2, "amt_yi": 22.0}]},
            ],
            "theme_leaders": [],
            "trend_midcaps": [
                {"code": "sz.002432", "name": "九安医疗", "price": 68.98, "pctChg": 3.4, "amt_yi": 37.9, "cap_yi": 322.0, "turn": 11.8, "sector": "人形机器人", "mainline_match": "人形机器人"},
                {"code": "sh.600895", "name": "张江高科", "price": 29.36, "pctChg": 3.2, "amt_yi": 21.2, "cap_yi": 460.0, "turn": 4.6, "sector": "房地产", "mainline_match": ""},
            ],
        }

    monkeypatch.setattr(sync, "fetch_market_leaders", fake_leaders)
    mgr = bt.get_manager("leader")
    mgr.reset_account(100000.0)

    # 1. 候选汇总与 items 实时价回填 + only_mainline_trend 过滤生效
    cands = mgr.refresh_candidates()
    by_c = {c["code"]: c for c in cands}
    assert set(by_c) == {"sz.000573", "sz.002100", "sz.002432", "sh.600895"}
    assert by_c["sz.000573"]["price"] == 10.40 and by_c["sz.000573"]["bucket"] == "core"
    assert by_c["sz.002432"]["tag"] == "主线趋势中军" and by_c["sh.600895"]["tag"] == "趋势大票中军"
    mgr.configure({"only_mainline_trend": True})
    cands_main = mgr.refresh_candidates()
    assert "sh.600895" not in {c["code"] for c in cands_main} and "sz.002432" in {c["code"] for c in cands_main}
    mgr.configure({"only_mainline_trend": False})

    def mk_q(name, price, pct, day, *, lu, ld, prev_close, vwap=None, ts_hhmm="101500"):
        vol = 1000000.0
        amt = (vwap if vwap is not None else price) * vol
        return {
            "price": price, "low": min(price, prev_close), "high": max(price, prev_close),
            "prev_close": prev_close, "pctChg": pct, "date": day, "amount": amt, "volume": vol,
            "source": "腾讯行情", "quote_ts": f"{day.replace('-', '')}{ts_hhmm}",
            "tradable": True, "is_st": False, "name": name,
            "limit_up": lu, "limit_down": ld, "no_price_limit": False, "ask_vol": 300.0,
        }

    now_holder = {"dt": datetime(2026, 12, 23, 10, 15, 0, tzinfo=timezone(timedelta(hours=8)))}
    monkeypatch.setattr(bt, "_now_cn", lambda: now_holder["dt"])
    quotes_map = {
        "sz.000573": mk_q("粤宏远A", 10.40, 4.0, "2026-12-23", lu=11.00, ld=9.00, prev_close=10.00, vwap=10.30),
        "sz.002100": mk_q("容量中军A", 20.50, 2.5, "2026-12-23", lu=22.00, ld=18.00, prev_close=20.00, vwap=20.40),
        "sz.002432": mk_q("九安医疗", 68.98, 3.4, "2026-12-23", lu=73.38, ld=60.04, prev_close=66.71, vwap=68.50),
        "sh.600895": mk_q("张江高科", 29.36, 3.2, "2026-12-23", lu=31.30, ld=25.61, prev_close=28.45, vwap=30.00),  # 低于VWAP
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: quotes_map[c] for c in codes if c in quotes_map})

    # 2. 冰点防御暂停开仓
    phase_holder["phase"] = "冰点防御"
    mgr.refresh_candidates()
    res_ice = mgr.run_cycle(manual=False)
    assert any("冰点防御" in a for a in res_ice["actions"]) and db.desk_positions_load("leader") == []

    # 3. 分歧加剧 + trend_only_on_divergence：跳过高标龙头与低于 VWAP 的张江高科，仅买入站稳 VWAP 的主线趋势中军九安医疗
    phase_holder["phase"] = "分歧加剧"
    mgr.refresh_candidates()
    res_div = mgr.run_cycle(manual=False)
    held_codes = [p["code"] for p in db.desk_positions_load("leader")]
    assert held_codes == ["sz.002432"], f"expected only trend above VWAP, got {held_codes}, actions={res_div['actions']}"
    assert any("低于分时均价" in a for a in res_div["actions"]), res_div
    # 独立资金隔离：不得影响打板仓
    assert db.desk_positions_load("board") == []

    # 4. 买入拦截校验：封死涨停 / 超承接涨幅上限
    quotes_map["sz.000573"] = mk_q("粤宏远A", 11.00, 10.0, "2026-12-23", lu=11.00, ld=9.00, prev_close=10.00, vwap=10.80)
    ok_lu, msg_lu = mgr.manual_buy("sz.000573", "粤宏远A")
    assert ok_lu is False and "涨停" in msg_lu
    quotes_map["sz.002100"] = mk_q("容量中军A", 21.70, 8.5, "2026-12-23", lu=22.00, ld=18.00, prev_close=20.00, vwap=21.20)
    ok_hi, msg_hi = mgr.manual_buy("sz.002100", "容量中军A")
    assert ok_hi is False and "安全承接区间" in msg_hi

    # 5. T+1 持仓管理：涨停格局持有 -> 回落触发移动止盈
    now_holder["dt"] = datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sz.002432"] = mk_q("九安医疗", 75.88, 10.0, "2026-12-24", lu=75.88, ld=62.08, prev_close=68.98, ts_hhmm="103000")
    phase_holder["phase"] = "冰点防御"  # 阻止新买入干扰退出测试
    mgr.refresh_candidates()
    res_lu_hold = mgr.run_cycle(manual=False)
    assert any("连板格局" in a for a in res_lu_hold["actions"]) and len(db.desk_positions_load("leader")) == 1

    now_holder["dt"] = datetime(2026, 12, 24, 11, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sz.002432"] = mk_q("九安医疗", 72.50, 5.10, "2026-12-24", lu=75.88, ld=62.08, prev_close=68.98, ts_hhmm="110000")
    res_trail = mgr.run_cycle(manual=False)
    assert any("冲高回落止盈" in a for a in res_trail["actions"]), res_trail
    assert db.desk_positions_load("leader") == []

    # 6. 未激活移动止盈时，14:35 跌破 5 日线(MA5)确认离场
    now_holder["dt"] = datetime(2026, 12, 23, 10, 20, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sz.002100"] = mk_q("容量中军A", 20.40, 2.0, "2026-12-23", lu=22.00, ld=18.00, prev_close=20.00, vwap=20.30, ts_hhmm="102000")
    ok_b, _ = mgr.manual_buy("sz.002100", "容量中军A")
    assert ok_b is True
    monkeypatch.setattr(bt, "_ma5_map", lambda codes, before_day: {"sz.002100": 20.30})
    now_holder["dt"] = datetime(2026, 12, 24, 14, 35, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sz.002100"] = mk_q("容量中军A", 19.90, -2.45, "2026-12-24", lu=22.44, ld=18.36, prev_close=20.40, ts_hhmm="143500")
    res_ma5 = mgr.run_cycle(manual=False)
    assert any("跌破5日线" in a for a in res_ma5["actions"]), res_ma5
    assert db.desk_positions_load("leader") == []

    # 7. 持股满 max_hold_days 自动轮动离场
    now_holder["dt"] = datetime(2026, 12, 23, 10, 25, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sh.600895"] = mk_q("张江高科", 29.40, 3.3, "2026-12-23", lu=31.30, ld=25.61, prev_close=28.45, vwap=29.30, ts_hhmm="102500")
    ok_c, _ = mgr.manual_buy("sh.600895", "张江高科")
    assert ok_c is True
    monkeypatch.setattr(bt, "_ma5_map", lambda codes, before_day: {})
    monkeypatch.setattr(pt, "_count_trade_days_between", lambda b, c, current_session=True: 5)
    now_holder["dt"] = datetime(2026, 12, 30, 14, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sh.600895"] = mk_q("张江高科", 29.80, 1.36, "2026-12-30", lu=32.34, ld=26.46, prev_close=29.40, ts_hhmm="140000")
    res_exp = mgr.run_cycle(manual=False)
    assert any("轮动离场" in a for a in res_exp["actions"]), res_exp
    assert db.desk_positions_load("leader") == []
