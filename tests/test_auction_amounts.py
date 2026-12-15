"""Auction recovery accepts only dated executions before continuous trading."""
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import json
import shutil
from types import SimpleNamespace
import uuid

import pandas as pd
import pytest

import db
import sync


CODE = "sh.600001"
DAY = "2026-12-11"
AMOUNT = 21000010.5  # Odd-lot shares must survive; rounded hands would lose 10.5 yuan.


@pytest.fixture
def auction_env(monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(sync, "_AUCTION_AMOUNT_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_AUCTION_TRENDS_OFFLINE_UNTIL", 0.)
    monkeypatch.setattr(sync, "_AUCTION_TRENDS_FAIL_STREAK", 0)
    return Clock


def payload():
    return {"data": {"code": "600001", "market": 1, "preClose": 10.,
        "time": datetime(2026, 12, 11, 15, 0, tzinfo=sync._CHINA_TZ).timestamp(),
        "trends": [
            f"{DAY} 09:25,10.4,10.4,10.4,10.4,0,0,10",
            f"{DAY} 09:26,10.5,10.5,10.5,10.5,20000,{AMOUNT},10.5",
            f"{DAY} 09:27,10.5,10.5,10.5,10.5,0,0,10.5",
            f"{DAY} 09:30,10.5,10.5,10.5,10.5,40000,42000000,10.5",
        ]}}


def test_dated_preopen_amount_keeps_source_money_and_is_cached(auction_env, monkeypatch):
    calls = []
    def source(url, params, referer, **kwargs):
        calls.append(params)
        return payload()
    monkeypatch.setattr(sync, "_https_json", source)
    for _ in range(2):
        assert sync.fetch_auction_amount(CODE, DAY, 10.5, 10.) == AMOUNT
    assert len(calls) == 1 and calls[0]["iscr"] == calls[0]["iscca"] == 1


@pytest.mark.parametrize("case", ["wrong_day", "no_date", "wrong_meta_date", "future_meta", "wrong_code",
    "wrong_market", "wrong_previous", "previous_one_cent", "nan_previous", "wrong_open", "open_one_cent", "nan_amount", "negative_volume",
    "wrong_volume_units", "only_0930", "multiple_executions", "duplicate_point"])
def test_unverified_auction_observations_are_rejected(auction_env, monkeypatch, case):
    data = payload()
    node = data["data"]
    if case == "wrong_day":
        node["trends"][1] = node["trends"][1].replace(DAY, "2026-12-10")
    elif case == "no_date":
        node["trends"][1] = node["trends"][1].replace(DAY + " ", "")
    elif case == "wrong_meta_date":
        node["time"] -= 86400
    elif case == "future_meta":
        node["time"] = auction_env.current.timestamp() + 1
    elif case == "wrong_code":
        node["code"] = "600002"
    elif case == "wrong_market":
        node["market"] = 0
    elif case == "wrong_previous":
        node["preClose"] = 5.
    elif case == "previous_one_cent":
        node["preClose"] = 10.01
    elif case == "nan_previous":
        node["preClose"] = float("nan")
    elif case == "wrong_open":
        node["trends"][1] = node["trends"][1].replace("10.5", "10.4")
    elif case == "open_one_cent":
        node["trends"][1] = node["trends"][1].replace("10.5", "10.51")
    elif case == "nan_amount":
        node["trends"][1] = node["trends"][1].replace(str(AMOUNT), "nan")
    elif case == "negative_volume":
        node["trends"][1] = node["trends"][1].replace(",20000,", ",-20000,")
    elif case == "wrong_volume_units":
        node["trends"][1] = node["trends"][1].replace(",20000,", ",2000000,")
    elif case == "only_0930":
        node["trends"] = [node["trends"][-1]]
    elif case == "multiple_executions":
        node["trends"][2] = node["trends"][1].replace("09:26", "09:27")
    else:
        node["trends"].insert(2, node["trends"][1])
    monkeypatch.setattr(sync, "_https_json", lambda *a, **k: data)
    assert sync.fetch_auction_amount(CODE, DAY, 10.5, 10.) is None


def test_live_recovery_never_accepts_future_preopen_bucket(auction_env, monkeypatch):
    auction_env.current = datetime(2026, 12, 11, 9, 26, 5, tzinfo=sync._CHINA_TZ)
    data = payload()
    data["data"]["time"] = auction_env.current.timestamp()
    data["data"]["trends"][1] = data["data"]["trends"][1].replace("09:26", "09:27")
    data["data"]["trends"].pop(2)
    monkeypatch.setattr(sync, "_https_json", lambda *a, **k: data)
    assert sync.fetch_auction_amount(CODE, DAY, 10.5, 10.) is None


def test_failed_source_has_per_code_and_global_cooldown(auction_env, monkeypatch):
    calls = []
    def unavailable(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("source unavailable")
    monkeypatch.setattr(sync, "_https_json", unavailable)
    for code in (CODE, CODE, "sh.600002", "sh.600003", "sh.600004"):
        assert sync.fetch_auction_amount(code, DAY, 10.5, 10.) is None
    assert len(calls) == 3


@pytest.mark.parametrize("mode", ["trends_after", "trends_live", "raw_after", "raw_wrong_open", "raw_wrong_previous", "qq_after"])
def test_scan_recovers_only_prefiltered_candidates_and_records_provenance(auction_env, monkeypatch, mode):
    folder = Path(__file__).resolve().parents[1] / ".pytest_tmp" / uuid.uuid4().hex
    folder.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", folder / "auction.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    try:
        db._cache_write(pd.DataFrame([{"date": "2026-12-10", "code": CODE, "open": 10.1,
            "high": 10.2, "low": 9.8, "close": 10., "volume": 1e7, "amount": 1e8,
            "turn": 1., "turn_source": "test", "pctChg": -1., "isST": "0"}]))
        db.cache_universe_save(pd.DataFrame([{"code": CODE, "code_name": "测试股"}]))
        live = mode == "trends_live"
        if live:
            auction_env.current = datetime(2026, 12, 11, 9, 28, tzinfo=sync._CHINA_TZ)
        if mode.startswith("raw_"):
            db.auction_observations_save(DAY, [{"code": CODE,
                "open": 10.51 if mode == "raw_wrong_open" else 10.5,
                "prev_close": 10.01 if mode == "raw_wrong_previous" else 10.,
                "amount": AMOUNT, "quote_ts": "20261211092600"}])
        snap = {"date": DAY, "quote_ts": "20261211092500" if live else "20261211150000",
            "name": "测试股", "open": 10.5, "close": 10.5, "prev_close": 10., "pctChg": 5.,
            "amount": 99e6, "limit_up": 11.}
        monkeypatch.setattr(sync, "_AUCTION_CACHE", OrderedDict())
        monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
        monkeypatch.setattr(sync, "_live_history_day", lambda *a: "2026-12-10")
        monkeypatch.setattr(sync, "fetch_hot_ranks", lambda *a, **k: {})
        monkeypatch.setattr(sync, "fetch_stock_profile", lambda *a, **k: {})
        data = payload()
        data["data"]["time"] = auction_env.current.timestamp()
        def source(*args, **kwargs):
            if mode == "raw_after":
                pytest.fail("a frozen raw observation must avoid upstream recovery requests")
            return deepcopy(data)
        monkeypatch.setattr(sync, "_https_json", source)
        if mode == "qq_after":
            monkeypatch.setattr(sync, "_https_json", lambda *a, **k: {})
            install_tencent_trade_source(monkeypatch)
        result = sync.scan_call_auction(force=True)
        assert result["auction_candidates"] == result["auction_verified"] == 1
        assert result["auction_missing"] == 0 and not result["source_missing"]
        expected_source = "snapshot_0925" if mode == "raw_after" else "trades_0925" if mode == "qq_after" else "trends_0925"
        assert result["auction_source"] == expected_source
        assert result["items"][0]["auc_amt_wan"] * 10000 == AMOUNT
        with db.connect() as conn:
            saved = conn.execute("SELECT source,close_px,close_ts FROM auction_log WHERE code=?", (CODE,)).fetchone()
            assert saved == (expected_source, None if live else 10.5, None if live else snap["quote_ts"])
    finally:
        db._invalidate_status_cache()
        shutil.rmtree(folder, ignore_errors=True)


def tencent_trade_payloads():
    return [
        'v_detail_time_sh600001=[20261211,"09:25:01~09:30:03|09:30:06~09:35:00"]',
        'v_detail_data_sh600001=' + json.dumps([0,
            f"0/09:25:01/10.5/0.2/20000/{AMOUNT}/B|1/09:30:00/10.6/0.1/100/106000/B|2/09:30:03/10.6/0/200/212000/B"]),
        'v_detail_time_sh600001=[20261211,"09:25:01~09:30:03|09:30:06~09:36:00"]',
    ]


def install_tencent_trade_source(monkeypatch, responses=None, symbol="sh600001"):
    responses = responses if responses is not None else tencent_trade_payloads()
    calls = []
    def get(url, params, **kwargs):
        assert url == "https://stock.gtimg.cn/data/index.php"
        assert params["c"] == symbol and params["appn"] == "detail"
        calls.append(params["action"])
        if params["action"] == "data":
            assert params["p"] == 0
        return SimpleNamespace(text=responses[len(calls) - 1], raise_for_status=lambda: None)
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=get))
    return calls


def test_tencent_native_money_uses_dated_stable_page_and_success_cache(auction_env, monkeypatch):
    calls = install_tencent_trade_source(monkeypatch)
    for _ in range(2):
        assert sync.fetch_tencent_auction_amount(CODE, DAY, 10.5, 10.) == AMOUNT
    assert calls == ["timeline", "data", "timeline"]


def test_tencent_600126_auction_page_boundary_can_precede_first_publication_by_one_second(auction_env, monkeypatch):
    texts = [
        'v_detail_time_sh600126=[20261211,"09:25:00~09:30:04"]',
        'v_detail_data_sh600126=[0,"0/09:25:01/5.69/0.00/40948/23299412/S|1/09:30:02/5.65/-0.04/25249/14278664/S|2/09:30:04/5.66/0.01/20797/11753737/B"]',
        'v_detail_time_sh600126=[20261211,"09:25:00~09:30:04"]',
    ]
    install_tencent_trade_source(monkeypatch, texts, symbol="sh600126")
    assert sync.fetch_tencent_auction_amount("sh.600126", DAY, 5.69, 5.38) == 23299412.


@pytest.mark.parametrize("case", ["wrong_day", "no_day", "wrong_code", "wrong_data_code", "rollover",
    "moving_page", "wrong_first_bound", "wrong_last_bound", "wrong_page", "wrong_open", "wrong_units",
    "nan_amount", "zero_amount", "fractional_lots", "missing_first_index", "duplicate_auction",
    "only_continuous", "future_page", "javascript", "two_second_start_gap", "continuous_start_gap"])
def test_tencent_rejects_undated_unmatched_or_ambiguous_trades(auction_env, monkeypatch, case):
    texts = tencent_trade_payloads()
    if case == "wrong_day":
        texts = [x.replace("20261211", "20261210") for x in texts]
    elif case == "no_day":
        texts[0] = texts[0].replace("20261211", "null")
    elif case == "wrong_code":
        texts[0] = texts[0].replace("sh600001", "sh600002")
    elif case == "wrong_data_code":
        texts[1] = texts[1].replace("sh600001", "sh600002")
    elif case == "rollover":
        texts[2] = texts[2].replace("20261211", "20261214")
    elif case == "moving_page":
        texts[2] = texts[2].replace("09:30:03", "09:30:06")
    elif case == "wrong_first_bound":
        texts[0] = texts[0].replace("09:25:01", "09:25:00")
    elif case == "wrong_last_bound":
        texts[0] = texts[0].replace("09:30:03", "09:30:06")
    elif case == "two_second_start_gap":
        texts[0] = texts[0].replace("09:25:01", "09:25:00")
        texts[1] = texts[1].replace("09:25:01", "09:25:02")
        texts[2] = texts[2].replace("09:25:01", "09:25:00")
    elif case == "continuous_start_gap":
        texts[0] = texts[0].replace("09:25:01", "09:30:00")
        texts[1] = texts[1].replace("09:25:01", "09:30:01")
        texts[2] = texts[2].replace("09:25:01", "09:30:00")
    elif case == "wrong_page":
        texts[1] = texts[1].replace("=[0,", "=[1,")
    elif case == "wrong_open":
        texts[1] = texts[1].replace("/10.5/", "/10.51/")
    elif case == "wrong_units":
        texts[1] = texts[1].replace("/20000/", "/2000000/")
    elif case == "nan_amount":
        texts[1] = texts[1].replace(str(AMOUNT), "nan")
    elif case == "zero_amount":
        texts[1] = texts[1].replace(str(AMOUNT), "0")
    elif case == "fractional_lots":
        texts[1] = texts[1].replace("/20000/", "/20000.1/")
    elif case == "missing_first_index":
        texts[1] = texts[1].replace("0/09:25", "1/09:25")
    elif case == "duplicate_auction":
        texts[1] = texts[1].replace("1/09:30:00/10.6/0.1/100/106000", f"1/09:25:02/10.5/0/20000/{AMOUNT}")
    elif case == "only_continuous":
        texts = [x.replace("09:25:01", "09:30:00") for x in texts]
    elif case == "future_page":
        auction_env.current = datetime(2026, 12, 11, 9, 30, tzinfo=sync._CHINA_TZ)
    elif case == "javascript":
        texts[0] += ";__import__('os')"
    install_tencent_trade_source(monkeypatch, texts)
    assert sync.fetch_tencent_auction_amount(CODE, DAY, 10.5, 10.) is None


def test_tencent_failed_request_has_separate_cache(auction_env, monkeypatch):
    calls = []
    def unavailable(*a, **k):
        calls.append(1)
        raise sync.requests.ConnectionError("offline")
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=unavailable))
    for _ in range(2):
        assert sync.fetch_tencent_auction_amount(CODE, DAY, 10.5, 10.) is None
    assert len(calls) == 1
    monkeypatch.setattr(sync, "_https_json", lambda *a, **k: payload())
    assert sync.fetch_auction_amount(CODE, DAY, 10.5, 10.) == AMOUNT


def matched_snapshot(**changes):
    return {"date": DAY, "quote_ts": "20261211092600", "open": 10.5,
        "high": 10.5, "low": 10.5, "close": 10.5, "prev_close": 10., "amount": AMOUNT} | changes


def test_raw_freeze_covers_every_valid_stock_before_filters_or_top50(auction_env, monkeypatch):
    auction_env.current = datetime(2026, 12, 11, 9, 27, tzinfo=sync._CHINA_TZ)
    snapshots = {f"sh.{600000 + i:06d}": matched_snapshot() for i in range(70)}
    saved = []
    monkeypatch.setattr(db, "auction_observations_save", lambda day, items: saved.append((day, items)))
    result = sync.capture_auction_observations(snapshots)
    assert len(result) == len(saved[0][1]) == 70 and saved[0][0] == DAY
    assert saved[0][1][0]["amount"] == AMOUNT


@pytest.mark.parametrize("change", [{"date": "2026-12-10"}, {"quote_ts": ""},
    {"quote_ts": "20261211092701"}, {"quote_ts": "20261211092459"},
    {"quote_ts": "20261211093000"}, {"quote_ts": "20261210092600"},
    {"high": 10.51}, {"low": 10.49}, {"close": 10.49}, {"open": float("nan")},
    {"amount": 0.}, {"amount": float("inf")}, {"prev_close": -1.},
    {"volume": 20000}, {"volume": 0}, {"code": "sz.000002"}, {"is_delisted": True}])
def test_raw_freeze_rejects_stale_future_unmatched_or_invalid_snapshots(auction_env, monkeypatch, change):
    auction_env.current = datetime(2026, 12, 11, 9, 27, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(db, "auction_observations_save", lambda *a: pytest.fail("invalid observation cannot be persisted"))
    assert not sync.capture_auction_observations({CODE: matched_snapshot(**change)})


def test_raw_freeze_does_not_make_requests_outside_auction_window(auction_env, monkeypatch):
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: pytest.fail("no off-hours market scan"))
    assert not sync.capture_auction_observations()


def test_raw_freeze_rejects_a_same_window_quote_older_than_120_seconds(auction_env, monkeypatch):
    auction_env.current = datetime(2026, 12, 11, 9, 28, 1, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(db, "auction_observations_save", lambda *a: pytest.fail("stale quote cannot be frozen"))
    assert not sync.capture_auction_observations({CODE: matched_snapshot()})


def test_existing_background_loop_freezes_auction_even_when_daily_sync_disabled(auction_env, monkeypatch):
    auction_env.current = datetime(2026, 12, 11, 9, 27, tzinfo=sync._CHINA_TZ)
    manager = sync.AutoSyncManager()
    captured = []
    monkeypatch.setattr(manager, "should_run_today", lambda *a: (False, "已关闭"))
    monkeypatch.setattr(sync, "capture_auction_observations", lambda **kwargs: captured.append(kwargs["now"]))
    class EndLoop(BaseException):
        pass
    def sleep(seconds):
        if seconds == 30:
            raise EndLoop
    monkeypatch.setattr(sync.time, "sleep", sleep)
    with pytest.raises(EndLoop):
        manager._loop()
    assert captured == [auction_env.current]
