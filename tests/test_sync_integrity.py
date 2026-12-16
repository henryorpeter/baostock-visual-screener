"""Regression checks for dated quotes and a single adjusted history basis."""
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import json
import shutil
import uuid

import pandas as pd
import pytest

import db
import sync


CODE = "sh.600001"


@pytest.fixture
def cache_db(monkeypatch):
    folder = Path(__file__).resolve().parents[1] / ".pytest_tmp" / uuid.uuid4().hex
    folder.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", folder / "sync.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: False)
    monkeypatch.setattr(sync, "_GAP_RETRY_AT", OrderedDict())
    try:
        yield
    finally:
        db._invalidate_status_cache()
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", Clock)


def bars(days, price):
    return pd.DataFrame({"date": pd.to_datetime(days), "code": CODE, "open": price,
        "high": price + .1, "low": price - .1, "close": price, "volume": 10000.,
        "amount": price * 10000., "turn": 1., "pctChg": 0., "isST": "0", "turn_source": "test"})


def _close_gap(cache_db, monkeypatch, *, prior=10., proof=None):
    first, last, end = "2026-01-05", "2026-12-10", "2026-12-11"
    inactive = "sh.600002"
    old = bars([first, "2026-06-01", last], prior)
    db._cache_write(pd.concat([old, old.assign(code=inactive)]))
    data = dict(code=CODE, day=end, quote_ts="20261211150010", source="腾讯行情", version="board-observer-v1",
                open_cents=1000, high_cents=1010, low_cents=990, close_cents=1000, prev_close_cents=1000,
                volume=10000, amount=100000., pct=0., received_at="2026-12-11T15:01:00+08:00")
    data.update(proof or {})
    with db.connect() as conn:
        conn.execute("CREATE TABLE board_latest (day TEXT,code TEXT,quote_ts TEXT,payload TEXT,PRIMARY KEY(day,code))")
        conn.execute("INSERT INTO board_latest VALUES(?,?,?,?)", (end, CODE, data["quote_ts"], json.dumps(data)))
        conn.executemany("INSERT INTO sync_meta VALUES(?,?,?)", [(code, first, end) for code in (CODE, inactive)])
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, last))
    def unexpected(*a, **k):
        pytest.fail("a stored close with a matching history does not need another market scan")
    for key in ("_probe_snapshot_date", "_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, unexpected)
    def no_quote(codes, **kw):
        if not proof:
            assert codes == [(inactive, "suspended")]
        return {}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", no_quote)
    return lambda: sync.update_cache([(CODE, "active"), (inactive, "suspended")], "2026-12-01", end, None)


def test_known_close_repairs_only_the_covered_gap_once(cache_db, clock, monkeypatch):
    update = _close_gap(cache_db, monkeypatch, prior=10.003)
    calls = []
    def history(code, start, end, **kw):
        calls.append((code, start, end))
        return bars(["2026-12-10", end], 10.).assign(turn=3.2)
    monkeypatch.setattr(sync, "_history_eastmoney", history)
    result = update()
    assert result["updated"] == result["backfill_updated"] == result["skipped"] == 1
    assert update()["skipped"] == 2
    assert len(calls) == 1 and calls[0][0] == CODE and "2026-12-01" <= calls[0][1] <= "2026-12-10"
    saved = db._cache_read(CODE, "2026-12-10", "2026-12-11")
    assert saved.turn.tolist() == [1., 3.2]
    assert saved.close.tolist() == [10.003, 10.]


@pytest.mark.parametrize("proof", [{"quote_ts": "20261211145959"}, {"code": "sh.600002"}, {"volume": 0},
                                   {"day": "2026-12-10"}, {"amount": 500.}, {"pct": -1.}, {"quote_ts": "20261211170000"}])
def test_unverified_board_does_not_reopen_covered_suspensions(cache_db, clock, monkeypatch, proof):
    update = _close_gap(cache_db, monkeypatch, proof=proof)
    assert update()["skipped"] == 2


def test_covered_gap_without_observer_rechecks_only_unverified_and_reuses_close(cache_db, clock, monkeypatch):
    active, suspended = "sz.301113", "sz.301611"
    first, last, end = "2026-12-01", "2026-12-10", "2026-12-11"
    codes = [(active, "雅艺科技"), (suspended, "珂玛科技")]
    old = bars([first, last], 13.21).assign(code=active, turn=1.52)
    db._cache_write(pd.concat([old, old.assign(code=suspended)]))
    with db.connect() as conn:
        conn.executemany("INSERT INTO sync_meta VALUES(?,?,?)", [(c, first, end) for c, _ in codes])
    snap = dict(code=active, date=end, quote_ts="20261211151445", status="", open=13.12, high=13.59, low=12.85,
                close=13.45, prev_close=13.21, pctChg=1.82, volume=1333400, amount=17720000., turn=1.86)
    requests = []
    def snapshots(requested, **kw):
        requests.append(requested)
        return {active: snap, suspended: dict(snap, code=suspended, status="S", volume=0., amount=0.)}
    def history(code, start, finish, **kw):
        assert (code, start, finish) == (active, last, end)
        bar = bars([end], 13.45).assign(code=active, open=13.12, high=13.59, low=12.85, volume=1333400,
                                      amount=None, turn=None, turn_source=None, pctChg=100 * (13.45 / 13.21 - 1))
        return pd.concat([old.iloc[[-1]], bar], ignore_index=True)
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, last))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", snapshots)
    monkeypatch.setattr(sync, "_history_eastmoney", history)
    result = sync.update_cache(codes, first, end, None)
    assert result["updated"] == result["skipped"] == 1 and result["failed"] == 0
    assert sync.update_cache(codes, first, end, None)["skipped"] == 2
    assert requests == [codes]
    stored = db._cache_read(active, last, end)
    assert stored.turn.tolist() == [1.52, 1.86] and stored.pctChg.tolist() == [0., 1.82]
    assert stored.amount.iloc[-1] == 17720000. and db._cache_read(suspended, end, end).empty


@pytest.mark.parametrize("bad", [{"code": "sh.600002"}, {"date": "2026-12-10"}, {"quote_ts": "20261211145959"},
                                 {"volume": 0.}, {"pctChg": .01}, {"status": "S"}, {"status": "D"}, {"amount": 200000.}])
def test_unverified_gap_probe_never_creates_bars_or_loops(cache_db, clock, monkeypatch, bad):
    _close_gap(cache_db, monkeypatch)
    end, last = "2026-12-11", "2026-12-10"
    with db.connect() as conn:
        conn.execute("DROP TABLE board_latest")
    mono = [100.]
    monkeypatch.setattr(sync, "time", SimpleNamespace(monotonic=lambda: mono[0]))
    valid = dict(bars([end], 10.).iloc[0], date=end, name="test", prev_close=10., quote_ts="20261211150000")
    count = []
    def snapshots(requested, **kw):
        count.append(requested)
        return {CODE: dict(valid, **bad) if len(count) == 1 else valid}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", snapshots)
    def update(start=last):
        return sync.update_cache([(CODE, "active")], start, end, None)
    for start in (last, "2025-12-01"):
        result = update(start)
        assert result["skipped"] == 1 and result["failed"] == result["updated"] == 0
        assert "已是最新" not in result["source"]
    assert len(count) == 1 and db._cache_read(CODE, end, end).empty
    mono[0] += 301
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **kw: bars([last, end], 10.))
    assert update()["updated"] == 1 and len(count) == 2


def test_new_local_evidence_bypasses_quote_cooldown(cache_db, clock, monkeypatch):
    update = _close_gap(cache_db, monkeypatch)
    with db.connect() as conn:
        old = conn.execute("SELECT * FROM board_latest").fetchone()
        conn.execute("DELETE FROM board_latest")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {})
    assert update()["skipped"] == 2
    with db.connect() as conn:
        conn.execute("INSERT INTO board_latest VALUES(?,?,?,?)", old)
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **kw: bars(["2026-12-10", "2026-12-11"], 10.))
    assert update()["updated"] == 1


def test_no_limit_ipo_is_not_delisted_and_must_match_quote(cache_db, clock, monkeypatch):
    code = "sz.301661"
    last, end = "2026-12-10", "2026-12-11"
    db.cache_universe_save(pd.DataFrame([{"code": code, "code_name": "C猎奇智能"}]))
    snap = dict(code=code, date=end, quote_ts="20261211151445", status="", is_delisted=True, limit_up=0., limit_down=0.,
                open=438.24, high=468., low=433.50, close=460.88, prev_close=468.61, volume=3846500, amount=1723590000.,
                turn=42.08, pctChg=-1.65)
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, last))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {code: snap})
    frame = pd.concat([bars([last], 468.61), bars([end], 460.88).assign(open=438.24, high=468., low=433.5,
        amount=1723592654.94, volume=3846546, turn=42.08, pctChg=100 * (460.88 / 468.61 - 1))]).assign(code=code)
    for key in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, lambda *a, **kw: frame.assign(volume=10000))
    assert sync.update_cache([(code, "C猎奇智能")], last, end, None)["failed"] == 1
    with db.connect() as conn:
        assert conn.execute("SELECT code FROM stock_names").fetchone() == (code,)
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **kw: frame)
    assert sync.update_cache([(code, "C猎奇智能")], last, end, None)["updated"] == 1
    saved = db._cache_read(code, end, end).iloc[0]
    assert (saved.pctChg, saved.amount, saved.volume) == (-1.65, 1723592654.94, 3846546)


def test_known_close_retries_stale_history_and_replaces_adjusted_range_together(cache_db, clock, monkeypatch):
    update = _close_gap(cache_db, monkeypatch, prior=20.)
    first, last = "2026-01-05", "2026-12-10"
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: bars([first, last], 10.))
    def history(code, start, end, **kw):
        return bars(([first, "2026-06-01"] if start == first else []) + [last, end], 10.)
    monkeypatch.setattr(sync, "_history_http", history)
    result = update()
    assert result["ex_div"] == result["updated"] == 1
    assert db._cache_read(CODE, first, "2026-12-11").close.tolist() == [10.] * 4


@pytest.mark.parametrize("failure", ["missing_end", "missing_middle", "old_basis", "wrong_stock", "wrong_close", "wrong_volume",
                                     "wrong_amount", "wrong_pct"])
def test_known_close_never_replaces_a_partial_history(cache_db, clock, monkeypatch, failure):
    update = _close_gap(cache_db, monkeypatch, prior=20.)
    first, last = "2026-01-05", "2026-12-10"
    def invalid(code, start, end, **kw):
        f = bars([first, "2026-06-01", last, end], 10.)
        if failure == "missing_end": f = f.iloc[:-1]
        if failure == "missing_middle": f = f.drop(1)
        if failure == "old_basis": f.loc[2, "close"] = 10.1
        if failure == "wrong_stock": f["code"] = "sh.600002"
        if failure == "wrong_close": f.loc[3, "close"] = 10.1
        if failure == "wrong_volume": f.loc[3, "volume"] = 1000000
        if failure == "wrong_amount": f.loc[3, "amount"] = 1000000
        if failure == "wrong_pct": f.loc[3, "pctChg"] = 10.
        return f[f.date >= pd.Timestamp(start)]
    for key in ("_history_eastmoney", "_history_http", "_history_sina", "_history"):
        monkeypatch.setattr(sync, key, invalid)
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: True)
    monkeypatch.setattr(sync, "_query", lambda callback: callback())
    result = update()
    assert result["failed"] == 1 and result["updated"] == 0
    assert db._cache_read(CODE, first, "2026-12-11").close.tolist() == [20.] * 3


@pytest.mark.parametrize("prior", [20., 10.01])
def test_new_ex_div_cannot_advance_metadata_without_the_verified_close(cache_db, clock, monkeypatch, prior):
    first, last, end = "2026-01-05", "2026-12-10", "2026-12-11"
    db._cache_write(bars([first, last], prior))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, last))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: end)
    snap = dict(bars([end], 10.).iloc[0], date=end, name="test", prev_close=10., quote_ts="20261211150000")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    for key in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, lambda *a, **k: bars([first, last], 10.))
    result = sync.update_cache([(CODE, "test")], "2026-12-01", end, None)
    assert result["failed"] == result["ex_div"] == 1 and result["updated"] == 0
    assert db._cache_read(CODE, first, end).close.tolist() == [prior, prior]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sync_meta").fetchone()[0] == 0


@pytest.mark.parametrize("prev,quoted,close,pct", [(7.041, 7.04, 7.04, 0.), (5.607, 5.61, 5.67, 1.07)])
def test_verified_quote_return_keeps_adjusted_prices(cache_db, clock, monkeypatch, prev, quoted, close, pct):
    end, last = "2026-12-11", "2026-12-10"
    proof = dict(prev_close_cents=round(quoted * 100), open_cents=round(close * 100), high_cents=round(close * 100) + 10,
                 low_cents=round(close * 100) - 10, close_cents=round(close * 100), amount=close * 10000, pct=pct,
                 limit_up_cents=round(quoted * 110), limit_down_cents=round(quoted * 90))
    update = _close_gap(cache_db, monkeypatch, prior=prev, proof=proof)
    with db.connect() as conn:
        snap = sync._board_close_proofs(conn, end, [CODE])[CODE]
        assert (snap["limit_up"], snap["limit_down"]) == (proof["limit_up_cents"] / 100, proof["limit_down_cents"] / 100)
    frame = pd.concat([bars([last], prev), bars([end], close).assign(pctChg=(close / prev - 1) * 100)])
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: frame)
    assert update()["updated"] == 1
    saved = db._cache_read(CODE, last, end)
    assert saved.close.tolist() == [prev, close] and saved.pctChg.tolist() == [0., pct]
    assert frame.pctChg.iloc[-1] != pct


@pytest.mark.parametrize("source", ["snapshot", "board", "unverified"])
def test_initial_sync_cannot_claim_missing_last_day(cache_db, clock, monkeypatch, source):
    first, last, end = "2026-12-01", "2026-12-10", "2026-12-11"
    _close_gap(cache_db, monkeypatch)
    with db.connect() as conn:
        conn.execute("DELETE FROM daily")
        conn.execute("DELETE FROM sync_meta")
        if source != "board":
            conn.execute("DELETE FROM board_latest")
    snap = dict(bars([end], 10.).iloc[0], date=end, name="test", prev_close=10., quote_ts="20261211150000")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap} if source == "snapshot" else {})
    for key in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, lambda *a, **k: bars([first, last], 10.))
    def sync_one():
        return sync.update_cache([(CODE, "test")], first, end, None)
    assert sync_one()["failed"] == 1
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM sync_meta").fetchone()
        assert not conn.execute("SELECT 1 FROM daily").fetchone()
    if source != "unverified":
        monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: bars([first, last, end], 11.))
        assert sync_one()["failed"] == 1
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: bars([first, last, end], 10.))
    assert sync_one()["updated"] == 1


@pytest.mark.parametrize("extend", ["forward", "backward"])
def test_same_basis_fills_gaps_preserving_verified_dates(cache_db, monkeypatch, extend):
    first, via, gap, last, end = "2026-12-01", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-11"
    existing = [first, via, last] if extend == "forward" else [via, last, end]
    db._cache_write(bars(existing, 10.003).assign(turn=2.5, amount=100032., pctChg=.12))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, "2026-12-10"))
    def history(code, start, end, **kw):
        return bars([day for day in [first, via, gap, last, end] if day >= start], 10.)
    monkeypatch.setattr(sync, "_history_eastmoney", history)
    assert sync.update_cache([(CODE, "test")], first, end, None)["updated"] == 1
    rows = db._cache_read(CODE, first, end).set_index("date")
    assert len(rows) == 5 and rows.at[pd.Timestamp(gap), "turn"] == 1.
    for date in existing:
        row = rows.loc[pd.Timestamp(date)]
        assert (row.close, row.amount, row.turn, row.pctChg) == (10.003, 100032., 2.5, .12)


def test_adjustment_without_proof_must_preserve_middle_day(cache_db, monkeypatch):
    first, middle, last, end = "2026-01-05", "2026-06-01", "2026-12-09", "2026-12-11"
    db._cache_write(bars([first, middle, last], 10.01))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, "2026-12-10"))
    def history(code, start, end, **kw):
        return bars([day for day in [first, last, end] if day >= start], 10.)
    for key in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, history)
    result = sync.update_cache([(CODE, "test")], "2026-12-01", end, None)
    assert result["failed"] == 1 and not result["updated"]
    assert db._cache_read(CODE, first, end).close.tolist() == [10.01] * 3


@pytest.mark.parametrize("patch,expected", [({}, True), ({"code": "sh.600002"}, False), ({"close": 10.01}, False),
                                           ({"close": None}, False), ({"volume": 9000}, False),
                                           ({"volume": 10050}, True), ({"volume": 10051}, False)])
def test_turnover_needs_matching_price_and_keeps_amount(cache_db, clock, monkeypatch, patch, expected):
    end = "2026-12-11"
    db._cache_write(bars([end], 10.).assign(turn=None, turn_source=None, amount=100032.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, "2026-12-10"))
    snap = dict(code=CODE, date=end, quote_ts="20261211150000", close=10., volume=10000, amount=100000., turn=.32)
    snap.update(patch)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    assert sync.update_cache([(CODE, "test")], end, end, None)["updated"] == int(expected)
    row = db._cache_read(CODE, end, end).iloc[0]
    assert row.amount == 100032. and (row.turn == .32 if expected else pd.isna(row.turn))


def test_previous_session_backfill_checks_known_close_before_marking_complete(cache_db, clock, monkeypatch):
    update = _close_gap(cache_db, monkeypatch)
    with db.connect() as conn:
        conn.execute("DELETE FROM sync_meta WHERE code=?", (CODE,))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-12-14")
    for key in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, lambda *a, **k: bars(["2026-12-10"], 10.))
    result = update()
    assert result["failed"] == 1 and result["skipped"] == 1
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sync_meta WHERE code=?", (CODE,)).fetchone()[0] == 0


def test_incremental_backfill_refreshes_existing_adjusted_history(cache_db, monkeypatch):
    first, last, end = "2026-01-05", "2026-12-09", "2026-12-11"
    db._cache_write(bars([first, last], 20.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, "2026-12-10"))
    starts = []
    def history(code, start, end, **kwargs):
        starts.append(start)
        return bars([first, last, end] if start == first else [last, end], 10.)
    monkeypatch.setattr(sync, "_history_eastmoney", history)
    result = sync.update_cache([(CODE, "test")], "2026-12-01", end, None)
    assert starts == ["2026-12-02", first] and result["ex_div"] == 1
    assert db._cache_read(CODE, first, end).close.tolist() == [10., 10., 10.]


def test_incomplete_adjustment_refresh_preserves_the_entire_original_cache(cache_db, monkeypatch):
    db._cache_write(bars(["2026-01-05", "2026-12-09"], 20.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: ("2026-12-11", "2026-12-10"))
    for key in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, lambda *a, **k: bars(["2026-12-09", "2026-12-11"], 10.))
    result = sync.update_cache([(CODE, "test")], "2026-12-01", "2026-12-11", None)
    assert result["failed"] == 1 and result["updated"] == 0
    assert db._cache_read(CODE, "2026-01-01", "2026-12-11").close.tolist() == [20., 20.]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sync_meta").fetchone()[0] == 0


def test_empty_history_cannot_mark_a_stock_range_complete(cache_db, monkeypatch):
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: ("2026-12-11", "2026-12-10"))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {})
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **kw: bars([], 10.))

    def offline(*a, **kw):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(sync, "_history_http", offline)
    monkeypatch.setattr(sync, "_history_sina", offline)
    result = sync.update_cache([(CODE, "测试股")], "2026-12-01", "2026-12-11", None)
    assert result["failed"] == 1 and result["updated"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sync_meta").fetchone()[0] == 0


@pytest.mark.parametrize("stamp", ["20261211145959", "", "20261211259999"])
def test_unclosed_stock_snapshot_cannot_be_persisted_as_final(cache_db, clock, monkeypatch, stamp):
    first, last, end = "2026-12-01", "2026-12-10", "2026-12-11"
    db._cache_write(bars([first, last], 10.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, last))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: end)
    snap = dict(bars([end], 10.).iloc[0], date=end, name="test", prev_close=10., quote_ts=stamp)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: pd.concat([bars([last], 10.), bars([end], 10.01)]))
    result = sync.update_cache([(CODE, "test")], first, end, None)
    assert result["snapshot_updated"] == 0 and result["backfill_updated"] == 1
    assert db._cache_read(CODE, end, end).close.iloc[0] == 10.01


def quote(stamp="20261211150000"):
    qt = [""] * 50
    for index, value in {1: "test", 2: "600001", 3: "10.5", 4: "10", 5: "10",
            30: stamp, 32: "5", 33: "10.6", 34: "9.9", 37: "10.5", 38: "1"}.items():
        qt[index] = value
    return qt


def test_orderbook_carries_verified_date_and_rejects_future_time(clock, monkeypatch):
    monkeypatch.setattr(sync, "_OB_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "fetch_intraday_ticks", lambda *a: [])
    qt = quote()
    class Response:
        content = b""
        def raise_for_status(self):
            pass
    class Session:
        def get(self, *a, **k):
            response = Response()
            response.content = ('v_sh600001="' + "~".join(qt) + '";').encode("gbk")
            return response
    monkeypatch.setattr(sync, "_http_session", Session)
    result = sync.fetch_live_orderbook(CODE)
    assert result["date"] == "2026-12-11" and result["quote_ts"] == "20261211150000"
    sync._OB_CACHE.clear()
    qt[2] = "600002"
    assert sync.fetch_live_orderbook(CODE) is None
    qt[2] = "600001"
    qt[30] = "20261211160001"
    assert sync.fetch_live_orderbook(CODE) is None


@pytest.mark.parametrize("case", ["valid", "missing_date", "wrong_date", "no_previous_close",
    "future_quote", "repeated_minute", "reversed_minute", "decreasing_volume", "decreasing_amount", "wrong_stock", "missing_amount"])
def test_minute_data_rejects_missing_dates_and_inconsistent_sequences(clock, monkeypatch, case):
    monkeypatch.setattr(sync, "_INTRADAY_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_INTRADAY_OFFLINE_UNTIL", 0.)
    qt = quote()
    minute = {"date": "20261211", "data": ["0930 10 100 100000", "0931 10.5 200 205000"]}
    if case == "missing_date":
        minute.pop("date")
    elif case == "wrong_date":
        minute["date"] = "20261210"
    elif case == "no_previous_close":
        qt[4] = ""
    elif case == "future_quote":
        qt[30] = "20261211160001"
    elif case == "repeated_minute":
        minute["data"].append(minute["data"][-1])
    elif case == "reversed_minute":
        minute["data"].reverse()
    elif case == "decreasing_volume":
        minute["data"][1] = "0931 10.5 50 50000"
    elif case == "decreasing_amount":
        minute["data"][1] = "0931 10.5 150 99000"
    elif case == "wrong_stock":
        qt[2] = "600002"
    elif case == "missing_amount":
        minute["data"] = ["0930 10 100", "0931 10.5 200"]
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {"sh600001": {"data": minute, "qt": {"sh600001": qt}}}})
    result = sync.fetch_intraday_minute(CODE, include_auction=False)
    if case in ("valid", "missing_amount"):
        assert result["date"] == "2026-12-11" and result["quote_ts"] == qt[30]
        assert result["points"][1]["vol"] == 10000.
        if case == "missing_amount":
            assert all(point["avg"] is None for point in result["points"])
    else:
        assert result is None


@pytest.mark.parametrize("code,multiplier", [(CODE, 100), ("sh.688433", 1)])
@pytest.mark.parametrize("quote_hm,minute_hm", [("1020", "1021"), ("1059", "1100"), ("1300", "1301")])
def test_live_minute_endpoint_omits_only_the_unfinished_end_label(clock, monkeypatch, code, multiplier, quote_hm, minute_hm):
    monkeypatch.setattr(sync, "_INTRADAY_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_INTRADAY_OFFLINE_UNTIL", 0.)
    qt = quote("20261211" + quote_hm + "52")
    qt[2], qt[6] = code.split(".")[1], "300"
    sym = code.replace(".", "")
    minute = {"date": "20261211", "data": ["0930 10 100 100000", "0931 10.5 200 205000",
                                                   minute_hm + " 10.5 300 310000"]}
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {sym: {"data": minute, "qt": {sym: qt}}}})
    result = sync.fetch_intraday_minute(code, include_auction=False)
    assert result is not None, "the provider's unfinished end-labelled bucket must not discard valid minutes"
    assert [pt["hhmm"] for pt in result["points"]] == ["09:30", "09:31"]
    assert [pt["vol"] for pt in result["points"]] == [100 * multiplier, 100 * multiplier]
    assert result["quote_ts"] == qt[30] and result["quote"]["close"] == 10.5
    assert result["quote"]["volume"] == 300 * multiplier, "ticker volume comes from the timestamped quote"
    # A later refresh completes this bucket; retain it once its label is no longer ahead.
    qt[30] = "20261211" + minute_hm + "01"
    sync._INTRADAY_CACHE.clear()
    result = sync.fetch_intraday_minute(code, include_auction=False)
    assert result["points"][-1]["hhmm"] == minute_hm[:2] + ":" + minute_hm[2:]
    assert result["points"][-1]["vol"] == 100 * multiplier


@pytest.mark.parametrize("labels", [["1022"], ["1021", "1022"], ["1021", "1020"]])
def test_minute_endpoint_still_rejects_unexplained_future_sequences(clock, monkeypatch, labels):
    monkeypatch.setattr(sync, "_INTRADAY_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_INTRADAY_OFFLINE_UNTIL", 0.)
    qt = quote("20261211102052")
    minute = {"date": "20261211", "data": ["0930 10 100 100000"] + [
        f"{label} 10.5 {200 + i * 100} {205000 + i * 105000}" for i, label in enumerate(labels)]}
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {"sh600001": {"data": minute, "qt": {"sh600001": qt}}}})
    assert sync.fetch_intraday_minute(CODE, include_auction=False) is None


def test_latest_tick_endpoint_is_never_relabelled_as_historical_auction(clock, monkeypatch):
    monkeypatch.setattr(sync, "_CCA_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_CCA_OFFLINE_UNTIL", 0.)
    monkeypatch.setattr(sync, "_urllib_json", lambda *a, **k: pytest.fail("latest-only endpoint cannot fetch history"))
    assert sync.fetch_intraday_auction_curve(CODE, "2026-12-10") == []


def test_snapshot_detected_split_requires_complete_existing_range(cache_db, clock, monkeypatch):
    first, last, end = "2026-01-05", "2026-12-10", "2026-12-11"
    db._cache_write(bars([first, last], 20.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, last))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: end)
    snap = dict(bars([end], 10.).iloc[0], date=end, name="test", prev_close=10., quote_ts="20261211150000")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    for key in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, lambda *a, **k: bars([last, end], 10.))
    result = sync.update_cache([(CODE, "test")], "2026-12-01", end, None)
    assert result["failed"] == 1 and result["updated"] == 0
    assert db._cache_read(CODE, first, end).close.tolist() == [20., 20.]


@pytest.mark.parametrize("stamp", ["20261211092600", "20261211150000"])
def test_after_open_auction_never_reconstructs_amount_from_minute_or_old_quote(cache_db, clock, monkeypatch, stamp):
    monkeypatch.setattr(sync, "_live_history_day", lambda *a: "2026-12-10")
    db._cache_write(bars(["2026-12-10"], 10.).assign(volume=1e7, amount=1e8))
    db.cache_universe_save(pd.DataFrame([{"code": CODE, "code_name": "测试股"}]))
    snap = {"date": "2026-12-11", "name": "测试股", "open": 10.5, "close": 10.5,
        "prev_close": 10., "pctChg": 5., "amount": 20e6, "limit_up": 11., "quote_ts": stamp}
    monkeypatch.setattr(sync, "_AUCTION_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda *a, **k: {})
    monkeypatch.setattr(sync, "fetch_auction_amount", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_tencent_auction_amount", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: pytest.fail("minute prices cannot prove auction amount"))
    result = sync.scan_call_auction(force=True)
    assert result["items"] == [] and result["source_missing"] and result["auction_source"] == "unavailable"
    assert not db.auction_log_day_codes("2026-12-11")


@pytest.mark.parametrize("expected_prev", ["2026-12-10", ""])
def test_auction_rejects_missing_or_unverified_previous_session(cache_db, clock, monkeypatch, expected_prev):
    db._cache_write(bars(["2026-12-09"], 10.).assign(volume=1e7, amount=1e8))
    db.cache_universe_save(pd.DataFrame([{"code": CODE, "code_name": "test"}]))
    snap = {"date": "2026-12-11", "name": "test", "open": 10.5, "close": 10.5,
        "prev_close": 10., "pctChg": 5., "amount": 20e6, "limit_up": 11., "quote_ts": "20261211150000"}
    monkeypatch.setattr(sync, "_AUCTION_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    monkeypatch.setattr(sync, "_live_history_day", lambda *a: expected_prev)
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda *a, **k: pytest.fail("no candidate calculations before session alignment"))
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: pytest.fail("minute prices cannot prove auction amount"))
    result = sync.scan_call_auction(force=True)
    assert result["mode"] == "no_history" and result["items"] == []
    assert result["prev_date"] == "2026-12-09" and result["expected_prev_date"] == expected_prev
    assert not db.auction_log_day_codes("2026-12-11")


@pytest.mark.parametrize("stamp", ["", "20260230150000", "20261211160001", "20261211150000"])
def test_index_date_must_come_from_valid_quote(clock, monkeypatch, stamp):
    monkeypatch.setattr(sync, "_INDEX_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_INDEX_OFFLINE_UNTIL", 0.)
    qt = quote(stamp)
    qt[2], qt[31] = "000001", "0.5"
    response = SimpleNamespace(text='v_sh000001="' + '~'.join(qt) + '";', raise_for_status=lambda: None)
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=lambda *a, **k: response))
    result = sync.fetch_index_quote()
    if stamp == "20261211150000":
        assert result["date"] == "2026-12-11" and result["quote_time"] == "15:00:00" and not result["is_live"]
    else:
        assert result is None


def test_batch_does_not_relabel_unrequested_or_mismatched_stock(clock, monkeypatch):
    qt = quote()
    qt[6] = "100"
    raw = "~".join(qt)
    response = SimpleNamespace(text=f'v_sh600002="{raw}";v_sh600001="{raw.replace("600001", "600002")}";',
                               raise_for_status=lambda: None)
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=lambda *a, **k: response))
    assert sync._fetch_tencent_snapshots([CODE]) == {}


@pytest.mark.parametrize("op", [10.15, 10.65, 10.5])
def test_auction_filter_exact_thresholds_and_missing_yesterday(cache_db, clock, monkeypatch, op):
    db._cache_write(bars(["2026-12-10"], 10.).assign(volume=1e7, amount=1e8, pctChg=None))
    db.cache_universe_save(pd.DataFrame([{"code": CODE, "code_name": "test"}]))
    snap = dict(date="2026-12-11", quote_ts="20261211150000", name="sample", open=op, prev_close=10.,
                close=10.5, pctChg=5., limit_up=11.)
    monkeypatch.setattr(sync, "_AUCTION_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_live_history_day", lambda *a: "2026-12-10")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    ranks = {"dual": [{"code": CODE}]}
    if op == 10.15:
        ranks["available"] = False
    if op == 10.65:
        ranks.update(available=True, stale=False, trade_date="2026-12-11")
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda **k: ranks)
    monkeypatch.setattr(sync, "fetch_stock_profile", lambda *a, **k: {})
    monkeypatch.setattr(sync, "fetch_auction_amount", lambda *a: 15020000.)
    item, = sync.scan_call_auction(min_ratio_pct=15.01)["items"]
    assert not sync.scan_call_auction(min_ratio_pct=15.04)["items"], "nearby thresholds must not share cached rows"
    assert item["prev_pct"] is None and item["pattern"] != "弱转强"
    assert not item["hot_dual"], "unverified ranks cannot add resonance points"


def test_auction_auto_thresholds_and_manual_cache_stay_separate(cache_db, clock, monkeypatch):
    assert sync._auto_auction_thresholds([]) == (1000, 5.)
    assert sync._auto_auction_thresholds([(50e6, 1e8)] * 4) == (1000, 5.)
    assert sync._auto_auction_thresholds([(1e6, 1e8)] * 5) == (1000, 5.)
    assert sync._auto_auction_thresholds([(50e6, 1e8)] * 5) == (3000, 10.)
    assert sync._auto_auction_thresholds([(None, 1e8), (float("nan"), 1e8),
        (float("inf"), 1e8), (0, 1e8), (1e6, 0), (1e6, float("inf"))]) == (1000, 5.)
    codes = [f"sh.{600001 + i}" for i in range(7)]
    db._cache_write(pd.concat([bars(["2026-12-10"], 10.).assign(code=code, amount=2e8) for code in codes]))
    db.cache_universe_save(pd.DataFrame([{"code": code, "code_name": "test"} for code in codes]))
    snaps = {code: dict(code=code, date="2026-12-11", quote_ts="20261211150000", name="sample",
        open=10.5, high=10.5, low=10.5, close=10.5, prev_close=10., pctChg=5., limit_up=11.) for code in codes}
    snaps[codes[-1]]["open"] = 10.  # No high opening: its extreme amount cannot bias the sample.
    amounts = dict(zip(codes, [5e6, 17e6, 20e6, 30e6, 40e6, None, 1e12]))
    monkeypatch.setattr(sync, "_AUCTION_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_live_history_day", lambda *a: "2026-12-10")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: snaps)
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda *a, **k: {})
    monkeypatch.setattr(sync, "fetch_stock_profile", lambda *a, **k: {})
    monkeypatch.setattr(sync, "fetch_auction_amount", lambda code, *a: amounts[code])
    monkeypatch.setattr(sync, "fetch_tencent_auction_amount", lambda *a: None)
    automatic = sync.scan_call_auction(auto_filter=True)
    assert automatic["filters"] == dict(automatic=True, min_amt_wan=2000, min_ratio_pct=10.)
    assert {item["code"] for item in automatic["items"]} == set(codes[2:5])
    assert automatic["auction_verified"] == 5 and automatic["auction_missing"] == 1
    assert "已自动筛选" in automatic["notice"] and automatic["source_missing"]
    manual = sync.scan_call_auction()
    assert manual["filters"]["automatic"] is False
    assert {item["code"] for item in manual["items"]} == set(codes[1:5])
    assert sync.scan_call_auction(auto_filter=True) is automatic


@pytest.mark.parametrize("bad", [
    {"date": None}, {"date": "2026-02-30"}, {"date": "2026-12-12"}, {"code": "sh.600003"},
    {"prev_close": None}, {"prev_close": 0}, {"prev_close": float("nan")},
    {"points": [{"price": 12.0}, {"price": float("inf")}]}, {"points": [{}]},
])
def test_mini_quotes_need_dated_real_previous_close_per_symbol(clock, monkeypatch, bad):
    monkeypatch.setattr(sync, "_MINI_INTRA_CACHE", OrderedDict())
    other = "sh.600002"
    def minute(code, include_auction):
        data = {"code": code, "date": "2026-12-10", "prev_close": 10.5,
                "points": [{"price": 10.7, "hhmm": "09:30"}, {"price": 10.6, "hhmm": "09:31"}]}
        if code == other:
            data.update(bad)
        return data
    monkeypatch.setattr(sync, "fetch_intraday_minute", minute)
    result = sync.fetch_intraday_mini_batch([CODE, other])
    assert set(result) == {CODE}
    assert result[CODE]["trade_date"] == "2026-12-10"
    assert result[CODE]["prev_close"] == 10.5 and result[CODE]["prices"] == [10.7, 10.6]
    assert all(key[0] != other for key in sync._MINI_INTRA_CACHE)


def test_incomplete_mini_chart_is_retried_after_close(clock, monkeypatch):
    monkeypatch.setattr(sync, "_MINI_INTRA_CACHE", OrderedDict())
    mono = [100.0]
    monkeypatch.setattr(sync, "time", SimpleNamespace(monotonic=lambda: mono[0]))
    quote = {"code": CODE, "date": "2026-12-11", "prev_close": 10.5,
             "points": [{"price": 10.7, "hhmm": "09:30"}, {"price": 10.6, "hhmm": "14:59"}]}
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: quote)
    assert sync.fetch_intraday_mini_batch([CODE])[CODE]["prices"][-1] == 10.6
    quote["points"].append({"price": 10.8, "hhmm": "15:00"})
    mono[0] += 46
    assert sync.fetch_intraday_mini_batch([CODE])[CODE]["prices"][-1] == 10.8


def test_direct_http_session_and_urllib_bypass_dead_vpn_proxy(monkeypatch):
    # Reset thread-local session so a fresh one is constructed under polluted proxy env.
    if hasattr(sync._THREAD_LOCAL, "http_session"):
        delattr(sync._THREAD_LOCAL, "http_session")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:1")
    sess = sync._http_session()
    assert sess.trust_env is False
    # Verify _urllib_json uses _DIRECT_URL_OPENER first without invoking default proxy opener.
    called = []
    class _FakeResp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"ok": true}'
    monkeypatch.setattr(sync._DIRECT_URL_OPENER, "open", lambda req, timeout=4.5: (called.append("direct"), _FakeResp())[1])
    monkeypatch.setattr(sync.urllib.request, "urlopen", lambda *a, **k: pytest.fail("must not hit proxy urlopen when direct succeeds"))
    assert sync._urllib_json("https://push2ex.eastmoney.com/test", {"a": "1,2"}, "https://quote.eastmoney.com/") == {"ok": True}
    assert called == ["direct"]


@pytest.mark.parametrize("scenario", ["success", "failure", "cooldown", "no_proxy"])
def test_urllib_proxy_fallback_and_cooldown(monkeypatch, scenario):
    direct_error, proxy_error = OSError("direct offline"), OSError("proxy offline")
    calls = []
    def direct(*args, **kwargs):
        raise direct_error
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return b'{"ok": true}'
    def proxy(*args, **kwargs):
        calls.append(1)
        if scenario == "failure":
            raise proxy_error
        return Response()
    monkeypatch.setattr(sync._DIRECT_URL_OPENER, "open", direct)
    monkeypatch.setattr(sync.urllib.request, "urlopen", proxy)
    monkeypatch.setattr(sync.urllib.request, "getproxies", lambda: {} if scenario == "no_proxy" else {"https": "http://proxy"})
    monkeypatch.setattr(sync.time, "monotonic", lambda: 100.)
    monkeypatch.setattr(sync, "_PROXY_DEAD_UNTIL", 110. if scenario == "cooldown" else 0.)
    args = ("https://example.test/data", {}, "https://example.test/")
    if scenario == "success":
        assert sync._urllib_json(*args) == {"ok": True}
    else:
        with pytest.raises(OSError) as error:
            sync._urllib_json(*args)
        assert error.value is (proxy_error if scenario == "failure" else direct_error)
    assert len(calls) == int(scenario in {"success", "failure"})
    if scenario == "failure":
        assert sync._PROXY_DEAD_UNTIL == 115.
        with pytest.raises(OSError) as error:
            sync._urllib_json(*args)
        assert error.value is direct_error and len(calls) == 1


def test_radar_never_scores_expired_intraday_rank_cache(clock, monkeypatch):
    row = {"code": CODE, "quote_date": "2026-12-11", "quote_status": "live"}
    ranks = {"available": True, "stale": False, "trade_date": "2026-12-11", "dual": [row]}
    cache = {"ts": sync.time.monotonic(), "day": "2026-12-11", "data": ranks}
    monkeypatch.setattr(sync, "_HOT_CACHE", cache)
    assert sync._cached_hot_code_sets() == ({CODE}, set())
    cache["ts"] -= sync._HOT_TTL + 1
    assert sync._cached_hot_code_sets() == (set(), set())


@pytest.mark.parametrize("conflict", [None, "volume", "basis"])
def test_resumption_rechecks_full_adjustment_without_requiring_halt_placeholders(cache_db, monkeypatch, conflict):
    first, last, halt, end = "2026-12-01", "2026-12-09", "2026-12-10", "2026-12-11"
    db._cache_write(pd.concat([bars([first, last], 3.58), bars([end], 3.53).assign(pctChg=3.52, isST="1")]))
    with db.connect() as conn:
        conn.execute("INSERT INTO daily(code,date,open,high,low,close) VALUES(?,?,3.58,3.58,3.58,3.58)", (CODE, halt))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, halt))
    def history(code, start, through, **kwargs):
        assert start == first
        before = bars([first, last], 3.58 if conflict == "basis" else 3.41)
        if conflict == "volume":
            before.loc[0, "volume"] = 20000
        return pd.concat([before, bars([end], 3.53).assign(pctChg=3.52)]).assign(isST="1")
    for key in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, key, history)
    result = sync.update_cache([(CODE, "ST测试")], last, end, None)
    assert result["updated"] == int(not conflict) and result["failed"] == int(bool(conflict))
    data = db._cache_read(CODE, first, end)
    assert data.close.tolist() == [3.58 if conflict else 3.41] * 2 + [3.53]
    assert data.isST.tolist() == ["0", "0", "1"]
