"""Unit tests for EastMoney K-line and Sina real-time quote fallbacks in sync.py."""
from datetime import datetime, timedelta, timezone
import pytest
import sync


class _FakeResp:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code
        self.encoding = "gbk"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_kline_history_falls_back_to_eastmoney_when_tencent_fails(monkeypatch):
    sync._KLINE_EXT_CACHE.clear()
    sync._KLINE_EXT_OFFLINE_UNTIL = 0.0
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("tx down")))

    seen = {}

    def fake_https_json(url, params, referer, **kw):
        seen["url"] = url
        seen["params"] = dict(params)
        seen["allow_failover"] = kw.get("allow_failover")
        return {
            "data": {
                "code": "002361",
                "market": 0,
                "klines": [
                    "2026-12-22,7.10,7.20,7.25,7.05,100000",
                    "2026-12-23,7.20,7.30,7.38,7.18,120000",
                    "2026-12-24,7.36,7.24,7.39,7.19,261314",
                ],
            }
        }

    monkeypatch.setattr(sync, "_https_json", fake_https_json)
    df = sync.fetch_kline_history("sz.002361", interval="日线", end_str="2026-12-24")
    assert df is not None and len(df) == 3
    assert seen["params"]["klt"] == "101" and seen["params"]["fqt"] == "1"
    assert seen["allow_failover"] is False
    assert df.iloc[-1]["close"] == 7.24 and df.iloc[-1]["volume"] == 26131400.0


def test_index_and_snapshots_fall_back_to_sina_when_tencent_fails(monkeypatch):
    sync._INDEX_CACHE.clear()
    sync._INDEX_OFFLINE_UNTIL = 0.0
    now_dt = datetime(2026, 12, 24, 14, 30, 0, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(sync, "_quote_now", lambda: now_dt)

    sina_idx = (
        'var hq_str_sh000001="上证指数,3578.00,3578.63,3583.72,3590.00,3570.00,0,0,'
        '400000000,450000000000,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,2026-12-24,14:29:55,00,";'
    )
    sina_stk = (
        'var hq_str_sz002361="神剑股份,7.360,7.300,7.240,7.390,7.190,7.240,7.250,'
        '26131435,189656799.660,8200,7.240,216700,7.230,194800,7.220,146000,7.210,10000,7.200,'
        '5000,7.250,12000,7.260,8000,7.270,9000,7.280,10000,7.290,2026-12-24,14:29:55,00";'
    )

    class _FakeSess:
        def get(self, url, **kw):
            if "qt.gtimg.cn" in url:
                raise RuntimeError("tencent timeout")
            if "hq.sinajs.cn" in url:
                return _FakeResp(sina_idx if "sh000001" in url else sina_stk)
            raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(sync, "_http_session", lambda: _FakeSess())

    idx = sync.fetch_index_quote("sh.000001")
    assert idx and idx["available"] is True and idx["price"] == 3583.72
    assert idx["change"] == 5.09 and idx["amount_yi"] == 4500.0 and idx["date"] == "2026-12-24"

    snaps = sync._fetch_tencent_snapshots(["sz.002361"])
    assert "sz.002361" in snaps
    sn = snaps["sz.002361"]
    assert sn["close"] == 7.24 and sn["best_bid"] == 7.24 and sn["best_ask"] == 7.25
    assert sn["best_bid_shares"] == 8200.0 and sn["best_ask_shares"] == 5000.0 and sn["quote_ts"] == "20261224142955"


def test_baostock_backfill_hard_timeout_prevents_94pct_hang(monkeypatch, tmp_path):
    import threading
    import time
    import db

    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "hang.sqlite3")
    db._init_cache()
    monkeypatch.setattr(sync, "BAOSTOCK_AVAILABLE", True)
    monkeypatch.setattr(sync, "_BAOSTOCK_RETRY_AFTER", 0.0)
    monkeypatch.setattr(sync, "_BAOSTOCK_BACKFILL_TIMEOUT", 0.15)
    monkeypatch.setattr(sync, "_recent_trade_days", lambda end: ("2026-12-24", "2026-12-23"))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {})
    for fn in ("_history_eastmoney", "_history_http", "_history_sina"):
        if hasattr(sync, fn):
            monkeypatch.setattr(sync, fn, lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("https fail")))

    release = threading.Event()

    def hung_query(fn):
        release.wait(timeout=3.0)

    monkeypatch.setattr(sync, "_query", hung_query)
    t0 = time.monotonic()
    try:
        res = sync.update_cache([("sz.002361", "神剑股份")], "2026-12-20", "2026-12-24", progress=None)
        elapsed = time.monotonic() - t0
    finally:
        release.set()

    assert elapsed < 1.5, f"sync hung instead of timing out: {elapsed:.2f}s"
    assert res["failed"] == 1 and sync.BAOSTOCK_AVAILABLE is False


def test_kline_history_pages_backward_only_when_qfq_overlap_matches(monkeypatch):
    sync._KLINE_EXT_CACHE.clear()
    sync._KLINE_EXT_OFFLINE_UNTIL = 0.0
    monkeypatch.setattr(sync, "_KLINE_PERIOD_MAP", {"日线": ("day", 3, 3)})

    # Page 1: 12-22..12-24; Page 2: 12-18..12-22 (exact overlap on 12-22); Page 3: mismatched price on 12-18 (must reject!)
    pages = {
        "": [
            ["2026-12-22", "10.00", "10.20", "10.30", "9.90", "1000"],
            ["2026-12-23", "10.20", "10.40", "10.50", "10.10", "1200"],
            ["2026-12-24", "10.40", "10.60", "10.70", "10.30", "1500"],
        ],
        "2026-12-22": [
            ["2026-12-18", "9.60", "9.80", "9.90", "9.50", "800"],
            ["2026-12-21", "9.80", "10.00", "10.10", "9.70", "900"],
            ["2026-12-22", "10.00", "10.20", "10.30", "9.90", "1000"],
        ],
        "2026-12-18": [
            ["2026-12-16", "9.00", "9.20", "9.30", "8.90", "700"],
            ["2026-12-17", "9.20", "9.50", "9.60", "9.10", "750"],
            ["2026-12-18", "9.99", "9.99", "9.99", "9.99", "800"],  # 口径不一致，必须拒拼
        ],
    }

    def fake_ifzq(path, params, **kw):
        end_p = params["param"].split(",")[3]
        return {"data": {"sz000001": {"qfqday": pages.get(end_p, [])}}}

    monkeypatch.setattr(sync, "_ifzq_json", fake_ifzq)
    df = sync.fetch_kline_history("sz.000001", interval="日线")
    assert df is not None
    dates = [d.strftime("%Y-%m-%d") for d in df["date"]]
    assert dates == ["2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]


def test_patch_missing_amounts_sohu_verifies_volume_before_updating(monkeypatch, tmp_path):
    import db
    import pandas as pd

    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "amt.sqlite3")
    db._init_cache()
    db._cache_write(pd.DataFrame([
        {"code": "sz.000158", "date": "2026-12-23", "open": 18.28, "high": 20.31, "low": 18.01, "close": 19.41, "volume": 411560400.0, "amount": None, "turn": None, "pctChg": 0.47, "isST": "0"},
        {"code": "sz.000158", "date": "2026-12-24", "open": 19.40, "high": 20.24, "low": 18.43, "close": 18.43, "volume": 329881700.0, "amount": None, "turn": None, "pctChg": -5.05, "isST": "0"},
    ]))

    class _FakeJsonResp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return [{
                "status": 0,
                "code": "cn_000158",
                "hq": [
                    # Exact volume match -> must update
                    ["2026-12-24", "19.40", "18.43", "-0.98", "-5.05%", "18.43", "20.24", "3298817", "636815.19", "20.74%"],
                    # Volume mismatch (50% off) -> must reject!
                    ["2026-12-23", "18.28", "19.41", "0.09", "0.47%", "18.01", "20.31", "2000000", "380000.00", "12.00%"],
                ],
            }]

    class _FakeSess:
        def get(self, url, **kw):
            return _FakeJsonResp()

    monkeypatch.setattr(sync, "_http_session", lambda: _FakeSess())
    patched = sync._patch_missing_amounts_sohu(["sz.000158"], "2026-12-20", "2026-12-24", pause=0.0)
    assert patched == 1
    with db.connect() as conn:
        r24 = conn.execute("SELECT amount, turn FROM daily WHERE code='sz.000158' AND date='2026-12-24'").fetchone()
        r23 = conn.execute("SELECT amount, turn FROM daily WHERE code='sz.000158' AND date='2026-12-23'").fetchone()
    assert r24 == (6368151900.0, 20.74)
    assert r23 == (None, None)


def test_push2his_direct_cooldown_without_failover_to_push2test(monkeypatch):
    with sync._EM_PUSH_COOLDOWN_LOCK:
        sync._EM_DIRECT_COOLDOWN.clear()
        sync._EM_DIRECT_FAILS.clear()
    seen = []

    def fake_direct(url, params, referer, timeout=12, retries=3):
        seen.append(url)
        raise RuntimeError("remote closed")

    monkeypatch.setattr(sync, "_https_json_direct", fake_direct)
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    for _ in range(sync._EM_DIRECT_FAIL_THRESHOLD):
        with pytest.raises(RuntimeError):
            sync._https_json(url, {}, "https://quote.eastmoney.com/", timeout=2, retries=1, allow_failover=False)
    assert len(seen) == sync._EM_DIRECT_FAIL_THRESHOLD
    assert all("push2test" not in u for u in seen)

    # Next call during cooldown fails fast without hitting _https_json_direct.
    with pytest.raises(RuntimeError, match="限流冷却中"):
        sync._https_json(url, {}, "https://quote.eastmoney.com/", timeout=2, retries=1, allow_failover=False)
    assert len(seen) == sync._EM_DIRECT_FAIL_THRESHOLD

    with sync._EM_PUSH_COOLDOWN_LOCK:
        sync._EM_DIRECT_COOLDOWN.clear()
        sync._EM_DIRECT_FAILS.clear()


def test_update_cache_catches_up_lingering_null_amounts_on_snapshot_sync(monkeypatch, tmp_path):
    import db
    import pandas as pd

    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "catchup.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    db._cache_write(pd.DataFrame([
        {"code": "sz.000158", "date": "2026-12-23", "open": 18.28, "high": 20.31, "low": 18.01, "close": 19.41, "volume": 411560400.0, "amount": None, "turn": None, "pctChg": 0.47, "isST": "0"},
    ]))
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO sync_meta(code, start_date, through_date) VALUES ('sz.000158', '2026-12-01', '2026-12-23')")

    monkeypatch.setattr(sync, "_recent_trade_days", lambda end: ("2026-12-24", "2026-12-23"))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-12-24")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda candidates, **kw: {
        "sz.000158": {
            "code": "sz.000158", "date": "2026-12-24", "quote_ts": "20261224150000", "status": "",
            "open": 19.40, "high": 20.24, "low": 18.43, "close": 18.43,
            "prev_close": 19.41, "volume": 329881700.0, "amount": 6368151900.0, "turn": 20.74, "pctChg": -5.05, "name": "常山北明",
        }
    })
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: False)
    seen_patch = {}

    def fake_patch(codes, start, end, **kw):
        seen_patch["codes"] = set(codes)
        seen_patch["start"] = start
        seen_patch["end"] = end
        return 1

    monkeypatch.setattr(sync, "_patch_missing_amounts_sohu", fake_patch)
    sync.update_cache([("sz.000158", "常山北明")], "2026-12-01", "2026-12-24", None)
    assert seen_patch["codes"] == {"sz.000158"}
    assert seen_patch["end"] == "2026-12-24"
