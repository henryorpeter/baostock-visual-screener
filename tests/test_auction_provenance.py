"""Auction evidence migration checks against disposable databases only."""
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import shutil
import sqlite3
import uuid

import pytest

import db


@pytest.fixture
def auction_db(monkeypatch):
    folder = Path(__file__).resolve().parents[1] / ".pytest_tmp" / uuid.uuid4().hex
    folder.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", folder / "auction.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    try:
        yield db.CACHE_DB
    finally:
        db._invalidate_status_cache()
        shutil.rmtree(folder, ignore_errors=True)


def test_legacy_auction_schema_migrates_without_promoting_unknown_amounts(auction_db):
    day = datetime.now(db._CHINA_TZ).date().isoformat()
    with sqlite3.connect(auction_db) as conn:
        conn.execute("CREATE TABLE auction_log (day TEXT NOT NULL,code TEXT NOT NULL,name TEXT,"
                     "open_px REAL,prev_close REAL,open_pct REAL,auc_amt_wan REAL,prev_amt_yi REAL,auc_ratio REAL,"
                     "pattern TEXT,sector TEXT,auc_score REAL,close_px REAL,day_pct REAL,hit_limit INTEGER DEFAULT 0,"
                     "PRIMARY KEY(day,code))")
        conn.execute("INSERT INTO auction_log(day,code,open_px,close_px,auc_amt_wan,pattern) VALUES (?,'sh.600001',10,11,100,'弱转强')", (day,))
    db._init_cache()
    assert db.auction_log_verified_amounts(day) == {} and db.auction_log_stats() == []
    assert db.auction_log_unverified_count() == 1
    with db.connect() as conn:
        assert conn.execute("SELECT code,source FROM auction_log").fetchall() == [("sh.600001", "")]


@pytest.mark.parametrize("source", ["snapshot_0925", "trends_0925", "trades_0925"])
def test_frozen_auction_evidence_replaces_legacy_and_remains_immutable(auction_db, source):
    day = (datetime.now(db._CHINA_TZ).date() - timedelta(days=1)).isoformat()
    row = dict(code="sh.600001", name="fixture", open=10., close=11., prev_close=10.,
               auc_amt_wan=1.234567, pattern="弱转强", pctChg=10., is_limit_up=True)
    db.auction_log_save(day, [dict(row, auc_amt_wan=99.)])
    assert db.auction_log_verified_amounts(day) == {}
    db.auction_log_save(day, [row], source=source)
    db.auction_log_save(day, [dict(row, auc_amt_wan=100.)])
    db.auction_log_save(day, [dict(row, auc_amt_wan=200.)], source="snapshot_0925")
    db.auction_log_save(day, [dict(row, auc_amt_wan=300.)], source="trends_0925")
    db.auction_log_save(day, [dict(row, auc_amt_wan=400.)], source="trades_0925")
    db.auction_log_save(day, [dict(row, code="sz.000001")])
    assert db.auction_log_verified_amounts(day) == {"sh.600001": pytest.approx(12345.67)}
    snapshots = {row["code"]: dict(date=day, open=10., prev_close=10.)}
    assert db.auction_log_verified_amounts(day, snapshots=snapshots) == {"sh.600001": pytest.approx(12345.67)}
    snapshots[row["code"]]["open"] = 10.01
    assert db.auction_log_verified_amounts(day, snapshots=snapshots) == {}
    assert db.auction_log_unverified_count() == 1
    stats, = db.auction_log_stats()
    assert stats["close_samples"] == 0 and stats["open_win"] is stats["limit_rate"] is None
    stamp = day.replace("-", "") + "150002"
    updates = [(11., 10., stamp, 11., row["code"], 10., 10.)]
    for bad in ("145959", "156100", "1600xx"):
        db.auction_log_update_close(day, [(10., 0., stamp[:8] + bad, 11., row["code"], 10., 10.)])
    assert db.auction_log_stats()[0]["close_samples"] == 0
    db.auction_log_update_close(day, updates)
    db.auction_log_update_close(day, [(10., 0., stamp[:8] + "150001", 11., row["code"], 10., 10.)])
    stats, = db.auction_log_stats()
    assert stats["n"] == stats["limit_hits"] == 1 and stats["open_avg"] == 10.
    assert stats["limit_rate"] == stats["open_win"] == 100.
    assert db.auction_log_day_codes(day) == ["sh.600001", "sz.000001"]


def test_raw_auction_observations_survive_restart_without_polluting_candidate_stats(auction_db):
    day = (datetime.now(db._CHINA_TZ).date() - timedelta(days=1)).isoformat()
    row = dict(code="sz.000001", open=10.5, prev_close=10., amount=21000123.45,
               quote_ts=day.replace("-", "") + "092601")
    db.auction_observations_save(day, [row])
    db.auction_observations_save(day, [dict(row, amount=99999999.)])
    db._CACHE_INIT_PATH = None
    assert db.auction_observations_load(day) == {row["code"]: {k: v for k, v in row.items() if k != "code"}}
    assert db.auction_observations_load("2000-01-01") == {}
    assert not db.auction_log_stats() and not db.auction_log_day_codes(day)


@pytest.mark.parametrize("amount,previous,ratio", [
    ("15000000.14", "187500001.75", "8"),
    ("15000000.09", "100000000.60", "15"),
])
def test_auction_ledger_currency_roundtrip_preserves_exact_ratio_boundaries(auction_db, amount, previous, ratio):
    day = datetime.now(db._CHINA_TZ).date().isoformat()
    original = Decimal(amount)
    row = dict(code="sh.600001", open=10.5, prev_close=10.,
               auc_amt_wan=float(original) / 10000)
    db.auction_log_save(day, [row], source="trades_0925")
    snapshots = {row["code"]: dict(date=day, open=10.5, prev_close=10.)}
    restored = db.auction_log_verified_amounts(day, snapshots=snapshots)[row["code"]]
    assert Decimal(str(restored)) == original
    assert Decimal(str(restored)) * 100 / Decimal(previous) == Decimal(ratio)
    assert db.auction_log_verified_amounts(day, snapshots={row["code"]: dict(date=day, open=10.51, prev_close=10.)}) == {}


@pytest.mark.parametrize("change", [
    {"amount": 0.}, {"amount": float("nan")}, {"prev_close": True},
    {"quote_ts": "20000101093000"}, {"quote_ts": "20000102092600"},
    {"code": "sz.12345x"},
])
def test_raw_auction_invalid_batch_cannot_partially_write(auction_db, change):
    row = dict(code="sz.000001", open=10.5, prev_close=10., amount=21000123.45,
               quote_ts="20000101092600")
    with pytest.raises(ValueError):
        db.auction_observations_save("2000-01-01", [row, dict(row, **change)])
    assert db.auction_observations_load("2000-01-01") == {}


def test_auction_stats_use_matching_daily_bars_not_intraday_legacy_marks(auction_db):
    day = (datetime.now(db._CHINA_TZ).date() - timedelta(days=1)).isoformat()
    rows = [dict(code=f"sh.60000{i}", open=10., prev_close=10., pattern="弱转强", auc_amt_wan=123.) for i in range(4)]
    db.auction_log_save(day, rows, source="snapshot_0925")
    with db.connect() as conn:
        conn.execute("UPDATE auction_log SET close_px=11,day_pct=10,hit_limit=1")
        conn.executemany("INSERT INTO daily(code,date,open,close,pctChg,volume) VALUES(?,?,?,?,?,10000)", [
            ("sh.600000", day, 10., 9., -10.), ("sh.600001", day, 9.8, 9., -10.),
            ("sh.600002", day, 10., 9., 5.),
        ])
    stats, = db.auction_log_stats()
    assert stats["n"] == 4 and stats["close_samples"] == 1
    assert stats["limit_samples"] == 0 and stats["limit_rate"] is None
    assert stats["open_win"] == 0 and stats["open_avg"] == stats["day_avg"] == -10
