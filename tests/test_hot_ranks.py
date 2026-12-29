"""Ranks survive provider failures without fabricating current quotes or classifications."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import threading

import pytest

import db
import sync


PROFILE_LOADER = sync._hot_stock_profiles
DAY = "2026-12-16"
CODE = "sz.000158"


@pytest.fixture
def hot_env(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "hot.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    monkeypatch.setattr(sync, "_HOT_CACHE", {"ts": 0., "day": "", "data": None})
    monkeypatch.setattr(sync, "_HOT_BG_REFRESHING", False)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 16, 14, 0, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: DAY)
    monkeypatch.setattr(sync, "_fetch_ths_hot", lambda *a: [{"rank": 1, "code": CODE, "name": "常山北明", "concepts": ["华为概念"]}])
    monkeypatch.setattr(sync, "_fetch_em_hot", lambda *a: [{"rank": 2, "code": CODE}])
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {
        CODE: {"date": DAY, "quote_ts": "20261216140000", "name": "常山北明", "close": 11., "prev_close": 10.,
               "pctChg": 10., "turn": 2., "amount": 1e9, "limit_up": 11., "limit_down": 9.}})


def test_hot_ranks_keep_sector_and_concepts_separate(hot_env, monkeypatch):
    monkeypatch.setattr(sync, "_hot_stock_profiles", lambda codes: {CODE: {
        "available": True, "industries": ["计算机", "IT服务"], "concepts": ["华为概念", "信创"]}})
    data = sync.fetch_hot_ranks(force=True)
    for board in ("ths", "em", "dual"):
        row = data[board][0]
        assert row["industries"] == ["计算机", "IT服务"]
        assert row["concepts"] == ["华为概念", "信创"]
        assert "IT服务" not in row["concepts"] and row["price"] == 11.
    assert data["available"] and not data["stale"]
    assert data["rank_fetched_at"] == "2026-12-16 14:00:00"


def test_empty_and_failed_providers_preserve_rank_after_restart(hot_env, monkeypatch):
    original = sync.fetch_hot_ranks(force=True)
    sync._HOT_CACHE.update(ts=0., day="", data=None)
    monkeypatch.setattr(sync, "_fetch_ths_hot", lambda *a: [])
    def failing(*args):
        raise RuntimeError("provider offline")
    monkeypatch.setattr(sync, "_fetch_em_hot", failing)
    result = sync.fetch_hot_ranks(force=True)
    assert not result["available"] and result["stale"]
    assert result["rank_fetched_at"] == original["rank_fetched_at"]
    assert set(result["source_errors"]) == {"ths", "em"}
    assert result["sources"] == {"ths_ok": False, "em_ok": False}
    assert result["quote_count"] == 0 and result["quote_missing"] == 2
    for board in ("ths", "em", "dual"):
        row = result[board][0]
        assert row["code"] == CODE and row["rank"] == original[board][0]["rank"]
        assert row["quote_status"] == "stale"
        assert row["price"] is row["pctChg"] is row["turn"] is row["amount_yi"] is None
        assert not row["is_limit_up"] and not row["is_limit_down"]
    assert sync._verified_hot_code_sets(result, DAY) == (set(), set())
    persisted = json.loads(db._setting_get("hot_ranks_display"))
    assert persisted["ths"][0]["price"] == 11., "Failure must not replace the saved successful result."


@pytest.mark.parametrize("same_tick", [False, True])
def test_partial_source_failure_returns_current_single_board(hot_env, monkeypatch, same_tick):
    if same_tick:
        monkeypatch.setattr(sync.time, "monotonic", lambda: 100.)
    sync.fetch_hot_ranks(force=True)
    monkeypatch.setattr(sync, "_fetch_ths_hot", lambda *a: [])
    current = sync.fetch_hot_ranks(force=True)
    assert current["available"] and not current["stale"]
    assert not current["ths"] and not current["dual"] and len(current["em"]) == 1
    assert current["em"][0]["rank"] == 2 and current["em"][0]["price"] == 11.
    assert "ths" in current["source_errors"]


def test_profile_loader_uses_cache_and_only_fetches_missing(hot_env, monkeypatch):
    cached = {"available": True, "industries": ["计算机"], "concepts": ["信创"]}
    calls = []
    db.stock_profile_save(CODE, cached)
    monkeypatch.setattr(sync, "fetch_stock_profile", lambda code: calls.append(code) or {
        "available": True, "industries": ["机械设备"], "concepts": ["机器人"]})
    profiles = PROFILE_LOADER([CODE, "sz.002031", "sz.002031"])
    assert profiles[CODE]["industries"] == cached["industries"] and calls == ["sz.002031"]
    assert profiles["sz.002031"]["industries"] == ["机械设备"]


def test_profile_batch_preserves_expiry_and_skips_corrupt_rows(hot_env, monkeypatch):
    monkeypatch.setattr(db, "datetime", sync.datetime)
    db._init_cache()
    codes = [f"sz.{i:06d}" for i in range(503)]
    with db.connect() as conn:
        conn.executemany("INSERT INTO stock_profile VALUES(?,?,?,?,?,?)", [
            (code, '["计算机"]', "湖南", '["信创"]', '[]', "2026-12-09") for code in codes])
        conn.execute("UPDATE stock_profile SET updated_at='2026-12-08' WHERE code=?", (codes[0],))
        conn.execute("UPDATE stock_profile SET industries_json='invalid' WHERE code=?", (codes[1],))
    connect, calls = db.connect, []
    def counted(*args, **kwargs):
        calls.append(1)
        return connect(*args, **kwargs)
    monkeypatch.setattr(db, "connect", counted)
    profiles = db.stock_profiles_get(codes + [codes[2], "sh.999999"])
    assert len(calls) == 1 and set(profiles) == set(codes[2:])
    for code in (codes[2], codes[499], codes[500], codes[-1]):
        assert profiles[code] == db.stock_profile_get(code)
        assert profiles[code]["industries"] == ["计算机"] and profiles[code]["concepts"] == ["信创"]
    assert db.stock_profile_get(codes[0]) is None
    assert db.stock_profile_get(codes[1]) is None
    assert db.stock_profile_get(codes[0], max_age_days=8)["region"] == "湖南"
    calls.clear()
    assert db.stock_profiles_get([]) == {} and not calls


@pytest.mark.parametrize("force", [False, True])
def test_simultaneous_refreshes_share_one_upstream_scan(hot_env, monkeypatch, force):
    entered, release, second_waiting = threading.Event(), threading.Event(), threading.Event()
    lock = threading.Lock()
    class FetchLock:
        def __enter__(self):
            if entered.is_set():
                second_waiting.set()
            return lock.__enter__()
        def __exit__(self, *args):
            return lock.__exit__(*args)
    monkeypatch.setattr(sync, "_HOT_FETCH_LOCK", FetchLock())
    monkeypatch.setattr(sync.time, "monotonic", lambda: 100.)
    calls = []
    def blocked(*args):
        calls.append(1)
        entered.set()
        assert release.wait(3)
        return [{"rank": 1, "code": CODE}]
    monkeypatch.setattr(sync, "_fetch_ths_hot", blocked)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(sync.fetch_hot_ranks, force=force)
        assert entered.wait(3)
        second = pool.submit(sync.fetch_hot_ranks, force=force)
        assert second_waiting.wait(3)
        release.set()
        assert first.result() is second.result()
    assert sync.fetch_hot_ranks() is first.result()
    assert len(calls) == 1


def test_expired_warm_cache_returns_immediately_and_refreshes_in_background(hot_env, monkeypatch):
    now_t = [100.0]
    monkeypatch.setattr(sync.time, "monotonic", lambda: now_t[0])
    initial = sync.fetch_hot_ranks(force=True)
    refreshed = threading.Event()
    def next_ths(*args):
        refreshed.set()
        return [{"rank": 5, "code": CODE, "name": "常山北明", "concepts": ["华为概念"]}]
    monkeypatch.setattr(sync, "_fetch_ths_hot", next_ths)
    now_t[0] = 200.0  # past _HOT_TTL
    fast = sync.fetch_hot_ranks(force=False)
    assert fast is initial
    assert refreshed.wait(3)
    for _ in range(50):
        if sync._HOT_CACHE["data"] is not initial:
            break
        threading.Event().wait(0.02)
    assert sync._HOT_CACHE["data"] is not initial
    assert sync._HOT_CACHE["data"]["ths"][0]["rank"] == 5


def test_fetch_em_hot_retries_once_on_stale_connection(monkeypatch):
    import requests
    calls = []
    class FakeResp:
        def raise_for_status(self): pass
        def json(self): return {"data": [{"sc": "SZ000158", "rk": 1, "hisRc": 2}]}
    class FakeSession:
        def post(self, url, **kw):
            calls.append(kw.get("headers", {}))
            if len(calls) == 1:
                raise requests.ConnectionError("RemoteDisconnected")
            return FakeResp()
    monkeypatch.setattr(sync, "_http_session", lambda: FakeSession())
    rows = sync._fetch_em_hot(10)
    assert len(calls) == 2 and calls[1].get("Connection") == "close"
    assert rows and rows[0]["code"] == CODE and rows[0]["rank"] == 1
