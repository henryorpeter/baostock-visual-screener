"""Workflow evidence must preserve dates, missing samples, units and source scope."""
from copy import deepcopy
from datetime import datetime
import asyncio
import json
import sqlite3
from urllib.parse import urlencode

import pytest

import sync
import db


NOW = datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)
SESSIONS = ["20261211", "20261210", "20261209", "20261208", "20261207"]


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def isolated_workflow(monkeypatch):
    monkeypatch.setattr(sync, "datetime", Clock)
    # Pure evidence tests must fail if they accidentally reach a data provider.
    def no_network(*args, **kwargs):
        raise AssertionError("workflow checks must not fetch or trade")
    for name in ("_https_json", "_urllib_json", "_ifzq_json", "_fetch_tencent_snapshots"):
        monkeypatch.setattr(sync, name, no_network)


def pool_row(symbol, lbc=1, fbt=93500, **changes):
    return dict({"c": symbol, "m": 0, "n": "测试" + symbol,
                 "p": 11000, "zdp": 10., "amount": 8e8, "fund": 2e8,
                 "ltsz": 80e8, "hs": 8., "lbc": lbc, "fbt": fbt,
                 "lbt": max(fbt, 93500) if fbt else 0,
                 "zbc": 0, "hybk": "测试行业", "zttj": {"days": lbc, "ct": lbc}},
                **changes)


def fixture_market():
    pools = {
        "20261211": [pool_row("000721", 3, 93500),
                     pool_row("000888", 1, 93100),
                     pool_row("000889", 1, 93100),
                     pool_row("001111", 1, 94000)],
        "20261210": [pool_row("000721", 2), pool_row("000999", 3)],
        "20261209": [pool_row("000721", 1), pool_row("000999", 2)],
        "20261208": [pool_row("000999", 1)],
        "20261207": [pool_row("001111", 3)],
    }
    by_code = {}
    for day in SESSIONS:
        for raw in pools[day]:
            row = sync._parse_zt_row(raw, set(), {})
            if row["code"] in by_code:
                continue
            latest = day == SESSIONS[0]
            row.update(latest_zt=latest, today_zt=latest,
                       current_lbc=row["lbc"] if latest else 0,
                       max_lbc=row["lbc"], zt_days=1,
                       last_zt_date=f"{day[:4]}-{day[4:6]}-{day[6:]}",
                       quote_status="snapshot", quote_date="2026-12-11",
                       quote_asof="2026-12-11 15:00:00", live_price=11., live_pct=10.,
                       theme_tags=["测试题材"] if latest else [],
                       board_type="换手板", role="", role_cls="", leader_reason="")
            by_code[row["code"]] = row
    grouped = {"测试题材": {
        day: {"sz." + row["c"] for row in rows}
        for day, rows in pools.items()
    }}
    result = {
        "complete": True, "theme_complete": True, "requested_days": 5, "days": 5,
        "trade_date": "2026-12-11", "sample_dates": ["2026-12-" + day[-2:] for day in SESSIONS],
        "missing_dates": [], "items": list(by_code.values()), "leader_map": {},
        "themes": [{"theme": "测试题材", "is_mainline": True,
                    "count": 4, "verified_count": 4, "active_days": 3,
                    "member_codes": sorted(grouped["测试题材"][SESSIONS[0]])}],
    }
    return result, pools, SESSIONS.copy(), grouped


def attach(result, pools, sessions, grouped):
    sync._attach_leader_workflow(result, pools, sessions, grouped)
    assert isinstance(result.get("workflow"), dict)
    return result["workflow"]


def tournament(workflow, theme="测试题材"):
    tournaments = workflow["tournaments"]
    if isinstance(tournaments, dict):
        return tournaments[theme]
    return next(row for row in tournaments if row["theme"] == theme)


def codes(rows):
    return {row["code"] if isinstance(row, dict) else row for row in rows}


def candidates(workflow):
    return {row["code"]: row for row in tournament(workflow)["candidates"]}


def test_workflow_preserves_all_source_inputs_and_trade_roles():
    result, pools, sessions, grouped = fixture_market()
    before = deepcopy((result, pools, sessions, grouped))
    workflow = attach(result, pools, sessions, grouped)
    assert result == {**before[0], "workflow": workflow}
    assert (pools, sessions, grouped) == before[1:]
    assert len(workflow["stages"]) == 5
    assert workflow["notice"]
    assert workflow["status"] == "observing"
    assert all(stage["status"] in {"observing", "partial", "unavailable", "paused"}
               for stage in workflow["stages"])


def test_tournament_candidates_include_current_and_immediate_previous_members():
    result, pools, sessions, grouped = fixture_market()
    rows = candidates(attach(result, pools, sessions, grouped))
    assert set(rows) == {"sz.000721", "sz.000888", "sz.000889", "sz.000999", "sz.001111"}
    assert rows["sz.000721"]["previous_lbc"] == 2
    assert rows["sz.000721"]["progression"] == "连板晋级"
    assert rows["sz.000999"]["previous_lbc"] == 3
    assert rows["sz.000999"]["progression"] == "未在最新涨停池，不能据此判定退潮"
    # A stock last seen four sessions ago must not inherit that old height as yesterday's.
    assert rows["sz.001111"]["previous_lbc"] in (None, 0)
    assert rows["sz.001111"]["progression"] == "新进入题材涨停样本"
    assert rows["sz.000721"]["pool_metrics_date"] == "2026-12-11"
    assert rows["sz.000999"]["pool_metrics_date"] == "2026-12-10"


def test_opening_leaders_include_first_boards_and_keep_earliest_ties():
    result, pools, sessions, grouped = fixture_market()
    theme = tournament(attach(result, pools, sessions, grouped))
    assert codes(theme["opening_leaders"]) == {"sz.000888", "sz.000889"}
    assert codes(theme["exchange_opening_leaders"]) == {"sz.000888", "sz.000889"}


@pytest.mark.parametrize("bad_time", ["", "09:61:00", "09:30", "not-a-time"])
def test_missing_or_invalid_first_seal_suppresses_false_earliest_claim(bad_time):
    result, pools, sessions, grouped = fixture_market()
    next(row for row in result["items"] if row["code"] == "sz.000721")["first_seal"] = bad_time
    theme = tournament(attach(result, pools, sessions, grouped))
    assert not theme["opening_leaders"]


def test_exchange_opening_ignores_one_word_without_ignoring_real_earliest_exchange():
    result, pools, sessions, grouped = fixture_market()
    for row in result["items"]:
        if row["code"] in {"sz.000888", "sz.000889"}:
            row["board_type"] = "一字板"
    theme = tournament(attach(result, pools, sessions, grouped))
    assert codes(theme["opening_leaders"]) == {"sz.000888", "sz.000889"}
    assert codes(theme["exchange_opening_leaders"]) == {"sz.000721"}


def test_absent_previous_pool_is_unknown_instead_of_elimination():
    result, pools, sessions, grouped = fixture_market()
    pools.pop("20261210")
    result.update(complete=False, days=4, missing_dates=["2026-12-10"])
    workflow = attach(result, pools, sessions, grouped)
    text = str(workflow)
    assert "未知" in text or "未核验" in text or "缺失" in text
    assert workflow["status"] == "paused"
    for theme in workflow["tournaments"]:
        for row in theme["candidates"]:
            assert row.get("previous_lbc") is None
            assert row["progression"] == "前日样本不足，未核验晋级"


def test_missing_latest_pool_cannot_publish_positive_opening_leaders():
    result, pools, sessions, grouped = fixture_market()
    pools.pop(SESSIONS[0])
    result.update(complete=False, days=4, missing_dates=["2026-12-11"])
    workflow = attach(result, pools, sessions, grouped)
    assert workflow["status"] == "paused"
    for theme in workflow["tournaments"]:
        assert not theme["opening_leaders"]
        assert not theme["exchange_opening_leaders"]


def test_ladder_marks_real_height_gap_without_inventing_members():
    result, pools, sessions, grouped = fixture_market()
    theme = tournament(attach(result, pools, sessions, grouped))
    assert 2 in theme["ladder_gaps"]
    assert theme["ladder_status"]
    assert {(level["boards"], level["count"]) for level in theme["ladder"]} == {(1, 3), (3, 1)}
    assert codes(theme["candidates"]) <= {row["code"] for row in result["items"]}


def test_unverified_theme_does_not_publish_confirmed_tournament_picks():
    result, pools, sessions, grouped = fixture_market()
    result["theme_complete"] = False
    workflow = attach(result, pools, sessions, grouped)
    assert workflow["status"] == "paused"
    for theme in workflow["tournaments"]:
        assert not theme["opening_leaders"]
        assert not theme["exchange_opening_leaders"]


def test_unverified_quote_does_not_promote_a_runner_up_or_claim_complete_ladder():
    result, pools, sessions, grouped = fixture_market()
    next(row for row in result["items"] if row["code"] == "sz.000888")["quote_status"] = "unavailable"
    theme = tournament(attach(result, pools, sessions, grouped))
    assert theme["status"] == "paused"
    assert not theme["opening_leaders"]
    assert not theme["exchange_opening_leaders"]
    assert theme["ladder_gaps"] == []
    assert "未完整核验" in theme["ladder_status"]
    rows = {row["code"]: row for row in theme["candidates"]}
    assert rows["sz.000888"]["progression"] == "报价未核验"


@pytest.mark.parametrize("board_type,turn", [("", 8.), ("未知", 8.), ("换手板", None), ("T字板", 0.)])
def test_incomplete_exchange_members_cannot_crown_known_runner_up(board_type, turn):
    result, pools, sessions, grouped = fixture_market()
    row = next(row for row in result["items"] if row["code"] == "sz.000888")
    row.update(board_type=board_type, turn=turn)
    theme = tournament(attach(result, pools, sessions, grouped))
    assert theme["opening_leaders"]
    assert not theme["exchange_opening_leaders"]
    assert "不全" in theme["notice"]


def test_nonconsecutive_height_is_retained_without_claiming_promotion():
    result, pools, sessions, grouped = fixture_market()
    next(row for row in result["items"] if row["code"] == "sz.000721")["current_lbc"] = 4
    rows = candidates(attach(result, pools, sessions, grouped))
    assert rows["sz.000721"]["previous_lbc"] == 2
    assert rows["sz.000721"]["progression"] == "仍在最新涨停池"


def test_breadth_keeps_chronological_sessions_and_missing_is_not_valid_zero():
    result, pools, sessions, grouped = fixture_market()
    pools.pop("20261210")
    result.update(complete=False, days=4, missing_dates=["2026-12-10"])
    workflow = attach(result, pools, sessions, grouped)
    assert [row["date"] for row in workflow["market_breadth"]] == [
        "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-11"]
    assert workflow["market_breadth"][-1] == {
        "date": "2026-12-11", "limit_up_count": 4, "multi_board_count": 1, "highest_board": 3}


def test_one_session_cannot_claim_adjacent_day_promotion():
    result, pools, sessions, grouped = fixture_market()
    result.update(days=1, requested_days=1)
    workflow = attach(result, {SESSIONS[0]: pools[SESSIONS[0]]}, SESSIONS[:1], grouped)
    for row in candidates(workflow).values():
        assert row["previous_lbc"] is None
        assert row["progression"] == "前日样本不足，未核验晋级"


def test_opening_stage_is_unavailable_without_actual_earliest_seal_evidence():
    result, pools, sessions, grouped = fixture_market()
    for row in result["items"]:
        row["first_seal"] = ""
    workflow = attach(result, pools, sessions, grouped)
    assert next(stage for stage in workflow["stages"] if stage["key"] == "opening")["status"] == "unavailable"


def test_direct_workflow_attachment_does_not_invent_new_evidence_date_from_wall_clock():
    result, pools, sessions, grouped = fixture_market()
    assert attach(result, pools, sessions, grouped)["evidence_date"] == result["trade_date"]


CODE = "sz.000721"
DAY = "2026-12-11"
PREVIOUS_DAY = "2026-12-10"


def snapshot(**changes):
    return dict({"code": CODE, "date": DAY, "quote_ts": "20261211150000",
                 "open": 10.5, "high": 11., "low": 10.2, "close": 11.,
                 "prev_close": 10., "pctChg": 10., "amount": 8e8,
                 "volume": 75e6, "turn": 8., "limit_up": 11., "is_delisted": False},
                **changes)


def intraday(**changes):
    quote = snapshot()
    quote.pop("code")
    return dict({"code": CODE, "date": DAY, "quote_ts": "20261211150000",
                 "prev_close": 10., "quote": quote,
                 "points": [{"hhmm": "09:30", "price": 10.5, "avg": 10.5, "vol": 1e6},
                            {"hhmm": "14:59", "price": 10.9, "avg": 10.7, "vol": 2e6},
                            {"hhmm": "15:00", "price": 11., "avg": 10.8, "vol": 3e6}]},
                **changes)


def previous(**changes):
    return dict({"code": CODE, "date": PREVIOUS_DAY, "open": 9.8, "high": 10.,
                 "low": 9.5, "close": 10., "volume": 50e6, "amount": 5e8}, **changes)


def run_checks(snap=None, intra=None, prev=None, *, day=DAY, previous_date=PREVIOUS_DAY,
               expected_previous_date=PREVIOUS_DAY, auction_amount=5e7,
               auction_source="verified_ledger"):
    return sync._leader_candidate_checks(
        CODE, day, snapshot() if snap is None else snap,
        intraday() if intra is None else intra,
        previous_date, previous() if prev is None else prev,
        auction_amount, auction_source,
        expected_previous_date=expected_previous_date)


def by_check(result):
    return {row["key"]: row for row in result["checks"]}


def test_candidate_checks_are_observations_and_leave_inputs_unchanged():
    snap, intra, prev = snapshot(), intraday(), previous()
    original = deepcopy((snap, intra, prev))
    result = run_checks(snap, intra, prev)
    assert (snap, intra, prev) == original
    assert result["status"] in {"观察", "observing"}
    checks = by_check(result)
    assert set(checks) == {"opening", "auction_ratio", "vwap", "weak_to_strong",
                           "catalyst", "disclosure", "limit_orders", "leadership"}
    assert all(set(("key", "label", "status", "value", "notice")) <= row.keys()
               for row in checks.values())
    assert checks["opening"]["status"] == "observed"
    assert checks["auction_ratio"]["status"] == "observed"
    assert checks["vwap"]["status"] == "observed"
    for key in ("catalyst", "disclosure", "limit_orders", "leadership"):
        assert checks[key]["status"] == "unavailable"


@pytest.mark.parametrize("open_price,expected", [
    (10.3, "observed"), (10.7, "observed"), (10.299, "not_met"),
    (10.701, "not_met"), (10., "not_met"), (9.9, "not_met"),
    (None, "unavailable"), (True, "unavailable"), (float("nan"), "unavailable"),
])
def test_opening_gap_uses_unrounded_three_to_seven_percent(open_price, expected):
    assert by_check(run_checks(snapshot(open=open_price)))["opening"]["status"] == expected


@pytest.mark.parametrize("ratio,expected", [
    (.08, "observed"), (.15, "observed"), (.079999, "not_met"),
    (.150001, "not_met"), (0., "unavailable"),
])
def test_auction_ratio_compares_raw_yuan_amounts_without_rounding(ratio, expected):
    result = run_checks(auction_amount=5e8 * ratio)
    assert by_check(result)["auction_ratio"]["status"] == expected


@pytest.mark.parametrize("source", ["snapshot_0925", "trends_0925", "trades_0925", "verified_ledger"])
def test_auction_ratio_accepts_only_verified_0925_source_contracts(source):
    assert by_check(run_checks(auction_source=source))["auction_ratio"]["status"] == "observed"


@pytest.mark.parametrize("changes", [
    {"auction_source": ""}, {"auction_source": "intraday_cumulative"},
    {"auction_amount": None}, {"auction_amount": True}, {"auction_amount": float("inf")},
    {"previous_date": "2026-12-09"}, {"expected_previous_date": ""},
    {"expected_previous_date": "2026-12-09"}, {"previous_date": DAY},
    {"prev": {}}, {"prev": previous(date="2026-12-09")},
    {"prev": previous(code="sz.000888")},
    {"prev": previous(amount=None)}, {"prev": previous(amount=0)},
    {"prev": previous(amount=True)},
])
def test_unconfirmed_auction_provenance_or_previous_session_remains_unknown(changes):
    assert by_check(run_checks(**changes))["auction_ratio"]["status"] == "unavailable"


@pytest.mark.parametrize("change", [
    {"date": "2026-12-10", "quote_ts": "20261210150000"},
    {"quote_ts": ""}, {"quote_ts": "20261211170000"},
    {"prev_close": None}, {"prev_close": 0}, {"prev_close": True},
    {"pctChg": 8.}, {"close": None},
    {"code": "sz.000888"},
])
def test_invalid_snapshot_cannot_generate_positive_current_checks(change):
    checks = by_check(run_checks(snap=snapshot(**change)))
    for key in ("opening", "vwap", "weak_to_strong"):
        assert checks[key]["status"] == "unavailable"


@pytest.mark.parametrize("problem", ["date", "code", "metadata", "reverse", "duplicate", "gap", "future_minute", "bad_time"])
def test_vwap_requires_consistent_date_quote_time_and_strictly_increasing_points(problem):
    intra = intraday()
    if problem == "date": intra["date"] = "2026-12-10"
    if problem == "code": intra["code"] = "sz.000888"
    if problem == "metadata": intra["quote"]["quote_ts"] = ""
    if problem == "reverse": intra["points"].reverse()
    if problem == "duplicate": intra["points"][-1]["hhmm"] = "14:59"
    if problem == "gap": intra["points"][-1]["hhmm"] = "14:58"
    if problem == "future_minute": intra["points"][-1]["hhmm"] = "15:02"
    if problem == "bad_time": intra["points"][-1]["hhmm"] = "15:61"
    assert by_check(run_checks(intra=intra))["vwap"]["status"] == "unavailable"


@pytest.mark.parametrize("invalid", [None, 0, True, float("nan"), float("inf")])
def test_any_missing_or_invalid_vwap_average_prevents_support_claim(invalid):
    intra = intraday()
    intra["points"][0]["avg"] = invalid
    result = by_check(run_checks(intra=intra))["vwap"]
    assert result["status"] == "unavailable"
    assert result["notice"]


def test_vwap_sampling_is_observation_and_never_promises_support():
    result = by_check(run_checks())["vwap"]
    assert result["status"] == "observed"
    assert any(word in result["notice"] for word in ("观察", "采样", "样本"))
    assert not any(word in result["notice"] for word in ("保证支撑", "必然支撑", "确保上涨"))


def test_vwap_accepts_exactly_one_minute_lag():
    intra = intraday()
    intra["points"].pop()
    assert by_check(run_checks(intra=intra))["vwap"]["status"] == "observed"


@pytest.mark.parametrize("stamp", ["", "20261211145900", "20261210150000", "20261211150001"])
def test_vwap_top_level_quote_timestamp_must_match_nested_quote(stamp):
    intra = intraday()
    intra["quote_ts"] = stamp
    assert by_check(run_checks(intra=intra))["vwap"]["status"] == "unavailable"


@pytest.mark.parametrize("pct,previous_open,expected", [
    (.5, 9.8, "observed"), (3., 9.8, "not_met"), (3., 10.1, "observed"),
])
def test_weak_to_strong_uses_adjacent_actual_daily_structure(pct, previous_open, expected):
    row = previous(open=previous_open, high=10.2, pctChg=pct)
    check = by_check(run_checks(prev=row))["weak_to_strong"]
    assert check["status"] == expected
    assert "不等于" in check["notice"]


def freeze_cn(monkeypatch, year=2026, month=12, day=11, hour=9, minute=26, second=0):
    fixed = datetime(year, month, day, hour, minute, second, tzinfo=sync._CHINA_TZ)
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)
    monkeypatch.setattr(sync, "datetime", Frozen)
    return fixed


def auction_snapshot(**changes):
    return snapshot(quote_ts="20261211092530", open=10.5, high=10.5, low=10.5,
                    close=10.5, pctChg=5., amount=5e7, volume=5e7 / 10.5, **changes)


@pytest.mark.parametrize("minute,stamp", [(26, "20261211092530"), (29, "20261211092900")])
def test_auction_evidence_accepts_strict_local_quote_without_relaxing_global_clock(monkeypatch, minute, stamp):
    freeze_cn(monkeypatch, minute=minute)
    snap = auction_snapshot()
    snap["quote_ts"] = stamp
    assert sync._snapshot_quote_metadata(snap, DAY)["quote_status"] == "stale"
    result = run_checks(snap=snap, intra={}, auction_source="snapshot_0925")
    checks = by_check(result)
    assert checks["opening"]["status"] == "observed"
    assert checks["auction_ratio"]["status"] == "observed"
    assert checks["vwap"]["status"] == "unavailable"


@pytest.mark.parametrize("problem", [
    "weekend", "wrong_day", "wrong_code", "future_time", "before_match",
    "missing_time", "unequal_price", "zero_amount", "bool_amount", "money_volume_conflict",
])
def test_local_auction_quote_rejects_unconfirmed_time_identity_or_execution_values(monkeypatch, problem):
    freeze_cn(monkeypatch)
    snap = auction_snapshot()
    day, previous_date = DAY, PREVIOUS_DAY
    prev = previous()
    if problem == "weekend":
        freeze_cn(monkeypatch, day=12)
        day, previous_date = "2026-12-12", DAY
        snap.update(date=day, quote_ts="20261212092530")
        prev["date"] = previous_date
    if problem == "wrong_day": snap.update(date="2026-12-10", quote_ts="20261210092530")
    if problem == "wrong_code": snap["code"] = "sz.000888"
    if problem == "future_time": snap["quote_ts"] = "20261211092601"
    if problem == "before_match": snap["quote_ts"] = "20261211092459"
    if problem == "missing_time": snap["quote_ts"] = ""
    if problem == "unequal_price": snap["high"] = 10.6
    if problem == "zero_amount": snap["amount"] = 0
    if problem == "bool_amount": snap["amount"] = True
    if problem == "money_volume_conflict": snap["volume"] = 100.
    checks = by_check(run_checks(snap=snap, intra={}, prev=prev, day=day,
                                 previous_date=previous_date,
                                 expected_previous_date=previous_date, auction_source="snapshot_0925"))
    assert checks["opening"]["status"] == "unavailable"
    assert checks["auction_ratio"]["status"] == "unavailable"


def test_local_auction_amount_must_match_snapshot_execution_amount(monkeypatch):
    freeze_cn(monkeypatch)
    result = run_checks(snap=auction_snapshot(), intra={}, auction_amount=4e7,
                        auction_source="snapshot_0925")
    assert by_check(result)["auction_ratio"]["status"] == "unavailable"


def test_local_auction_quote_does_not_accept_old_preopen_snapshot(monkeypatch):
    freeze_cn(monkeypatch, minute=29)
    checks = by_check(run_checks(snap=auction_snapshot(), intra={}, auction_source="snapshot_0925"))
    assert checks["opening"]["status"] == "unavailable"
    assert checks["auction_ratio"]["status"] == "unavailable"


def asgi_evidence_request(params, method="GET"):
    import web_server
    response = {"status": None, "chunks": []}
    delivered = False
    done = asyncio.Event()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "scheme": "http", "path": "/api/leaders/evidence",
             "raw_path": b"/api/leaders/evidence", "query_string": urlencode(params).encode(),
             "headers": [(b"host", b"testserver")], "client": ("127.0.0.1", 0),
             "server": ("testserver", 8506)}
    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}
    async def send(message):
        if message["type"] == "http.response.start": response["status"] = message["status"]
        if message["type"] == "http.response.body":
            response["chunks"].append(message.get("body", b""))
            if not message.get("more_body", False): done.set()
    async def run():
        await web_server.web_app(scope, receive, send)
    asyncio.run(run())
    body = b"".join(response["chunks"])
    return response["status"], json.loads(body) if body.startswith(b"{") else body.decode()


@pytest.mark.parametrize("params", [
    {}, {"date": DAY}, {"code": CODE}, {"code": "000721", "date": DAY},
    {"code": "bj.920001", "date": DAY}, {"code": "sz.0007210", "date": DAY},
    {"code": "sz.０００７２１", "date": DAY}, {"code": CODE, "date": "2026-2-1"},
    {"code": CODE, "date": "2026-02-30"}, {"code": CODE, "date": "20261211"},
    {"code": CODE, "date": "2026-12-11T00:00:00"},
])
def test_evidence_api_rejects_bad_code_and_non_iso_date_before_provider(monkeypatch, params):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid API input must not reach provider")
    monkeypatch.setattr(sync, "fetch_leader_candidate_evidence", forbidden)
    status, body = asgi_evidence_request(params)
    assert status == 400
    assert body["error"]


@pytest.mark.parametrize("error,status", [
    (ValueError("只核验最新已确认交易日"), 400),
    (RuntimeError("upstream timeout with private details"), 503),
])
def test_evidence_api_returns_explicit_error_without_previous_success_fallback(monkeypatch, error, status):
    def provider(*args):
        raise error
    monkeypatch.setattr(sync, "fetch_leader_candidate_evidence", provider)
    actual, body = asgi_evidence_request({"code": CODE, "date": DAY})
    assert actual == status
    assert body["error"]
    assert "checks" not in body
    if status == 503: assert "private details" not in body["error"]


def test_evidence_api_success_get_is_exact_passthrough_and_post_is_not_allowed(monkeypatch):
    calls = []
    result = {"code": CODE, "trade_date": DAY, "status": "observing", "checks": []}
    def provider(code, day):
        calls.append((code, day))
        return result
    monkeypatch.setattr(sync, "fetch_leader_candidate_evidence", provider)
    status, body = asgi_evidence_request({"code": CODE, "date": DAY})
    assert status == 200 and body == result
    assert calls == [(CODE, DAY)]
    status, _ = asgi_evidence_request({"code": CODE, "date": DAY}, method="POST")
    assert status == 405
    assert calls == [(CODE, DAY)]


def wrapper_sources(monkeypatch, *, snap=None, observations=None, ledger=None,
                    prev_date=PREVIOUS_DAY, prev=None, minute=None):
    calls = []
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **k: ["20261211", "20261210"])
    def quote_fetch(codes, **kwargs):
        calls.append(("snapshot", list(codes)))
        return {CODE: snapshot() if snap is None else snap}
    def minute_fetch(code, **kwargs):
        calls.append(("minute", code, kwargs))
        return intraday() if minute is None else minute
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", quote_fetch)
    monkeypatch.setattr(sync, "fetch_intraday_minute", minute_fetch)
    monkeypatch.setattr(db, "prev_day_summary", lambda day: (prev_date, {CODE: previous() if prev is None else prev}))
    monkeypatch.setattr(db, "auction_observations_load", lambda day: observations or {})
    monkeypatch.setattr(db, "auction_log_verified_amounts", lambda day, **kwargs: ledger or {})
    monkeypatch.setattr(sync, "fetch_auction_amount", lambda *args: calls.append(("trends", args)) or None)
    monkeypatch.setattr(sync, "fetch_tencent_auction_amount", lambda *args: calls.append(("trades", args)) or None)
    def forbidden(*args, **kwargs):
        raise AssertionError("evidence GET must not scan, trade, install a service or write data")
    import engine
    import paper_trader
    import resident
    import web_server
    for module, name in ((sync, "fetch_market_leaders"), (sync, "_build_market_leaders"),
                         (sync, "scan_call_auction"), (engine, "screen"),
                         (paper_trader, "select_good_stocks"), (web_server, "_run_screen_core"),
                         (resident, "set_enabled"), (db, "connect"), (db, "_setting_set"),
                         (db, "auction_log_save"), (db, "auction_observations_save"),
                         (db, "_cache_write")):
        monkeypatch.setattr(module, name, forbidden)
    return calls


@pytest.mark.parametrize("code,day", [
    ("000721", DAY), ("bj.920001", DAY), (CODE, "2026-2-1"),
    (CODE, "2026-02-30"), (CODE, "2026-12-10"),
])
def test_wrapper_rejects_bad_identity_or_unselected_day_before_single_stock_fetch(monkeypatch, code, day):
    calls = wrapper_sources(monkeypatch)
    with pytest.raises(ValueError):
        sync.fetch_leader_candidate_evidence(code, day)
    assert calls == []


def test_success_get_runs_only_single_stock_read_sources(monkeypatch):
    calls = wrapper_sources(monkeypatch, ledger={CODE: 5e7})
    status, result = asgi_evidence_request({"code": CODE, "date": DAY})
    assert status == 200
    assert result["code"] == CODE and result["trade_date"] == DAY
    assert by_check(result)["auction_ratio"]["status"] == "observed"
    assert ("snapshot", [CODE]) in calls
    assert ("minute", CODE, {"include_auction": False}) in calls
    assert len(calls) == 2


def test_wrapper_missing_previous_session_does_not_substitute_older_local_day(monkeypatch):
    wrapper_sources(monkeypatch, ledger={CODE: 5e7}, prev_date="2026-12-09",
                    prev=previous(date="2026-12-09"))
    result = sync.fetch_leader_candidate_evidence(CODE, DAY)
    assert by_check(result)["auction_ratio"]["status"] == "unavailable"
    assert by_check(result)["weak_to_strong"]["status"] == "unavailable"


def test_wrapper_recovers_valid_auction_observation_during_preopen(monkeypatch):
    freeze_cn(monkeypatch)
    observation = {CODE: {"open": 10.5, "prev_close": 10., "amount": 5e7,
                          "quote_ts": "20261211092530"}}
    calls = wrapper_sources(monkeypatch, snap=auction_snapshot(), observations=observation, minute={})
    result = sync.fetch_leader_candidate_evidence(CODE, DAY)
    assert by_check(result)["auction_ratio"]["status"] == "observed"
    assert "snapshot_0925" in by_check(result)["auction_ratio"]["notice"]
    assert len(calls) == 2


@pytest.mark.parametrize("change,expected", [
    ({"quote_ts": "20261210092530"}, "observed"),
    ({"quote_ts": "20261211092601"}, "observed"),
    ({"quote_ts": "20261211092459"}, "observed"),
    ({"open": 10.6}, "observed"), ({"prev_close": 9.9}, "observed"),
    ({"amount": 4e7}, "unavailable"), ({"amount": True}, "observed"),
])
def test_wrapper_does_not_turn_conflicting_saved_observation_into_verified_amount(monkeypatch, change, expected):
    freeze_cn(monkeypatch)
    observation = {CODE: {"open": 10.5, "prev_close": 10., "amount": 5e7,
                          "quote_ts": "20261211092530", **change}}
    wrapper_sources(monkeypatch, snap=auction_snapshot(), observations=observation, minute={})
    result = sync.fetch_leader_candidate_evidence(CODE, DAY)
    check = by_check(result)["auction_ratio"]
    assert check["status"] == expected
    if expected == "observed": assert "50000000.00元" in check["value"]


def test_wrapper_api_calendar_upstream_failure_is_explicit_503(monkeypatch):
    calls = wrapper_sources(monkeypatch)
    def calendar_failure(*args, **kwargs):
        raise RuntimeError("calendar provider unavailable")
    monkeypatch.setattr(sync, "_leader_sessions", calendar_failure)
    status, body = asgi_evidence_request({"code": CODE, "date": DAY})
    assert status == 503
    assert body["error"]
    assert calls == []


def test_wrapper_current_preopen_can_verify_today_before_index_adds_today_session(monkeypatch):
    freeze_cn(monkeypatch)
    calls = wrapper_sources(monkeypatch, snap=auction_snapshot(), minute={})
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **k: ["20261210", "20261209"])
    result = sync.fetch_leader_candidate_evidence(CODE, DAY)
    checks = by_check(result)
    assert result["trade_date"] == DAY
    assert checks["opening"]["status"] == "observed"
    assert checks["auction_ratio"]["status"] == "observed"
    assert PREVIOUS_DAY in checks["auction_ratio"]["value"]
    assert "snapshot_0925" in checks["auction_ratio"]["notice"]
    assert len(calls) == 2


@pytest.mark.parametrize("problem", ["weekend", "missing_today_snapshot", "wrong_code", "future_time"])
def test_wrapper_cannot_assume_today_session_without_valid_current_auction_snapshot(monkeypatch, problem):
    freeze_cn(monkeypatch)
    snap, day = auction_snapshot(), DAY
    sessions = ["20261210", "20261209"]
    if problem == "weekend":
        freeze_cn(monkeypatch, day=12)
        day, sessions = "2026-12-12", ["20261211", "20261210"]
        snap.update(date=day, quote_ts="20261212092530")
    if problem == "missing_today_snapshot": snap = snapshot(date=PREVIOUS_DAY, quote_ts="20261210150000")
    if problem == "wrong_code": snap["code"] = "sz.000888"
    if problem == "future_time": snap["quote_ts"] = "20261211092601"
    wrapper_sources(monkeypatch, snap=snap, minute={})
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **k: sessions)
    status, body = asgi_evidence_request({"code": CODE, "date": day})
    assert status == 400
    assert "09:25" in body["error"]


@pytest.mark.parametrize("kind,evidence_date", [
    ("fresh_auction", DAY), ("previous_close", PREVIOUS_DAY), ("wrong_code", PREVIOUS_DAY),
])
def test_builder_evidence_date_changes_only_after_real_fresh_auction_quote(monkeypatch, kind, evidence_date):
    freeze_cn(monkeypatch)
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **k: ["20261210"])
    monkeypatch.setattr(sync, "_fetch_zt_pool_day", lambda *a, **k: [pool_row("000721", 2)])
    snap = auction_snapshot()
    if kind == "previous_close": snap = snapshot(date=PREVIOUS_DAY, quote_ts="20261210150000")
    if kind == "wrong_code": snap["code"] = "sz.000888"
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    result = sync._build_market_leaders(1, True)
    assert result["trade_date"] == PREVIOUS_DAY
    assert result["workflow"]["evidence_date"] == evidence_date
    assert result["items"][0]["last_zt_date"] == PREVIOUS_DAY


@pytest.mark.parametrize("raw_pct,available,expected", [
    (None, False, "unavailable"), ("", False, "unavailable"),
    (0., True, "observed"), (float("inf"), False, "unavailable"),
])
def test_real_previous_day_summary_preserves_missing_pct_provenance(monkeypatch, raw_pct, available, expected):
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE TABLE daily (date TEXT, code TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, amount REAL, turn REAL, turn_source TEXT, pctChg REAL)")
        connection.execute("INSERT INTO daily VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (PREVIOUS_DAY, CODE, 9.8, 10.2, 9.5, 10., 50e6, 5e8, 5., "verified", raw_pct))
        monkeypatch.setattr(db, "_init_cache", lambda: None)
        monkeypatch.setattr(db, "connect", lambda **kwargs: connection)
        actual_day, rows = db.prev_day_summary(DAY)
        assert actual_day == PREVIOUS_DAY
        assert rows[CODE]["pctChg_available"] is available
        if raw_pct in (None, "", 0.): assert rows[CODE]["pctChg"] == 0.
        check = by_check(run_checks(prev=rows[CODE]))["weak_to_strong"]
        assert check["status"] == expected
    finally:
        connection.close()


def mutable_clock(monkeypatch, initial):
    wall = {"now": initial}
    class MovingClock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = wall["now"]
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)
    monkeypatch.setattr(sync, "datetime", MovingClock)
    return wall


@pytest.mark.parametrize("truly_future", [False, True])
def test_wrapper_uses_response_time_for_new_auction_snapshot(monkeypatch, truly_future):
    initial = datetime(2026, 12, 11, 9, 26, 0, tzinfo=sync._CHINA_TZ)
    wall = mutable_clock(monkeypatch, initial)
    wrapper_sources(monkeypatch, minute={})
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **k: ["20261210", "20261209"])
    def fetch_after_network(codes, **kwargs):
        assert codes == [CODE]
        wall["now"] = initial.replace(second=2)
        snap = auction_snapshot()
        snap["quote_ts"] = "20261211092603" if truly_future else "20261211092602"
        return {CODE: snap}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", fetch_after_network)
    if truly_future:
        with pytest.raises(ValueError, match="09:25"):
            sync.fetch_leader_candidate_evidence(CODE, DAY)
    else:
        result = sync.fetch_leader_candidate_evidence(CODE, DAY)
        assert result["quote_asof"] == "2026-12-11 09:26:02"
        assert by_check(result)["auction_ratio"]["status"] == "observed"


@pytest.mark.parametrize("truly_future", [False, True])
def test_builder_uses_response_time_for_current_market_quote(monkeypatch, truly_future):
    initial = datetime(2026, 12, 11, 10, 1, 0, tzinfo=sync._CHINA_TZ)
    wall = mutable_clock(monkeypatch, initial)
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **k: ["20261211"])
    monkeypatch.setattr(sync, "_fetch_zt_pool_day", lambda *a, **k: [pool_row("000721", 2)])
    def fetch_after_network(*args, **kwargs):
        wall["now"] = initial.replace(second=2)
        return {CODE: snapshot(quote_ts="20261211100103" if truly_future else "20261211100102")}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", fetch_after_network)
    result = sync._build_market_leaders(1, True)
    row = result["items"][0]
    if truly_future:
        assert row["live_price"] is None
        assert row["quote_status"] not in ("live", "snapshot")
    else:
        assert row["live_price"] == 11.
        assert row["quote_status"] == "live"
        assert row["quote_asof"] == "2026-12-11 10:01:02"


@pytest.mark.parametrize("truly_future", [False, True])
def test_builder_evidence_date_checks_clock_after_preopen_response(monkeypatch, truly_future):
    initial = datetime(2026, 12, 11, 9, 24, 59, tzinfo=sync._CHINA_TZ)
    wall = mutable_clock(monkeypatch, initial)
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **k: ["20261210"])
    monkeypatch.setattr(sync, "_fetch_zt_pool_day", lambda *a, **k: [pool_row("000721", 2)])
    def fetch_after_network(*args, **kwargs):
        wall["now"] = initial.replace(minute=25, second=1)
        snap = auction_snapshot()
        snap["quote_ts"] = "20261211092502" if truly_future else "20261211092501"
        return {CODE: snap}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", fetch_after_network)
    result = sync._build_market_leaders(1, True)
    assert result["trade_date"] == PREVIOUS_DAY
    assert result["workflow"]["evidence_date"] == (PREVIOUS_DAY if truly_future else DAY)
