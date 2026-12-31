"""No fabricated zeros, valuations, or dates in market overview providers."""
from datetime import datetime
from concurrent.futures import Future, ThreadPoolExecutor
import threading

import pytest

import db
import sync


DAY = "2026-12-11"
CODE = "sh.600001"


@pytest.mark.parametrize("kind", ["flow", "hotmap"])
@pytest.mark.parametrize("outcome", ["success", "unavailable", "error"])
def test_market_refreshes_coalesce_waiters_and_allow_sequential_force(monkeypatch, clock, kind, outcome):
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
    calls = []
    result = dict(available=outcome == "success", fetched_date=DAY)
    class ObservedFuture(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)
    monkeypatch.setattr(sync, "Future", ObservedFuture)
    monkeypatch.setattr(sync, "_MFLOW_CACHE", {})
    monkeypatch.setattr(sync, "_MFLOW_PENDING", {})
    monkeypatch.setattr(sync, "_HOTMAP_CACHE", {"ts": 0., "data": None})
    monkeypatch.setattr(sync, "_HOTMAP_PENDING", None)
    def refresh(*args):
        calls.append(args)
        entered.set()
        assert release.wait(10)
        if outcome == "error":
            raise RuntimeError("upstream unavailable")
        return result
    monkeypatch.setattr(sync, "_refresh_market_flow" if kind == "flow" else "_refresh_market_hotmap", refresh)
    fetch = sync.fetch_market_flow if kind == "flow" else sync.fetch_market_hotmap
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(fetch, force=True)
        try:
            assert entered.wait(3)
            second = pool.submit(fetch, force=False)
            assert waiting.wait(3)
        finally:
            release.set()
        for request in (first, second):
            if outcome == "error":
                with pytest.raises(RuntimeError, match="upstream unavailable"):
                    request.result(timeout=3)
            else:
                assert request.result(timeout=3) is result
    assert len(calls) == 1
    if outcome == "error":
        with pytest.raises(RuntimeError):
            fetch(force=True)
    else:
        assert fetch(force=True) is result
    assert len(calls) == 2 and not sync._MFLOW_PENDING and sync._HOTMAP_PENDING is None


def test_market_flow_different_queries_do_not_block_each_other(monkeypatch, clock):
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sync, "_MFLOW_CACHE", {})
    monkeypatch.setattr(sync, "_MFLOW_PENDING", {})
    def refresh(board, sort_by, force):
        if board == "industry" and sort_by == "net":
            entered.set()
            assert release.wait(10)
        return board, sort_by
    monkeypatch.setattr(sync, "_refresh_market_flow", refresh)
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(sync.fetch_market_flow, force=True)
        try:
            assert entered.wait(3)
            assert pool.submit(sync.fetch_market_flow, "concept").result(timeout=2) == ("concept", "net")
            assert pool.submit(sync.fetch_market_flow, "industry", "pct").result(timeout=2) == ("industry", "pct")
        finally:
            release.set()
        assert first.result(timeout=3) == ("industry", "net")


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", Clock)


def snap(**changes):
    return {"date": DAY, "quote_ts": "20261211150000", "name": "测试股", "close": 11.,
            "prev_close": 10., "pctChg": 10., "amount": 1e9, "turn": 1.,
            "limit_up": 11., "limit_down": 9., **changes}


@pytest.mark.parametrize("changes", [
    {"date": "2026-12-10", "quote_ts": "20261210150000"},
    {"quote_ts": ""}, {"quote_ts": "20261211160001"},
    {"quote_ts": "20261211140000"}, {"prev_close": 0},
    {"pctChg": 9.}, {"close": float("nan")}, {"is_delisted": True},
])
def test_hot_rows_keep_rank_but_reject_unverified_quotes(clock, monkeypatch, changes):
    monkeypatch.setattr(sync, "_HOT_CACHE", {"ts": 0., "day": "", "data": None})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: DAY)
    monkeypatch.setattr(sync, "_fetch_ths_hot", lambda *a: [{"rank": 1, "code": CODE, "name": "测试股"}])
    monkeypatch.setattr(sync, "_fetch_em_hot", lambda *a: [])
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap(**changes)})
    data = sync.fetch_hot_ranks(force=True)
    row = data["ths"][0]
    assert row["rank"] == 1 and row["price"] is None and row["pctChg"] is None
    assert row["turn"] is None and row["amount_yi"] is None
    assert not row["is_limit_up"] and not row["is_limit_down"]
    assert not data["available"] and data["stale"] and data["quote_missing"] == 1


def test_hot_partial_validity_is_explicit(clock, monkeypatch):
    monkeypatch.setattr(sync, "_HOT_CACHE", {"ts": 0., "day": "", "data": None})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: DAY)
    monkeypatch.setattr(sync, "_fetch_ths_hot", lambda *a: [
        {"rank": 1, "code": CODE}, {"rank": 2, "code": "sh.600002"}])
    monkeypatch.setattr(sync, "_fetch_em_hot", lambda *a: [])
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap()})
    data = sync.fetch_hot_ranks(force=True)
    assert data["available"] and data["stale"] is False and data["trade_date"] == DAY
    assert data["quote_count"] == data["quote_missing"] == 1
    assert data["ths"][0]["quote_status"] == "snapshot"
    assert data["ths"][1]["quote_status"] == "unavailable"


@pytest.mark.parametrize("elapsed,status", [(30, "live"), (91, "stale")])
def test_intraday_quote_age_is_checked(monkeypatch, elapsed, status):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 10, 2, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", Clock)
    ts = "20261211100130" if elapsed == 30 else "20261211100029"
    assert sync._snapshot_quote_metadata(snap(quote_ts=ts), DAY)["quote_status"] == status


def test_flow_parser_preserves_missing_and_real_zero(clock):
    for board in ("industry", "concept", "stock"):
        row = {"f12": "600001" if board == "stock" else "BK001", "f14": "测试", "f3": 0,
               "f62": "-", "f184": None, "f66": 0, "f104": "-", "f105": 0}
        parsed = sync._parse_sector_rows([row], board)[0]
        assert parsed["pct_chg"] == 0 and parsed["super_yi"] == 0
        assert parsed["net_yi"] is None and parsed["net_pct"] is None
        assert parsed["up_cnt"] is None
        assert parsed["trade_date"] == "" and parsed["quote_status"] == "unavailable"


@pytest.mark.parametrize("daily,stamp", [(True, "2026-12-12"), (False, "2026-12-12 10:00")])
def test_flow_rejects_future_provider_points(clock, daily, stamp):
    assert sync._parse_fflow_klines([f"{stamp},1,2,3,4,5"], daily=daily)["points"] == []


@pytest.mark.parametrize("dated", [True, False])
def test_flow_date_cannot_be_borrowed_from_curve(clock, monkeypatch, dated):
    monkeypatch.setattr(sync, "_MFLOW_CACHE", {})
    monkeypatch.setattr(sync, "_MFLOW_SHARED_MEM", {"mflow_ts": 0., "mflow": None, "br_ts": 0., "breadth": None})
    monkeypatch.setattr(sync, "_MFLOW_PERSIST_TS", {})
    monkeypatch.setattr(sync, "_mflow_load_persisted", lambda *a: (None, None))
    monkeypatch.setattr(sync, "_mflow_save_persisted", lambda *a, **k: None)
    monkeypatch.setattr(sync, "_local_latest_breadth", lambda: None)
    epoch = int(datetime(2026, 12, 11, 15, tzinfo=sync._CHINA_TZ).timestamp())

    def provider(url, params, *a, **k):
        if "clist" in url:
            row = {"f12": "BK001", "f14": "测试", "f3": "-", "f62": "-"}
            if dated:
                row["f124"] = epoch
            return {"data": {"total": 1, "diff": [row]}}
        if "fflow" in url:
            return {"data": {"klines": [f"{DAY} 15:00,100000000,1,2,3,4"]}}
        return {"data": {"diff": []}}

    monkeypatch.setattr(sync, "_https_json", provider)
    data = sync.fetch_market_flow(force=True)
    assert data["market_flow"]["latest"]["date"] == DAY
    assert data["trade_date"] == (DAY if dated else "")
    assert data["stale"] is (not dated)
    assert data["heatmap"][0]["net_yi"] is None


def test_partial_orderbook_has_no_invented_totals_or_ratio():
    qt = [""] * 30
    for i in range(5):
        qt[9 + i * 2], qt[10 + i * 2] = "10", "100"
        qt[19 + i * 2], qt[20 + i * 2] = "10.1", "50"
    qt[20] = "-"
    data = sync._parse_orderbook_from_qt(qt)
    assert data["asks"][-1]["lots"] is None and data["asks"][-1]["amt_wan"] is None
    assert data["ask_total_wan"] is None and data["weibi"] is None
    assert data["bid_total_wan"] == 50. and not data["complete"]
    assert data["inner_vol"] is None and data["outer_vol"] is None


@pytest.mark.parametrize("cap,shares,expected", [("1.10", "10000000", 1.1e8), ("9", "10000000", None), ("1.10", "", None)])
def test_snapshot_market_cap_must_match_price_times_shares(clock, monkeypatch, cap, shares, expected):
    qt = [""] * 80
    for idx, value in {1: "测试股", 3: "11", 4: "10", 5: "10.1", 6: "1000", 30: "20261211150000",
                       32: "10", 33: "11", 34: "10", 37: "100", 38: "1", 44: cap, 72: shares}.items():
        qt[idx] = value
    class Response:
        text = 'v_sh600001="' + "~".join(qt) + '";'
        def raise_for_status(self):
            pass
    class Session:
        def get(self, *a, **k):
            return Response()
    monkeypatch.setattr(sync, "_http_session", Session)
    value = sync._fetch_tencent_snapshots([CODE])[CODE]["float_market_cap"]
    assert value == pytest.approx(expected) if expected is not None else value is None


def _hotmap_mocks(monkeypatch, settings, snapshots):
    monkeypatch.setattr(sync, "_HOTMAP_CACHE", {"ts": 0., "data": None})
    monkeypatch.setattr(sync, "_MFLOW_CACHE", {})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: DAY)
    monkeypatch.setattr(sync, "_https_json", lambda *a, **k: {})
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: snapshots)
    monkeypatch.setattr(db, "_setting_get", lambda key, default="": settings.get(key, default))
    monkeypatch.setattr(db, "_setting_set", lambda key, value: settings.update({key: value}))
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def execute(self, *a):
            return []
    monkeypatch.setattr(db, "connect", lambda **k: Connection())


def test_hotmap_uses_real_cap_and_separate_layout_weight(clock, monkeypatch):
    settings = {"mflow_hotmap_meta": '{"sh.600001":{"sec":"行业","cap":999},"sh.600002":{"sec":"行业","cap":888}}'}
    snapshots = {CODE: snap(float_market_cap=0.5e8), "sh.600002": snap(amount=0, float_market_cap=None)}
    _hotmap_mocks(monkeypatch, settings, snapshots)
    data = sync.fetch_market_hotmap(force=True)
    stocks = {r["c"]: r for r in data["sectors"][0]["stocks"]}
    assert stocks[CODE]["cap"] == 0.5 and stocks[CODE]["weight"] == 0.5
    assert stocks["sh.600002"]["cap"] is None and stocks["sh.600002"]["weight"] == 1.
    assert stocks["sh.600002"]["weight_source"] == "equal" and stocks["sh.600002"]["amt"] == 0
    assert data["sectors"][0]["cap"] is None and data["sectors"][0]["net"] is None
    assert data["cap_coverage"] == {"known": 1, "total": 2}
    assert data["trade_date"] == DAY and not data["stale"]


def test_hotmap_rejects_legacy_persisted_estimates(clock, monkeypatch):
    settings = {"mflow_hotmap": '{"available":true,"stock_count":1,"sectors":[{"cap":999}]}'}
    _hotmap_mocks(monkeypatch, settings, {})
    data = sync.fetch_market_hotmap(force=True)
    assert not data["available"] and data["stale"] and data["sectors"] == []


def test_undated_stream_event_never_becomes_today_alert(clock, monkeypatch):
    radar = sync.IntradayRadar()
    radar._scope = "all"
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: pytest.fail("undated events cannot be rescued by today's quote"))
    row = {"tm": 100500, "c": "600001", "m": 1, "n": "测试股", "t": 8201, "i": "0.03,10.3,0.001"}
    assert radar._ingest_live_changes([row], 100., datetime(2026, 12, 11, 10, 5, 2), set()) == 0
    assert not radar._alerts and not radar._tracking


@pytest.mark.parametrize("case", ["valid", "old_quote", "missing_limit", "wrong_limit", "future_event", "invalid_time"])
def test_dated_stream_requires_current_quote_and_exact_limit(clock, monkeypatch, case):
    radar = sync.IntradayRadar()
    radar._scope = "all"
    row = {"date": DAY, "tm": 100500, "c": "600001", "m": 1, "n": "测试股", "t": 4,
           "i": "11,67000,11,0.1"}
    quote = snap(quote_ts="20261211100502")
    if case == "old_quote":
        quote["quote_ts"], quote["date"] = "20261210100502", "2026-12-10"
    elif case == "missing_limit":
        quote.pop("limit_up")
    elif case == "wrong_limit":
        quote["limit_up"] = 11.01
    elif case == "future_event":
        row["tm"] = 100503
    elif case == "invalid_time":
        row["tm"] = 109999
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: quote})
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: None)
    monkeypatch.setattr(db, "radar_log_update", lambda *a: None)
    count = radar._ingest_live_changes([row], 100., datetime(2026, 12, 11, 10, 5, 2), set())
    assert count == (1 if case == "valid" else 0)
    if count:
        alert = radar._alerts[0]
        assert all(alert[key] is None for key in ("abr", "buy_net_wan", "d_pct", "d_amt_wan", "rush_score"))
        assert alert["hit_limit"] == 1 and alert["quote_date"] == DAY


def test_stream_speed_has_original_sign_and_no_fabricated_floor(clock, monkeypatch):
    radar = sync.IntradayRadar()
    radar._scope = "all"
    row = {"date": DAY, "tm": 100500, "c": "600001", "m": 1, "n": "测试股", "t": 8201,
           "i": "0.03,10.3,-0.003"}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap(
        quote_ts="20261211100502", close=10.3, pctChg=3., limit_up=None)})
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: None)
    monkeypatch.setattr(db, "radar_log_update", lambda *a: None)
    assert radar._ingest_live_changes([row], 100., datetime(2026, 12, 11, 10, 5, 2), set()) == 1
    alert = radar._alerts[0]
    assert alert["source_speed_pct"] == -.3 and alert["d_pct"] is None
    assert alert["hit_limit"] is None and radar._tracking[alert["uid"]]["limit_up"] == 0


@pytest.mark.parametrize("change", [
    {"date": "2026-12-10"}, {"quote_ts": ""}, {"quote_ts": "20261211100300"},
    {"quote_ts": "20261211100503"}, {"prev_close": None}, {"pctChg": 5.},
    {"is_delisted": True}, {"outer_vol": None}, {"inner_vol": None},
])
def test_window_radar_rejects_bad_evidence_before_baseline_or_tracking(clock, change):
    radar = sync.IntradayRadar()
    quote = snap(quote_ts="20261211100500", close=10.3, pctChg=3.,
                 volume=1e6, outer_vol=1000, inner_vol=500)
    quote.update(change)
    assert radar._process_snapshots({CODE: quote}, 100., datetime(2026, 12, 11, 10, 5, 2)) == []
    assert CODE not in radar._history and not radar._alerts


def test_window_radar_does_not_count_repeated_quote_as_new_sample(clock):
    radar = sync.IntradayRadar()
    quote = snap(quote_ts="20261211100500", close=10.3, pctChg=3.,
                 volume=1e6, outer_vol=1000, inner_vol=500)
    now = datetime(2026, 12, 11, 10, 5, 2)
    for mono in (100., 110., 120.):
        assert radar._process_snapshots({CODE: quote}, mono, now) == []
    older = {**quote, "quote_ts": "20261211100459"}
    assert radar._process_snapshots({CODE: older}, 125., now) == []
    assert len(radar._history[CODE]) == 1


def test_market_flow_fails_over_to_sina_when_eastmoney_stale_or_down(monkeypatch):
    class LiveClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 10, 2, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", LiveClock)
    monkeypatch.setattr(sync, "_MFLOW_CACHE", {})
    monkeypatch.setattr(sync, "_MFLOW_SHARED_MEM", {"mflow_ts": 0., "mflow": None, "br_ts": 0., "breadth": None})
    monkeypatch.setattr(sync, "_MFLOW_PERSIST_TS", {})
    monkeypatch.setattr(sync, "_mflow_load_persisted", lambda *a: (None, None))
    monkeypatch.setattr(sync, "_mflow_save_persisted", lambda *a, **k: None)
    monkeypatch.setattr(sync, "_local_latest_breadth", lambda: None)
    monkeypatch.setattr(sync, "_fetch_tencent_live_breadth", lambda td, live: {"up": 3100, "down": 1900, "flat": 120, "trade_date": td, "quote_status": "live", "source": "tencent"})
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda codes, **k: {"sh.000001": snap(quote_ts="20261211100145")})
    stale_epoch = int(datetime(2026, 12, 10, 15, tzinfo=sync._CHINA_TZ).timestamp())

    def provider(url, params, *a, **k):
        if "eastmoney.com" in url and "clist" in url:
            return {"data": {"total": 1, "diff": [{"f12": "BK1033", "f14": "旧电池", "f3": 1.0, "f62": 1e8, "f124": stale_epoch}]}}
        if "sina.com.cn" in url and "ssl_bkzj_bk" in url:
            if params.get("asc") == 0:
                return [{"category": "new_dzxx", "name": "电子信息", "avg_changeratio": "0.0234", "netamount": "12372000000", "ratioamount": "0.1704", "ts_symbol": "sz300302", "ts_name": "同有科技", "ts_changeratio": "0.1973"}]
            return [{"category": "new_jrhy", "name": "金融行业", "avg_changeratio": "-0.0115", "netamount": "-1502000000", "ratioamount": "-0.0921", "ts_symbol": "sh600109", "ts_name": "国金证券", "ts_changeratio": "0.0063"}]
        if "sina.com.cn" in url and "ssl_bkzj_ssggzj" in url:
            return [
                {"symbol": "sz000938", "name": "紫光股份", "trade": "27.90", "changeratio": "0.1002", "turnover": "485.52", "netamount": "1848000000", "ratioamount": "0.4864", "r0_net": "1583000000"},
                {"symbol": "sh511360", "name": "短融ETF", "trade": "114.3", "changeratio": "0.0001", "turnover": "2359", "netamount": "-6114000000", "ratioamount": "-0.294", "r0_net": "-6115000000"},
            ]
        return {"data": {}}

    monkeypatch.setattr(sync, "_https_json", provider)
    res = sync.fetch_market_flow(board="industry", force=True)
    assert res["source"] == "sina" and res["trade_date"] == DAY
    assert res["sectors_verified"] is True and res["is_live"] is True and res["stale"] is False
    assert res["inflow"][0]["name"] == "电子信息" and res["inflow"][0]["net_yi"] == 123.72
    assert res["inflow"][0]["pct_chg"] == 2.34 and res["inflow"][0]["leader_code"] == "sz.300302"
    assert res["breadth"]["up"] == 3100 and res["breadth"]["trade_date"] == DAY

    # 个股榜必须过滤 ETF（如 sh511360），换手率由基点正确换算为百分比
    res_stk = sync.fetch_market_flow(board="stock", force=True)
    assert res_stk["source"] == "sina" and len(res_stk["inflow"]) == 1
    assert res_stk["inflow"][0]["code"] == "sz.000938" and res_stk["inflow"][0]["turn"] == 4.86 and res_stk["inflow"][0]["super_yi"] == 15.83
