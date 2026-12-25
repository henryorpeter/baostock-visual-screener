"""Tests for 5-day intraday, minute K-lines (1/5/15/30/60/120m), yearly K-line, and TD Sequential (神奇九转)."""

import asyncio
import json
from pathlib import Path
import re
import shutil
import subprocess

import pandas as pd
import pytest

import charts
import db
import sync
import web_server


def _asgi_get(path, query_string=""):
    sent = {"done": False}
    out = {"status": 0, "body": bytearray()}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            out["body"].extend(msg.get("body", b""))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "scheme": "http", "path": path,
        "raw_path": path.encode("ascii"), "query_string": query_string.encode("utf-8"),
        "headers": [(b"host", b"127.0.0.1:8506")], "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8506),
    }
    asyncio.run(web_server.web_app(scope, receive, send))
    return out["status"], json.loads(out["body"].decode("utf-8"))


def test_aggregate_120m_groups_am_and_pm_sessions():
    df60 = pd.DataFrame([
        {"date": pd.Timestamp("2026-12-25 10:30:00"), "open": 7.20, "high": 7.30, "low": 7.10, "close": 7.15, "volume": 1000.0},
        {"date": pd.Timestamp("2026-12-25 11:30:00"), "open": 7.15, "high": 7.25, "low": 7.05, "close": 7.08, "volume": 1500.0},
        {"date": pd.Timestamp("2026-12-25 14:00:00"), "open": 7.08, "high": 7.12, "low": 6.90, "close": 6.95, "volume": 2000.0},
        {"date": pd.Timestamp("2026-12-25 15:00:00"), "open": 6.95, "high": 6.98, "low": 6.81, "close": 6.83, "volume": 2500.0},
    ])
    agg = sync._aggregate_120m(df60)
    assert len(agg) == 2
    assert agg.iloc[0]["date"] == pd.Timestamp("2026-12-25 11:30:00")
    assert agg.iloc[0]["open"] == 7.20 and agg.iloc[0]["high"] == 7.30 and agg.iloc[0]["low"] == 7.05 and agg.iloc[0]["close"] == 7.08
    assert agg.iloc[0]["volume"] == 2500.0
    assert agg.iloc[1]["date"] == pd.Timestamp("2026-12-25 15:00:00")
    assert agg.iloc[1]["close"] == 6.83 and agg.iloc[1]["volume"] == 4500.0


def test_yearly_and_minute_kline_and_fiveday_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "iv_test.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    db._cache_write(pd.DataFrame([
        {"code": "sz.002361", "date": "2025-12-30", "open": 5.0, "high": 6.0, "low": 4.8, "close": 5.5, "volume": 1000000.0, "amount": 5500000.0, "turn": 1.0, "pctChg": 1.0, "isST": "0", "turn_source": "腾讯行情"},
        {"code": "sz.002361", "date": "2026-06-15", "open": 5.6, "high": 9.0, "low": 5.4, "close": 7.5, "volume": 2000000.0, "amount": 15000000.0, "turn": 2.0, "pctChg": 2.0, "isST": "0", "turn_source": "腾讯行情"},
        {"code": "sz.002361", "date": "2026-12-25", "open": 7.2, "high": 7.3, "low": 6.8, "close": 6.83, "volume": 3000000.0, "amount": 21000000.0, "turn": 4.19, "pctChg": -5.66, "isST": "0", "turn_source": "腾讯行情"},
    ]))
    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_kline_daily_stats", lambda *a, **k: {})
    monkeypatch.setattr(web_server, "_verified_daily_close", lambda *a, **k: None)

    # 1. Yearly K-line aggregates into 2025 and 2026
    st_y, py = _asgi_get("/api/kline/sz.002361", "interval=%E5%B9%B4K&end=2026-12-25")
    assert st_y == 200
    assert len(py["bars"]) == 2
    assert py["bars"][-1]["open"] == 5.6 and py["bars"][-1]["high"] == 9.0 and py["bars"][-1]["close"] == 6.83

    # 2. Minute K-line (60分) returns numeric Unix timestamps + time_label and float_shares=None
    min_df = pd.DataFrame([
        {"date": pd.Timestamp("2026-12-25 10:30:00"), "open": 7.2, "high": 7.26, "low": 7.0, "close": 7.05, "volume": 500000.0},
        {"date": pd.Timestamp("2026-12-25 11:30:00"), "open": 7.05, "high": 7.1, "low": 6.9, "close": 6.92, "volume": 600000.0},
        {"date": pd.Timestamp("2026-12-25 14:00:00"), "open": 6.92, "high": 6.95, "low": 6.85, "close": 6.88, "volume": 700000.0},
        {"date": pd.Timestamp("2026-12-25 15:00:00"), "open": 6.88, "high": 6.89, "low": 6.81, "close": 6.83, "volume": 800000.0},
    ])
    monkeypatch.setattr(sync, "fetch_minute_kline", lambda code, iv, count=320: (min_df.copy(), "腾讯分钟K线"))
    st_m, pm = _asgi_get("/api/kline/sz.002361", "interval=60%E5%88%86")
    assert st_m == 200
    assert pm["is_minute"] is True
    assert pm["float_shares"] is None
    assert len(pm["bars"]) == 4
    assert isinstance(pm["bars"][-1]["time"], int)
    assert pm["bars"][-1]["time_label"] == "2026-12-25 15:00"

    # 3. 5-day intraday endpoint
    monkeypatch.setattr(sync, "fetch_fiveday_minute", lambda code: {
        "code": code, "name": "神剑股份", "date": "2026-12-25", "prev_close": 7.69,
        "days": [{"date": "2026-12-25", "prev_close": 7.24, "start_idx": 0, "count": 2}],
        "points": [
            {"idx": 0, "date": "2026-12-25", "time": "09:30", "label": "12-25 09:30", "price": 7.23, "avg": 7.23, "volume": 10000},
            {"idx": 1, "date": "2026-12-25", "time": "15:00", "label": "12-25 15:00", "price": 6.83, "avg": 7.01, "volume": 20000},
        ],
        "source": "腾讯五日分时",
    })
    st_f, pf = _asgi_get("/api/fiveday/sz.002361")
    assert st_f == 200
    assert pf["prev_close"] == 7.69 and len(pf["points"]) == 2


def test_td_nine_js_logic_matches_ths_rules():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    app_js = (Path(__file__).resolve().parents[1] / "static" / "app.js").read_text(encoding="utf-8")
    m = re.search(r"function computeTdNine\(bars\)\s*\{[\s\S]*?\n  \}", app_js)
    assert m, "computeTdNine function not found in static/app.js"
    fn_src = m.group(0)
    script = f"""
{fn_src}
// Construct 20 monotonically decreasing bars -> 4 warmup + 16 consecutive down bars = complete 1..9 + live tail 1..7
const bars = Array.from({{ length: 20 }}, (_, i) => ({{ close: 100 - i }}));
const res = computeTdNine(bars);
if (res.length !== 16) throw new Error('expected 16 items (9 + 7 tail), got ' + res.length);
if (res[8].count !== 9 || res[8].dir !== 'down' || res[8].idx !== 12) throw new Error('bad first 9: ' + JSON.stringify(res[8]));
if (res[9].count !== 1 || res[15].count !== 7 || res[15].idx !== 19) throw new Error('bad live tail 1..7: ' + JSON.stringify(res.slice(9)));

// Short aborted 3-bar down sequence in middle should be filtered out, keeping chart clean
const noisy = [
  {{close: 10}}, {{close: 10}}, {{close: 10}}, {{close: 10}},
  {{close: 9}}, {{close: 9}}, {{close: 9}},  // aborted 3-bar down run
  {{close: 11}}, {{close: 11}}, {{close: 11}}, {{close: 11}}, {{close: 11}},
];
const resNoisy = computeTdNine(noisy);
if (resNoisy.some(x => x.dir === 'down')) throw new Error('aborted short run should be hidden: ' + JSON.stringify(resNoisy));
console.log('TD9_OK');
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node failed: {proc.stderr}\n{proc.stdout}"
    assert "TD9_OK" in proc.stdout
