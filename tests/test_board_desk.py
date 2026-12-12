"""Isolated quote/evidence/HTTP checks; never mutate the user's paper account."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import uuid

import pytest

import board_desk as board
import db
import paper_trader as paper
import sync
from test_security import _call


def quote(stamp="20261210100000", price=10.8, **patch):
    return dict(code="sh.600001", name="测试主板", date=stamp[:4]+"-"+stamp[4:6]+"-"+stamp[6:8],
                quote_ts=stamp, close=price, prev_close=10., open=10., high=11., low=10.,
                limit_up=11., limit_down=9., volume=1000000, amount=10500000.,
                pctChg=round((price / 10 - 1) * 100, 2), turn=4., isST="0", is_delisted=False,
                best_bid=round(price-.01, 2), best_bid_shares=10000, best_ask=round(price+.01, 2),
                best_ask_shares=10000) | patch


@pytest.fixture
def isolated(monkeypatch):
    folder = Path(__file__).resolve().parents[1] / ".pytest_tmp" / uuid.uuid4().hex
    folder.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", folder / "board.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    now = [datetime(2026, 12, 10, 10, tzinfo=sync._CHINA_TZ)]
    monkeypatch.setattr(board, "_now", lambda: now[0])
    monkeypatch.setattr(paper, "_now_cn", lambda: now[0])
    monkeypatch.setattr(paper, "_MANAGER", paper.PaperTradingManager())
    monkeypatch.setattr(board, "_DESK", board.BoardDesk())
    with db.connect() as conn:
        conn.executemany("INSERT INTO stock_names VALUES (?,?)", [("sh.600001", "测试主板"), ("sz.000001", "另一主板")])
        conn.execute("INSERT INTO daily(code,date,open,high,low,close,volume,amount,pctChg,isST) VALUES ('sh.600001','2026-12-09',10,10,10,10,1000000,10000000,0,'0')")
    raw = {"sh.600001": quote()}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda codes, **kw: {c: raw[c] for c in codes if c in raw})
    db.paper_account_get()
    yield board.get_desk(), now, raw
    db._invalidate_status_cache()
    shutil.rmtree(folder, ignore_errors=True)


@pytest.mark.parametrize("patch", [
    {"close": True}, {"close": float("nan")}, {"close": float("inf")}, {"close": "10.8"},
    {"close": 10.805}, {"limit_up": None}, {"limit_up": 10.}, {"limit_down": 12.},
    {"quote_ts": "202612101000"}, {"quote_ts": "20261310100000"}, {"quote_ts": "20261210100001"},
    {"date": "2026-12-09"}, {"code": "sz.000001"}, {"isST": None}, {"isST": "1"},
    {"name": "*ST风险"}, {"name": "退市整理"}, {"name": None},
    {"low": 10.9}, {"high": 11.01}, {"volume": 0}, {"volume": 1000},
    {"amount": -1}, {"amount": True}, {"pctChg": 9.}, {"best_bid": 10.9, "best_ask": 10.8},
    {"best_bid_shares": -1}, {"best_ask": 0, "best_ask_shares": 10},
])
def test_quote_rejects_invalid_identity_time_money_and_book(patch):
    with pytest.raises(ValueError):
        board.normalize_quote("sh.600001", quote(**patch), datetime(2026, 12, 10, 10, tzinfo=sync._CHINA_TZ))


def test_missing_book_and_turn_are_unknown_not_zero():
    now = datetime(2026, 12, 10, 10, tzinfo=sync._CHINA_TZ)
    q = board.normalize_quote("sh.600001", quote(price=11., best_bid=None, best_bid_shares=None,
                                               best_ask=None, best_ask_shares=None, turn=float("nan")), now)
    observed = board.observe(q)
    assert observed["state"] == "touch" and observed["turn"] is None and observed["bid_cents"] is None
    json.dumps(observed, allow_nan=False)


def test_causal_events_duplicate_conflicts_and_restart(isolated):
    desk, now, raw = isolated
    raw["sh.600001"] = quote(price=11., best_bid=11., best_bid_shares=100000, best_ask=0., best_ask_shares=0)
    state = desk.scan()
    item, = state["items"]
    assert item["state"] == "sealed" and item["previous_limit_up"] is None
    assert not item["decision"]["allowed"] and item["observed_opens"] == 0
    first = desk.replay(item["code"], item["day"])
    desk.scan()
    assert desk.replay(item["code"], item["day"]) == first
    raw["sh.600001"]["amount"] += 1
    assert not desk.scan()["items"][0]["fresh"]
    raw["sh.600001"] = quote("20261210100003", price=10.9, volume=1001000, amount=10510000.)
    now[0] += timedelta(seconds=3)
    opened = desk.scan()["items"][0]
    assert opened["state"] == "opened" and opened["observed_opens"] == 1
    raw["sh.600001"] = quote("20261210100006", price=11., volume=1002000, amount=10520000.,
                             best_bid=11., best_bid_shares=90000, best_ask=0., best_ask_shares=0)
    now[0] += timedelta(seconds=3)
    resealed = desk.scan()["items"][0]
    assert resealed["state"] == "resealed" and resealed["observed_reseals"] == 1
    saved = desk.replay(item["code"], item["day"])
    assert saved["samples"][:len(first["samples"])] == first["samples"]
    fresh_desk = board.BoardDesk()
    assert fresh_desk.replay(item["code"], item["day"]) == saved
    assert fresh_desk.state()["items"][0]["state"] == "resealed"
    assert saved["return_pct"] is None and saved["win_rate"] is None and not saved["execution_verified"]


@pytest.mark.parametrize("patch", [
    {"volume": 999999}, {"amount": 10499999.}, {"high": 10.9}, {"low": 10.01},
    {"limit_up": 11.01}, {"prev_close": 10.01, "pctChg": 7.89},
])
def test_same_day_cumulative_regression_rejected(isolated, patch):
    desk, now, raw = isolated
    desk.scan()
    raw["sh.600001"] = quote("20261210100003", **patch)
    now[0] += timedelta(seconds=3)
    state = desk.scan()
    assert state["errors"] and not state["items"][0]["fresh"]
    assert desk.replay("sh.600001", "2026-12-10")["count"] == 1


def test_book_audit_checks_tick_session_as_well_as_request_session(isolated):
    desk, now, raw = isolated
    now[0] = now[0].replace(hour=13, second=1)
    raw["sh.600001"] = quote("20261210125959")
    row = desk.scan()["items"][0]
    assert not next(check["passed"] for check in row["decision"]["checks"] if check["label"] == "打板行情时效")


def test_prior_day_response_cannot_refresh_or_backfill_a_current_scan(isolated):
    desk, now, raw = isolated
    desk.scan()
    raw["sh.600001"] = quote("20261209150000")
    now[0] += timedelta(seconds=2)
    state = desk.scan()
    assert not state["items"][0]["fresh"]
    assert state["items"][0]["quote_ts"] == "20261210100000"
    assert not desk.replay("sh.600001", "2026-12-09")["samples"]


def test_exact_prior_day_evidence_is_required(isolated):
    desk, now, raw = isolated
    board._storage()
    old_time = datetime(2026, 12, 9, 15, 0, tzinfo=sync._CHINA_TZ)
    old = board.normalize_quote("sh.600001", quote("20261209150000", price=10., high=10., amount=10000000.,
                                                  best_bid=9.99, best_ask=10.01), old_time)
    with db.connect() as conn:
        desk._store(old, conn, True)
    current = desk.scan()["items"][0]
    assert current["previous_limit_up"] is False
    assert "首板身份待核验" not in "；".join(current["decision"]["reasons"])
    # A later corporate action/reference-price conflict invalidates the previous-board evidence.
    with db.connect() as conn:
        prior = json.loads(conn.execute("SELECT payload FROM board_latest WHERE day='2026-12-09'").fetchone()[0])
        prior["close_cents"] = 999
        conn.execute("UPDATE board_latest SET payload=? WHERE day='2026-12-09'", (json.dumps(prior),))
    raw["sh.600001"] = quote("20261210100003", volume=1001000, amount=10510000.)
    now[0] += timedelta(seconds=3)
    assert desk.scan()["items"][0]["previous_limit_up"] is None


def test_stale_market_and_quotes_never_become_tradeable(isolated):
    desk, now, raw = isolated
    first = desk.scan()
    now[0] += timedelta(seconds=16)
    state = desk.state()
    assert state["market"]["stale"] and not state["items"][0]["fresh"]
    assert "3秒" in "；".join(state["items"][0]["decision"]["reasons"])
    assert not state["execution_allowed"] and not state["validation"]["passed"]
    assert first["market"]["fresh_count"] == 1 and first["market"]["open_ratio_pct"] == 100.
    assert first["market"]["yesterday_premium_pct"] is None
    assert first["market"]["coverage_pct"] == 50.


def test_requests_are_idempotent_blocked_and_cannot_touch_ledger(isolated):
    desk, now, raw = isolated
    desk.scan()
    def ledger():
        with db.connect() as conn:
            return {table: conn.execute("SELECT * FROM " + table).fetchall()
                    for table in ("paper_account", "paper_positions", "paper_trades", "paper_equity")}
    before = ledger()
    token = str(uuid.uuid4())
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: desk.request("sh.600001", "first", token), range(8)))
    assert all(r == results[0] for r in results)
    assert results[0]["status"] == "blocked" and results[0]["reserved_cash"] == results[0]["filled_shares"] == 0
    assert ledger() == before
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM board_requests").fetchone()[0] == 1
    with pytest.raises(ValueError, match="另一笔"):
        desk.request("sh.600001", "reseal", token)
    db._setting_set("paper_risk_lock", json.dumps({"reason": "测试紧急锁"}))
    assert "测试紧急锁" not in desk.request("sh.600001", "first", str(uuid.uuid4()))["reasons"]
    db.paper_account_reset()
    assert desk.state()["risk"]["account_lock_enabled"] is False
    assert not desk.state()["risk"]["latched"]
    assert board.BoardDesk().state()["requests"][0]["status"] == "blocked"


def test_watch_limit_replay_errors_and_exact_budget(isolated):
    desk, now, raw = isolated
    state = desk.watch("sh.600001")
    assert state["items"][0]["state"] == "missing"
    assert desk.watch("sh.600001")["watches"] == ["sh.600001"]
    with pytest.raises(ValueError):
        desk.watch("sh.688001")
    with pytest.raises(ValueError):
        desk.watch("sh.600999")
    assert desk.watch("sh.600001", True)["watches"] == []
    for day in ("2026-02-30", "2026-12-11", None):
        with pytest.raises(ValueError):
            desk.replay("sh.600001", day)
    item = desk.scan()["items"][0]
    assert item["budget"]["shares"] == 900  # 10% of 100000, price 11, commission included.
    assert item["budget"]["budget"] == 10000.
    with db.connect() as conn:
        conn.executemany("INSERT OR IGNORE INTO stock_names VALUES (?,?)", [(f"sh.{600010+i}", "关注测试") for i in range(21)])
    for i in range(20):
        desk.watch(f"sh.{600010+i}")
    with pytest.raises(ValueError, match="最多"):
        desk.watch("sh.600030")
    assert len(desk.watch("sh.600010")["watches"]) == 20


def test_http_contract_rejects_forgery_and_keeps_global_lock(isolated):
    desk, now, raw = isolated
    assert _call("POST", "/api/paper/board/watch", {"code": "sh.600001", "remove": "false"})[0] == 400
    assert _call("POST", "/api/paper/board/scan", {"quotes": raw})[0] == 400
    assert _call("POST", "/api/paper/board/request", {"code": "sh.600001", "mode": "first", "request_id": str(uuid.uuid4()), "filled_shares": 100})[0] == 400
    assert _call("POST", "/api/paper/board/watch", {"code": "sh.600001"})[0] == 200
    assert _call("POST", "/api/paper/board/scan", {})[0] == 200
    for mode in ([], {}, True, "invalid"):
        assert _call("POST", "/api/paper/board/request", {"code": "sh.600001", "mode": mode, "request_id": str(uuid.uuid4())})[0] == 400
    status, headers, body = _call("POST", "/api/paper/board/request", {"code": "sh.600001", "mode": "first", "request_id": str(uuid.uuid4())})
    assert status == 409 and headers[b"cache-control"] == b"no-store"
    assert json.loads(body)["request"]["status"] == "blocked"
    assert _call("POST", "/api/paper/board/scan", {}, headers=[("host", "localhost:8506"), ("origin", "https://evil.example")])[0] == 403
    assert _call("GET", "/api/paper/board/state")[0] == 200


def test_market_expires_at_oldest_quote_not_fetch_completion():
    now = datetime(2026, 12, 10, 10, tzinfo=sync._CHINA_TZ)
    old = board.observe(board.normalize_quote("sh.600001", quote("20261210095946"), now))
    old["previous_limit_up"] = None
    result = board.BoardDesk._temperature([old], 1, now)
    assert result["valid_until"] == "2026-12-10T10:00:01+08:00"
    old["quote_ts"] = "20261210095944"
    assert board.BoardDesk._temperature([old], 1, now)["fresh_count"] == 0


def test_stale_calendar_cannot_skip_an_unrecorded_session(isolated):
    desk, now, raw = isolated
    board._storage()
    old_now = datetime(2026, 12, 9, 15, tzinfo=sync._CHINA_TZ)
    old = board.normalize_quote("sh.600001", quote("20261209150000", price=10., high=10.,
                                                  amount=10000000., best_bid=9.99, best_ask=10.01), old_now)
    now[0] = datetime(2026, 12, 11, 10, tzinfo=sync._CHINA_TZ)
    new = board.normalize_quote("sh.600001", quote("20261211100000"), now[0])
    with db.connect() as conn:
        desk._store(old, conn, True)
        result = desk._store(new, conn, True)
    assert result["previous_limit_up"] is None


def test_budget_respects_total_fee_not_per_lot_fee(isolated):
    desk, now, raw = isolated
    q = board.normalize_quote("sh.600001", quote(), now[0])
    account = {"metrics": {"cash": 2207., "total_equity": 22070.}}
    assert board.budget_preview(q, account)["shares"] == 200
    account["metrics"]["cash"] = 2205.01
    assert board.budget_preview(q, account)["shares"] == 100


def test_snapshot_book_quantities_are_shares_and_missing_is_not_zero(monkeypatch):
    parts = [""] * 50
    for index, value in {1:"测试盘口", 3:"10.8", 4:"10", 5:"10", 6:"10000", 7:"5000", 8:"5000",
                         9:"10.79", 10:"123", 19:"10.81", 20:"456", 30:"20261210100000",
                         32:"8", 33:"11", 34:"10", 37:"1050", 38:"4", 47:"11", 48:"9"}.items():
        parts[index] = value
    class Response:
        text = 'v_sh600001="' + "~".join(parts) + '";'
        def raise_for_status(self): pass
    class Session:
        def get(self, *args, **kwargs): return Response()
    monkeypatch.setattr(sync, "_http_session", Session)
    parsed = sync._fetch_tencent_snapshots(["sh.600001"])["sh.600001"]
    assert parsed["volume"] == 1000000 and parsed["amount"] == 10500000
    assert parsed["best_bid_shares"] == 12300 and parsed["best_ask_shares"] == 45600
    Response.text = Response.text.replace("10.79~123", "~")
    parsed = sync._fetch_tencent_snapshots(["sh.600001"])["sh.600001"]
    assert parsed["best_bid"] is None and parsed["best_bid_shares"] is None
