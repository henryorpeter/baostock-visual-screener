"""Tests for HiThink (同花顺 Financial-API) adapter, quota circuit breaker, secret redaction, and fallback routing."""

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import json

import pytest

import db
import hithink
import sync
import system_ops
import web_server

_BJ = timezone(timedelta(hours=8))


class _FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.content = json.dumps(payload).encode("utf-8")

    def json(self):
        return self._payload


@pytest.fixture
def isolated_ht_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "ht_test.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    monkeypatch.delenv("HITHINK_FINANCE_API_KEY", raising=False)
    db._invalidate_status_cache()
    db._init_cache()
    hithink.reset_breakers()
    yield tmp_path
    hithink.reset_breakers()
    db._invalidate_status_cache()


def test_quota_daily_limited_and_rate_limited_breakers(isolated_ht_db, monkeypatch):
    # Unconfigured by default -> 0 HTTP calls
    assert hithink.is_available() is False
    assert hithink.status_summary()["state"] == "unconfigured"

    hithink.save_config(api_key="ht_live_secret_987654", enabled=True)
    st = hithink.status_summary()
    assert st["configured"] is True and st["state"] == "ok"
    assert "987654" not in st["masked_key"] and st["masked_key"].endswith("7654")

    calls = []

    class _RateSess:
        def get(self, url, **kw):
            calls.append((url, kw.get("headers", {}).get("X-api-key")))
            return _FakeResp({"code": 4001, "message": "rate_limited", "data": None}, status_code=429)

    monkeypatch.setattr(hithink, "_session", lambda: _RateSess())
    assert hithink.request_json("/api/a-share-index/prices/snapshot", {"thscodes": "000001.SH"}) is None
    assert hithink.status_summary()["state"] == "rate_limited"
    assert hithink.is_available() is False
    assert len(calls) == 1
    # During cooldown, subsequent calls skip HTTP immediately
    assert hithink.request_json("/api/a-share-index/prices/snapshot", {"thscodes": "000001.SH"}) is None
    assert len(calls) == 1

    # Reset and trigger daily_limited -> blocked for rest of Beijing day
    hithink.reset_breakers()

    class _DailySess:
        def get(self, url, **kw):
            calls.append((url, "daily"))
            return _FakeResp({"code": 4001, "message": "daily_limited", "data": None}, status_code=429)

    monkeypatch.setattr(hithink, "_session", lambda: _DailySess())
    assert hithink.request_json("/api/a-share/special-data/hot-stock-list", {"limit": 10}) is None
    st_daily = hithink.status_summary()
    assert st_daily["state"] == "daily_limited"
    assert st_daily["quota_reset_at"].endswith("00:00:00")
    assert hithink.is_available() is False
    n_after = len(calls)
    assert hithink.request_json("/api/a-share/special-data/hot-stock-list", {"limit": 10}) is None
    assert len(calls) == n_after

    # Saving config resets breakers immediately
    hithink.save_config(api_key="ht_live_newkey_112233", enabled=True)
    assert hithink.is_available() is True
    assert hithink.status_summary()["state"] == "ok"


def test_hithink_secret_stripped_from_backup(isolated_ht_db):
    hithink.save_config(api_key="ht_super_secret_token_9999", enabled=True)
    clean_bak = system_ops.export_user_backup(include_secrets=False)
    assert "ht_super_secret_token_9999" not in json.dumps(clean_bak)
    full_bak = system_ops.export_user_backup(include_secrets=True)
    assert "ht_super_secret_token_9999" in json.dumps(full_bak)


def test_index_and_kline_primary_then_fallback_on_daily_limit(isolated_ht_db, monkeypatch):
    hithink.save_config(api_key="ht_key_test_1234", enabled=True)
    with sync._INDEX_LOCK:
        sync._INDEX_CACHE.clear()
        sync._INDEX_OFFLINE_UNTIL = 0.0
    with sync._KLINE_EXT_LOCK:
        sync._KLINE_EXT_CACHE.clear()
        sync._KLINE_EXT_OFFLINE_UNTIL = 0.0

    now_ms = int(datetime.now(_BJ).timestamp() * 1000)
    bar1_ms = hithink.day_to_shanghai_ms("2026-12-23")
    bar2_ms = hithink.day_to_shanghai_ms("2026-12-24")
    mode = {"quota_out": False}

    class _FakeSess:
        def get(self, url, params=None, headers=None, timeout=6.0):
            if mode["quota_out"]:
                return _FakeResp({"code": 4001, "message": "daily_limited", "data": None}, status_code=429)
            if url.endswith("/api/a-share-index/prices/snapshot"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "timestamp": now_ms, "total": 1,
                        "item": [{
                            "thscode": "000001.SH", "ticker": "000001",
                            "last_price": 3583.72, "prev_price": 3578.63,
                            "open_price": 3579.0, "high_price": 3590.0, "low_price": 3570.0,
                            "price_change": 5.09, "price_change_ratio_pct": 0.14,
                            "volume": 321000000, "turnover": 420000000000,
                        }],
                    },
                })
            if url.endswith("/api/a-share/prices/historical-batch"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "interval": "1d", "adjust": "forward",
                        "item": [{
                            "thscode": "600519.SH", "timestamp": bar2_ms,
                            "item": [
                                {"date_ms": bar1_ms, "open_price": 1500.0, "high_price": 1520.0, "low_price": 1490.0, "close_price": 1510.0, "volume": 100000.0, "turnover": 151000000.0},
                                {"date_ms": bar2_ms, "open_price": 1512.0, "high_price": 1530.0, "low_price": 1505.0, "close_price": 1525.0, "volume": 120000.0, "turnover": 183000000.0},
                            ],
                        }],
                    },
                })
            return _FakeResp({"code": 0, "message": "success", "data": {"item": []}})

    monkeypatch.setattr(hithink, "_session", lambda: _FakeSess())

    # 1. Index quote comes from HiThink primary
    idx = sync.fetch_index_quote("sh.000001")
    assert idx is not None and idx["price"] == 3583.72 and idx["amount_yi"] == 4200.0

    # 2. K-line history comes from HiThink primary with exact share volume
    df = sync.fetch_kline_history("sh.600519", interval="日线", end_str="2026-12-24")
    assert df is not None and len(df) == 2
    assert df["volume"].tolist() == [100000.0, 120000.0]

    # 3. Exhaust daily quota -> falls back cleanly to Tencent for K-line
    mode["quota_out"] = True
    with sync._KLINE_EXT_LOCK:
        sync._KLINE_EXT_CACHE.clear()
    tx_called = {"n": 0}

    def fake_ifzq(path, params, **kw):
        tx_called["n"] += 1
        return {"data": {"sh600519": {"qfqday": [["2026-12-24", "1512", "1525", "1530", "1505", "1200"]]}}}

    monkeypatch.setattr(sync, "_ifzq_json", fake_ifzq)
    df_fb = sync.fetch_kline_history("sh.600519", interval="日线", end_str="2026-12-24")
    assert df_fb is not None and len(df_fb) == 1 and tx_called["n"] == 1
    assert hithink.status_summary()["state"] == "daily_limited"


def test_hot_sentiment_auction_and_zt_fallback(isolated_ht_db, monkeypatch):
    hithink.save_config(api_key="ht_key_test_5678", enabled=True)
    today = datetime.now(_BJ).date().isoformat()
    now_ms = int(datetime.now(_BJ).timestamp() * 1000)

    class _FakeSess:
        def get(self, url, params=None, headers=None, timeout=6.0):
            if url.endswith("/api/a-share/special-data/hot-stock-list"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "timestamp": now_ms,
                        "item": [{"thscode": "603822.SH", "ticker": "603822", "name": "嘉澳环保", "rank": 1, "heat": "1941909", "rank_change": 7, "rank_trend": "up"}],
                    },
                })
            if url.endswith("/api/a-share/special-data/limit-break-pool"):
                return _FakeResp({"code": 0, "message": "success", "data": {"timestamp": now_ms, "pagination": {"total": 14, "pages": 1, "size": 1, "page": 1}, "item": []}})
            if url.endswith("/api/a-share/special-data/limit-down-pool"):
                return _FakeResp({"code": 0, "message": "success", "data": {"timestamp": now_ms, "pagination": {"total": 5, "pages": 1, "size": 1, "page": 1}, "item": []}})
            if url.endswith("/api/a-share/auction/snapshot"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "timestamp": now_ms, "auction_phase": "final", "data_status": "ready", "total": 2,
                        "item": [
                            {"thscode": "600519.SH", "open_price": 1421.0, "pre_close_price": 1416.04, "auction_amount": 17904600.0},
                            # Mismatched open_price -> must be rejected!
                            {"thscode": "000001.SZ", "open_price": 12.99, "pre_close_price": 11.00, "auction_amount": 9999999.0},
                        ],
                    },
                })
            if url.endswith("/api/a-share/special-data/limit-up-pool"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "timestamp": now_ms,
                        "pagination": {"total": 1, "pages": 1, "size": 200, "page": 1},
                        "item": [{
                            "thscode": "603986.SH", "ticker": "603986", "name": "兆易创新",
                            "is_st": False, "is_new": False, "last_price": 118.23,
                            "price_change_ratio_pct": 10.0, "limit_up_time": "09:34",
                            "limit_up_reason": "存储芯片+国产替代", "continue_day_cnt": 2,
                            "seal_money": 123456789.12,
                        }],
                    },
                })
            return _FakeResp({"code": 0, "message": "success", "data": {}})

    monkeypatch.setattr(hithink, "_session", lambda: _FakeSess())

    # 1. Hot list primary
    hot = sync._fetch_ths_hot(limit=10)
    assert len(hot) == 1 and hot[0]["code"] == "sh.603822" and hot[0]["rank_chg"] == 7

    # 2. Sentiment pools primary
    with sync._LEADERS_LOCK:
        sync._SENTIMENT_POOL_CACHE.clear()
        sync._ZT_DAY_CACHE.clear()
    sent = sync._fetch_sentiment_pools("20261224", "20261225", force=True)
    assert sent == {"zb_count": 14, "dt_count": 5}

    # 3. Auction batch verifies open & pre_close exact match
    auc = hithink.fetch_auction_amounts_batch(
        [("sh.600519", 1421.0, 1416.04), ("sz.000001", 11.20, 11.00)],
        today,
    )
    assert auc == {"sh.600519": 17904600.0}

    # 4. Limit-up pool fallback when EastMoney fails (never fabricates open_times)
    monkeypatch.setattr(sync, "_urllib_json", lambda *a, **k: (_ for _ in ()).throw(OSError("em blocked")))
    zt_rows = sync._fetch_zt_pool_day("20261224", "20261225", force=True)
    assert zt_rows and len(zt_rows) == 1
    parsed = sync._parse_zt_row(zt_rows[0], set(), {})
    assert parsed["code"] == "sh.603986" and parsed["lbc"] == 2 and parsed["open_times"] is None and parsed["first_seal"] == "09:34:00"


def test_abnormal_monitor_list_parsing_and_quota_degrade(isolated_ht_db, monkeypatch):
    # Unconfigured -> graceful unavailable response
    unconf = hithink.fetch_abnormal_monitor_list("current")
    assert unconf["available"] is False and unconf["items"] == []

    hithink.save_config(api_key="ht_abn_key_1234", enabled=True)
    s_ms = hithink.day_to_shanghai_ms("2026-12-25")
    e_ms = hithink.day_to_shanghai_ms("2027-01-08")

    class _AbnSess:
        def get(self, url, params=None, headers=None, timeout=6.0):
            if url.endswith("/api/a-share/special-data/anomaly-analysis-stock"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "item": [{
                            "thscode": "000926.SZ", "stock_name": "福星股份", "tag_name": "跌停",
                            "keyword_list": ["面值退市风险", "房地产板块下跌"],
                            "analysis_content": "1、连续跌幅偏离超50%。\n\n（免责声明：仅供参考）",
                        }],
                    },
                })
            return _FakeResp({
                "code": 0, "message": "success",
                "data": {
                    "item": [
                        {"thscode": "000926.SZ", "name": "福星股份", "start_date_ms": s_ms, "end_date_ms": e_ms, "monitor_type": 1, "monitor_label": "严重异动"},
                        {"thscode": "920575.BJ", "name": "*ST康乐", "start_date_ms": s_ms, "end_date_ms": None, "monitor_type": 3, "monitor_label": "重点监控"},
                    ],
                    "pagination": {"page": 1, "size": 30, "total": 2, "has_next": False},
                },
            })

    monkeypatch.setattr(hithink, "_session", lambda: _AbnSess())
    res = hithink.fetch_abnormal_monitor_list("current", page=1, size=30, force=True)
    assert res["available"] is True and res["pagination"]["total"] == 2
    assert res["items"][0]["code"] == "sz.000926" and res["items"][0]["is_severe"] is True and res["items"][0]["start_date"] == "2026-12-25" and res["items"][0]["end_date"] == "2027-01-08"
    assert res["items"][0]["anomaly_tag"] == "跌停" and res["items"][0]["anomaly_keywords"] == ["面值退市风险", "房地产板块下跌"]
    assert res["items"][0]["anomaly_content"] == "1、连续跌幅偏离超50%。"
    assert res["items"][1]["code"] == "bj.920575" and res["items"][1]["is_severe"] is False and res["items"][1]["end_date"] == ""


def test_abnormal_primary_falls_back_to_hithink_when_eastmoney_down(isolated_ht_db, monkeypatch):
    from decimal import Decimal
    import abnormal

    hithink.save_config(api_key="ht_abn_fb_1234", enabled=True)
    abnormal._primary.cache_clear()
    abnormal._eastmoney.cache_clear()

    d1 = hithink.day_to_shanghai_ms("2026-12-23")
    d2 = hithink.day_to_shanghai_ms("2026-12-24")

    class _HtBarSess:
        def get(self, url, params=None, headers=None, timeout=6.0):
            if url.endswith("/api/a-share-index/prices/historical"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {"item": [
                        {"date_ms": d1, "open_price": 1000.0, "high_price": 1010.0, "low_price": 995.0, "close_price": 1005.0, "volume": 1000},
                        {"date_ms": d2, "open_price": 1006.0, "high_price": 1020.0, "low_price": 1002.0, "close_price": 1015.0, "volume": 1200},
                    ]},
                })
            # Stock: dividend split on d2 (raw 20 -> 10, qfq 10 -> 10, so ex-rights preclose = 10.00)
            is_qfq = (params or {}).get("adjust") == "forward"
            return _FakeResp({
                "code": 0, "message": "success",
                "data": {"item": [
                    {"date_ms": d1, "open_price": 10.0 if is_qfq else 20.0, "high_price": 10.0 if is_qfq else 20.0, "low_price": 10.0 if is_qfq else 20.0, "close_price": 10.0 if is_qfq else 20.0, "volume": 1000},
                    {"date_ms": d2, "open_price": 10.0, "high_price": 11.0, "low_price": 10.0, "close_price": 11.0, "volume": 2000},
                ]},
            })

    monkeypatch.setattr(hithink, "_session", lambda: _HtBarSess())
    monkeypatch.setattr(abnormal, "_eastmoney", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("push2his blocked")))
    monkeypatch.setattr(abnormal, "_ths", lambda code, bucket: {"name": "测试股", "total": 500, "start": "20200101", "closes": {}})
    monkeypatch.setattr(abnormal, "_sina", lambda *a, **k: pytest.fail("should use hithink before sina"))

    stk = abnormal._primary("sh.600001", "b1")
    assert stk["name"] == "测试股" and len(stk["rows"]) == 1
    assert stk["rows"][0]["close"] == Decimal("11") and stk["rows"][0]["preclose"] == Decimal("10.00")

    idx = abnormal._primary("sh.000688", "b1")
    assert len(idx["rows"]) == 1 and idx["rows"][0]["close"] == Decimal("1015") and idx["rows"][0]["preclose"] == Decimal("1005")
    abnormal._primary.cache_clear()


def test_news_topics_flash_article_sanitization_and_notice(isolated_ht_db, monkeypatch):
    # Unconfigured -> graceful unavailable
    assert hithink.fetch_news_topics()["available"] is False
    assert hithink.fetch_news_flash()["available"] is False

    hithink.save_config(api_key="ht_news_key_1234", enabled=True)
    ts_ms = hithink.day_to_shanghai_ms("2026-12-25")

    class _NewsSess:
        def get(self, url, params=None, headers=None, timeout=6.0):
            if url.endswith("/api/news/topic/hot-list"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "items": [{
                            "id": "5805", "title": "稳市发声专题",
                            "cover": "https://u.thsi.cn/a.jpg",
                            "url": "https://news.10jqka.com.cn/deep-topic/topic/dt_1",
                            "propagation_chain": "稳市发声->风险偏好修复->权益资金回流",
                            "important_flag": 1, "pinned_flag": 1, "pin_label": "重磅",
                            "source_created_at": "2026-12-25 13:50:00",
                            "source_updated_at": "2026-12-25 13:51:00",
                        }],
                        "next_cursor": "cur_2", "has_more": True,
                    },
                })
            if url.endswith("/api/news/flash/list"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "items": [{
                            "id": "99", "seq": "683276333", "title": "快讯标题",
                            "encoded_url": "https://news.10jqka.com.cn/20261225/b80751499626451186c.shtml",
                            "summary": "快讯摘要", "tags": [{"id": 21103, "name": "A股"}],
                            "create_time_ms": ts_ms,
                        }],
                    },
                })
            if url.endswith("/api/news/article/detail"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "encoded_seq": "b80751499626451186c", "title": "快讯标题",
                        "content": '<p>第一段<a data-code="600519" href="javascript:alert(1)">贵州茅台</a>利好</p><script>alert(1)</script><p>第二段</p>',
                        "source": "同花顺7x24快讯", "publish_time_ms": ts_ms, "is_kuaixun": True,
                    },
                })
            if url.endswith("/api/news/notice/detail"):
                return _FakeResp({
                    "code": 0, "message": "success",
                    "data": {
                        "seq": "60233885", "title": "三季报", "report_period": "2026Q3",
                        "summary": {"notice_type": "定期报告", "items": [{"title": "营收增长", "content": "同比增长20%"}]},
                        "monthly_report_interpretation": None,
                    },
                })
            return _FakeResp({"code": 0, "message": "success", "data": {"items": []}})

    monkeypatch.setattr(hithink, "_session", lambda: _NewsSess())

    topics = hithink.fetch_news_topics(force=True)
    assert topics["available"] is True and topics["has_more"] is True
    assert topics["items"][0]["chain_steps"] == ["稳市发声", "风险偏好修复", "权益资金回流"]

    flash = hithink.fetch_news_flash(tag_id=21103, force=True)
    assert flash["available"] is True and flash["items"][0]["encoded_seq"] == "b80751499626451186c"

    art = hithink.fetch_news_article("b80751499626451186c")
    assert art["available"] is True
    assert art["item"]["paragraphs"] == ["第一段贵州茅台利好", "第二段"]
    assert "alert(1)" not in " ".join(art["item"]["paragraphs"])
    assert art["item"]["mentions"] == [{"symbol": "600519", "name": "贵州茅台"}]

    nd = hithink.fetch_notice_detail("60233885")
    assert nd["available"] is True and nd["item"]["summary_items"][0]["title"] == "营收增长"


def test_fetch_ipo_calendar_list_merges_markets_and_caches(isolated_ht_db, monkeypatch):
    assert hithink.fetch_ipo_calendar_list()["available"] is False

    hithink.save_config(api_key="ht_ipo_key_5678", enabled=True)
    calls = []

    class _IpoSess:
        def get(self, url, params=None, headers=None, timeout=6.0):
            calls.append((params.get("market"), params.get("status")))
            m, st = params.get("market"), params.get("status")
            if (m, st) == ("bj", "subscribable"):
                items = [{"thscode": "920313.BJ", "ticker": "920313", "name": "九目化学", "subscription_code": "920313", "subscription_date": "2026-12-29", "listing_date": None, "issue_price": 7.34}]
            elif (m, st) == ("sh_sz", "upcoming"):
                items = [
                    {"thscode": "301685.SZ", "ticker": "301685", "name": "朗高科技", "subscription_code": "301685", "subscription_date": "2026-12-31", "listing_date": None, "issue_price": None},
                    {"thscode": "603295.SH", "ticker": "603295", "name": "保伦股份", "subscription_code": "732295", "subscription_date": "2026-12-30", "listing_date": None, "issue_price": 16.87},
                ]
            elif (m, st) == ("sh_sz", "awaiting_listing"):
                items = [{"thscode": "688999.SH", "ticker": "688999", "name": "科创样本", "subscription_code": "787999", "subscription_date": "2026-12-22", "listing_date": "2026-12-31", "issue_price": 22.5}]
            else:
                items = []
            return _FakeResp({"code": 0, "message": "success", "data": {"market": m, "status": st, "item": items}})

    monkeypatch.setattr(hithink, "_session", lambda: _IpoSess())
    res = hithink.fetch_ipo_calendar_list()
    assert res["available"] is True
    assert len(calls) == 6
    data = res["data"]
    assert data["counts"] == {"subscribable": 1, "upcoming": 2, "awaiting_listing": 1, "total": 4}
    assert [it["ticker"] for it in data["items"]] == ["920313", "603295", "301685", "688999"]
    assert [it["board"] for it in data["items"]] == ["北交所", "沪主板", "创业板", "科创板"]
    assert data["items"][1]["subscription_code"] == "732295"
    assert data["items"][2]["issue_price"] is None

    # Second call hits 10-minute cache
    res2 = hithink.fetch_ipo_calendar_list()
    assert res2 is res and len(calls) == 6
    # force=True bypasses cache
    res3 = hithink.fetch_ipo_calendar_list(force=True)
    assert res3["available"] is True and len(calls) == 12
