"""Notification-only checks: no account changes and no real messages sent."""
from html.parser import HTMLParser
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import paper_trader as pt


class CardParser(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.buttons, self.links = [], []
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "button":
            self.buttons.append(attrs)
        if tag == "a":
            self.links.append(attrs.get("href"))


@pytest.mark.parametrize("channel", ["pushplus", "serverchan", "wecom", "feishu"])
def test_notification_cards_and_provider_payloads(monkeypatch, channel):
    cfg = dict(pt.DEFAULT_CONFIG, notify_channel=channel, notify_token="unit-test")
    if channel == "wecom":
        cfg["notify_token"] = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=unit-test"
    elif channel == "feishu":
        cfg["notify_token"] = "https://open.feishu.cn/open-apis/bot/v2/hook/unit-test-1234"
        cfg["notify_secret"] = "sec-unit"
    buys = [dict(name="平安银行", code="sz.000001", price=10.25, shares=100, amount=1025,
                 fee=5.01, pos_pct=10.25, strategy="突破", sl=9.74, tp=11.28, reason="测试依据", score=95),
            dict(name="贵州茅台", code="sh.600519", price=1500.0, shares=100, amount=150000,
                 fee=39, pos_pct=15.0, strategy="共振", sl=1425.0, tp=None, reason="多策略", score=90)]
    sells = [dict(name="九阳股份", code="sz.002242", price=19.36, cost=17.63,
                  pnl=-162.09, pnl_pct=-9.17, reason="测试卖出", fee=5.02)]
    body = pt.PaperTradingManager._format_cycle_wechat_md(buys, sells, 200000, 1.62, 100000, 50, cfg,
                                                        "2026-12-11 10:30:00")
    for token in ("000001", "600519", "002242", "10.25", "1500.00", "19.36", "9.74", "11.28", "-162.09", "-9.17"):
        assert token in body
    assert "模拟盘" not in body
    probe = pt.format_notify_test(cfg, "2026-12-11 10:30:00")
    assert "不含实时价格，不产生交易" in probe and "模拟盘" not in probe
    if channel == "pushplus":
        assert [b["data-copy"] for b in CardParser(probe).buttons] == ["平安银行", "000001"]
    else:
        assert "同花顺行情" in probe and '<button' not in probe
    if channel == "pushplus":
        parsed = CardParser(body)
        assert [b["data-copy"] for b in parsed.buttons] == ["九阳股份", "002242", "平安银行", "000001", "贵州茅台", "600519"]
        assert parsed.links == [f"https://m.10jqka.com.cn/stockpage/hs_{code}/" for code in ("002242", "000001", "600519")]
        assert body.count('font-size:32px') == 3 and body.count('font-weight:800') == 3
        assert all("clipboard.writeText" in b["onclick"] and "execCommand" in b["onclick"] for b in parsed.buttons)
        assert "复制未成功" in body and 'aria-live="polite"' in body
    else:
        assert '<button' not in body and "onclick=" not in body
        assert "## 买入参考：**10.25 元**" in body and "长按名称或代码复制" in body
    sent = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"code": 200 if channel == "pushplus" else 0, "errcode": 0}

    def post(url, **kwargs):
        sent.append(kwargs)
        return Response()

    class FakeSess:
        def post(self, url, **kwargs):
            sent.append(kwargs)
            return Response()

    monkeypatch.setattr(pt.requests, "post", post)
    monkeypatch.setattr(pt.sync, "_http_session", lambda: FakeSess())
    assert pt.send_wechat_notify("【KLineRadar】买卖参考", body, cfg)[0]
    payload = sent[0]
    if channel == "pushplus":
        assert payload["json"]["template"] == "html" and payload["json"]["content"] == body
        assert pt.send_wechat_notify("连通测试", "**连接正常**", cfg)[0]
        assert sent[-1]["json"]["template"] == "markdown"
    elif channel == "serverchan":
        assert payload["data"]["desp"] == body
    elif channel == "feishu":
        assert payload["json"]["msg_type"] == "interactive"
        assert payload["json"]["sign"] == pt.sync._feishu_sign("sec-unit", payload["json"]["timestamp"])
        assert payload["json"]["card"]["elements"][0]["content"] == body
        assert payload["json"]["card"]["elements"][1]["actions"][0]["multi_url"]["android_url"] == "amihexin://"
    else:
        assert payload["json"]["msgtype"] == "markdown" and body in payload["json"]["markdown"]["content"]


def test_copy_values_are_escaped_and_invalid_codes_never_make_links():
    cfg = dict(pt.DEFAULT_CONFIG)
    name = '<img src=x onerror="alert(1)">\'特殊&股票'
    body = pt.PaperTradingManager._format_buy_wechat_md(
        10, 100, 1000, 5.01, 10, "<script>bad</script>", 9.5, 11.2, cfg,
        '<a href="https://evil.example">危险</a>', name=name, code="sz.000001")
    assert '<script>' not in body and '<img ' not in body and 'href="https://evil.example"' not in body
    assert CardParser(body).buttons[0]["data-copy"] == name
    for code in ("sz.000001?code=600519", "sz.０００００１", "bad", "sh.000001/../600519", ""):
        parsed = CardParser(pt._notify_stock("测试股", code, cfg))
        assert parsed.links == []
        assert [b["data-copy"] for b in parsed.buttons] == ["测试股"]
    assert CardParser(pt._notify_stock("北交所", "bj.920002", cfg)).buttons[1]["data-copy"] == "920002"
