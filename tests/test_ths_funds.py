"""Tests for THS stock realFunds (tiers + sector peers) integration and caching."""

import sync


THS_FUNDS_FETCHER = sync._fetch_ths_stock_funds


def test_fetch_ths_stock_funds_parses_tiers_and_peers_with_cache(monkeypatch):
    with sync._THS_FUNDS_LOCK:
        sync._THS_FUNDS_CACHE.clear()
    sync._news_fb_reset_state()
    calls = []
    sample = {
        "title": {"zlr": 8015.89, "zlc": 7395.67, "je": "620.22"},
        "flash": [
            {"name": "大单流入", "sr": "1644.73"},
            {"name": "大单流出", "sr": "1364.77"},
            {"name": "中单流入", "sr": "2459.31"},
            {"name": "中单流出", "sr": "2411.14"},
            {"name": "小单流入", "sr": "3911.85"},
            {"name": "小单流出", "sr": "3619.76"},
        ],
        "field": {
            "hyname": "基础化工",
            "hyje": "14252.08",
            "hyzdf": [
                {"stockcode": "002522", "stockname": "浙江众成", "je": "-5530.39", "zdf": "9.98"},
                {"stockcode": 600135, "stockname": "乐凯胶片", "je": "4460.14", "zdf": "10.02"},
            ],
        },
    }

    class _Resp:
        status_code = 200
        text = "ok"

        def json(self):
            return sample

    class _Sess:
        def get(self, url, **kw):
            calls.append(url)
            return _Resp()

    monkeypatch.setattr(sync, "_http_session", lambda: _Sess())
    res = THS_FUNDS_FETCHER("002361")
    assert res is not None
    assert res["total_in"] == 8015.89 and res["net_wan"] == 620.22
    assert res["tiers"]["big_in"] == 1644.73 and res["tiers"]["retail_out"] == 3619.76
    assert res["sector_name"] == "基础化工" and res["sector_net_wan"] == 14252.08
    assert res["peers"][0] == {"code": "sz.002522", "name": "浙江众成", "net_wan": -5530.39, "pctChg": 9.98}
    assert res["peers"][1]["code"] == "sh.600135"
    assert len(calls) == 1

    # Second call within 60s hits memory cache
    assert THS_FUNDS_FETCHER("002361") is res and len(calls) == 1
    assert THS_FUNDS_FETCHER("bad") is None