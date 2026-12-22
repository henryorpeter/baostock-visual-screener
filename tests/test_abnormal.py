from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from fractions import Fraction as F
from math import prod
import random

import pytest

import abnormal as calc


def rows(factors=None, count=45):
    day, close, result = date(2026, 9, 21), D(10), []
    factors = factors or [D(1)] * count
    for factor in factors:
        while day.weekday() > 4:
            day += timedelta(days=1)
        previous, close = close, close * D(str(factor))
        result.append(dict(date=day.isoformat(), close=close, preclose=previous, turn=D(1), volume=D(10)))
        day += timedelta(days=1)
    return result


def test_board_rules_and_strict_stock_identity():
    for code, benchmark, normal, up10, down30 in [
        ("600519", "sh.000002", 20, 100, -70),
        ("000555", "sz.399107", 20, 100, -70),
        ("300750", "sz.399102", 30, 100, -70),
        ("688981", "sh.000688", 30, 100, -70),
        ("920092", "bj.899050", 40, 150, -80),
    ]:
        rule = calc.rules(calc.stock_code(code))
        assert (rule["benchmark"], rule["normal"], rule["upper10"], rule["lower30"]) == (benchmark, normal, up10, down30)
    for code in ("sh.000555", "sz.600519", "900901", "399107", "510300", "689009", "NaN", "600519?x=1"):
        with pytest.raises(ValueError):
            calc.stock_code(code)


def test_compound_deviation_and_shorter_subwindow():
    stock = rows([1] * 35 + [D("1.1")] * 10)
    index = rows([1] * 35 + [D("1.01")] * 10)
    result = calc.calculate("sz.000555", "测试", stock, index)
    metric = result["metrics"][1]
    assert metric["maximum"]["deviation"] == pytest.approx(float((D("1.1")**10-D("1.01")**10)*100), abs=1e-10)
    assert metric["upper_hit"] is True
    # Within N sessions, not only the full fixed-length interval.
    stock = rows([1] * 42 + [D("0.8"), D("1.1"), D("1.1")])
    result = calc.calculate("sz.000555", "测试", stock, rows())
    metric = result["metrics"][0]
    assert metric["maximum"]["deviation"] == 21
    assert metric["maximum"]["sessions"] == 2
    assert metric["upper_hit"] is True


def test_exact_boundaries_reset_and_ex_rights():
    stock, index = rows([1]*44+[D("1.2")]), rows()
    assert calc.calculate("sz.000555", "测试", stock, index)["metrics"][0]["upper_hit"] is True
    stock = rows([1]*44+[D("1.199999999999")])
    assert calc.calculate("sz.000555", "测试", stock, index)["metrics"][0]["upper_hit"] is False
    stock = rows([1]*43+[D("1.1"), D("1.1")])
    result = calc.calculate("sz.000555", "测试", stock, index, normal_reset=stock[-2]["date"])
    assert result["metrics"][0]["maximum"]["deviation"] == 10
    assert result["metrics"][0]["upper_hit"] is False
    # Ex-dividend day: raw price changes from 10 to 9, but reference close is 9.
    stock = rows()
    stock[-1].update(close=D(9), preclose=D(9))
    assert calc.calculate("sz.000555", "测试", stock, index)["metrics"][0]["maximum"]["deviation"] == 0


def test_forecast_ticks_are_first_prices_that_reach_each_threshold():
    stock = rows([1]*43+[D("1.1"), D("1.1")])
    index = rows([1]*43+[D("1.01"), D("1.02")])
    result = calc.calculate("sz.000555", "测试", stock, index, index_change="1.25")
    # Recompute every interval independently of the optimized suffix table.
    def growth(bars):
        return prod((F(bar["close"]) / F(bar["preclose"]) for bar in bars), start=F(1))
    for metric in result["metrics"]:
        n, future = metric["days"], metric["tomorrow"]
        def deviations(price):
            sr, ir = stock[-(n-1):], index[-(n-1):]
            return [(growth(sr[start:]) * F(price) / F(stock[-1]["close"]) - growth(ir[start:]) * F(D("1.0125")))*100 for start in range(len(sr)+1)]
        up = D(str(future["up_price"]))
        assert max(deviations(up)) >= metric["upper"]
        assert max(deviations(up-D("0.01"))) < metric["upper"]
        if future["down_price"] is not None:
            down = D(str(future["down_price"]))
            assert min(deviations(down)) <= metric["lower"]
            assert min(deviations(down+D("0.01"))) > metric["lower"]


def test_gaps_bad_numbers_and_ipo_are_not_reported_safe():
    stock, index = rows(), rows()
    del stock[-5]
    result = calc.calculate("sz.000555", "测试", stock, index)
    assert result["metrics"][0]["available"] is True
    assert result["metrics"][1]["available"] is False
    assert "upper_hit" not in result["metrics"][1]
    for field, value in (("close", D(0)), ("preclose", D("NaN"))):
        bad = rows(); bad[-1][field] = value
        with pytest.raises((calc.DataError, ValueError)):
            calc.calculate("sz.000555", "测试", bad, index)
    with pytest.raises(calc.DataError, match="最后交易日"):
        calc.calculate("sz.000555", "测试", rows()[:-1], index)
    with pytest.raises(calc.DataError, match="无涨跌幅限制"):
        calc.calculate("sz.000555", "测试", rows(), index, excluded_dates=[index[-1]["date"]])
    for assumption in ("NaN", "Infinity", "50.01", True, "0e-999999999", "1e-999999999", "1e999999999"):
        with pytest.raises(ValueError):
            calc.calculate("sz.000555", "测试", rows(), index, index_change=assumption)
    with pytest.raises(ValueError, match="公告日期"):
        calc.calculate("sz.000555", "测试", rows(), index, normal_reset=index[-1]["date"])


def test_manual_events_and_turnover_precision():
    stock, index = rows(), rows()
    result = calc.calculate("sz.000555", "测试", stock, index, events=index[-2]["date"]+":up,"+index[-1]["date"]+":up")
    assert result["repeated_events"]["up"] == 2
    assert result["repeated_events"]["verified"] is False
    with pytest.raises(ValueError, match="事件格式"):
        calc.calculate("sz.000555", "测试", stock, index, events=index[-1]["date"]+":up,"+index[-1]["date"]+":up")
    for row in stock[-8:-3]:
        row["turn"] = D("0.20")
    for row in stock[-3:]:
        row["turn"] = D("6.67")
    result = calc.calculate("sz.000555", "测试", stock, index)
    assert result["turnover"]["hit"] is None  # Rounded total 20.01 cannot establish true total >=20.
    for row in stock[-3:]:
        row["turn"] = D("10.00")
    assert calc.calculate("sz.000555", "测试", stock, index)["turnover"]["hit"] is True


@pytest.mark.parametrize("offset, volume", [(-8, 0), (-2, None), (-1, 0), (-3, "missing")])
def test_turnover_and_daily_prices_never_use_a_suspended_or_unknown_session(offset, volume):
    stock, index = rows(), rows()
    for row in stock[-8:-3]:
        row["turn"] = D("0.20")
    for row in stock[-3:]:
        row["turn"] = D("10.00")
    if volume == "missing":
        del stock[offset]["volume"]
    else:
        stock[offset]["volume"] = volume
    data = calc.calculate("sz.000555", "测试", stock, index)
    assert data["turnover"] == dict(available=False, hit=None)
    assert data["metrics"][0]["available"] is (offset < -3)
    assert data["metrics"][1]["missing_dates"] == [stock[offset]["date"]]
    assert data["daily"][offset]["stock_change"] is None
    assert data["daily"][offset]["deviation"] is None
    if offset == -1:
        assert data["price"] is None


def test_normalized_inputs_preserve_boundary_and_ignore_later_exclusions():
    stock, index = rows([1] * 44 + [D("1.2")]), rows()
    expected = calc.calculate("sz.000555", "测试", stock, index)
    assert calc.calculate("000555", "测试", stock, index) == expected
    stock[-1].update(close=12.0, preclose="10", turn=1.0, volume="10")
    index[-1].update(close="10", preclose=10.0)
    original = deepcopy((stock, index))
    result = calc.calculate("000555", "测试", stock, index, excluded_dates=["2026-12-01"])
    assert result == expected and result["metrics"][0]["upper_hit"]
    assert (stock, index) == original


def test_quote_parser_and_cross_source_mismatch(monkeypatch):
    calc._primary.cache_clear()
    calc._eastmoney.cache_clear()
    day = rows()[-1]["date"]
    payload = {"data": {"code": "000555", "market": 0, "name": "测试", "dktotal": 100,
                        "klines": [f"{day},10.00,11.00,11.00,10.00,100,100000,10.00,10.00,1.00,1.00"]}}
    monkeypatch.setattr(calc.sync, "_https_json", lambda *a, **kw: deepcopy(payload))
    assert calc._primary("sz.000555", 0)["rows"][0]["preclose"] == 10
    calc._primary.cache_clear()
    calc._eastmoney.cache_clear()
    payload["data"]["klines"][0] = payload["data"]["klines"][0].replace(",1.00,1.00", ",2.00,1.00")
    with pytest.raises(calc.DataError, match="不一致"):
        calc._primary("sz.000555", 0)
    stock = rows()
    monkeypatch.setattr(calc, "_primary", lambda *a: dict(rows=stock, name="测试", total=5000))
    monkeypatch.setattr(calc, "_secondary", lambda *a: {row["date"]: row["close"] for row in stock})
    # Historical selections remain calculable; no current-date staleness rule is applied to them.
    result = calc.fetch("abnormal-detail", code="000555", date=day)
    assert result["data"]["trade_date"] == day
    def mismatch(*args):
        return {row["date"]: row["close"]+D("0.01") for row in stock}
    monkeypatch.setattr(calc, "_secondary", mismatch)
    with pytest.raises(calc.DataError, match="不一致"):
        calc.fetch("abnormal-detail", code="000555", date=day)


def test_fetch_aligns_cross_check_to_actual_calculation_day(monkeypatch):
    stock = rows()
    last_day = stock[-1]["date"]
    next_day = (date.fromisoformat(last_day) + timedelta(days=1)).isoformat()
    closes = {row["date"]: row["close"] for row in stock}
    closes[next_day] = D(10)
    monkeypatch.setattr(calc, "_primary", lambda *args: dict(rows=stock, name="测试", total=5000))
    monkeypatch.setattr(calc, "_secondary", lambda *args: closes)
    # A newer auxiliary bar must not shift the 36-day verification window.
    result = calc.fetch("abnormal-detail", code="002086", date=last_day)
    assert result["data"]["trade_date"] == last_day
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(next_day + "T16:00:00+08:00")
    monkeypatch.setattr(calc, "datetime", Clock)
    fresh = stock + [dict(stock[-1], date=next_day)]
    monkeypatch.setattr(calc, "_sina", lambda *args: dict(rows=fresh, name="测试", total=5000))
    latest = calc.fetch("abnormal-detail", code="002086")
    assert latest["data"]["trade_date"] == next_day, "retry a slow source instead of using yesterday"
    monkeypatch.setattr(calc, "_sina", lambda *args: dict(rows=stock, name="测试", total=5000))
    with pytest.raises(calc.DataError, match="未使用旧日期替代"):
        calc.fetch("abnormal-detail", code="002086")
    with pytest.raises(calc.DataError, match="所选日期"):
        calc.fetch("abnormal-detail", code="002086", date=next_day)
    del closes[stock[-5]["date"]]
    with pytest.raises(calc.DataError, match="交易日不完整"):
        calc.fetch("abnormal-detail", code="002086", date=last_day)
    closes[stock[-5]["date"]] = stock[-5]["close"] + D("0.01")
    with pytest.raises(calc.DataError, match="收盘价缺失或两路行情不一致"):
        calc.fetch("abnormal-detail", code="002086", date=last_day)


def test_reference_factor_with_comments_and_dividend_rounding(monkeypatch):
    bars = [dict(day="2026-12-01", open="10", high="10", low="10", close="10", volume="100"),
            dict(day="2026-12-02", open="9", high="9", low="9", close="9", volume="100")]
    class Response:
        def __init__(self, text):
            self.text = text
        def raise_for_status(self):
            pass
    class Session:
        def get(self, url, **kwargs):
            if "qfq.js" in url:
                return Response('var sz000555qfq={"data":[{"d":"2026-12-02","f":"1"},{"d":"1900-01-01","f":"1.1111111111111111"}]}\n/* signature */')
            import json
            return Response('/* redirect comment */\nvar _sz000555=('+json.dumps(bars)+');')
    monkeypatch.setattr(calc.sync, "_http_session", Session)
    monkeypatch.setattr(calc, "_ths", lambda *args: dict(name="测试", total=100, start="20000101"))
    result = calc._sina("sz.000555", 0)
    assert result["rows"][-1]["preclose"] == 9


def test_seeded_price_and_tick_oracle():
    rng = random.Random(431)
    for _ in range(24):
        stock, index = rows(), rows()
        for values in (stock, index):
            price = D(10)
            for row in values:
                reference = price
                price = (price * D(rng.randrange(94, 108)) / 100).quantize(D("0.01"))
                row.update(close=price, preclose=reference)
        result = calc.calculate("sz.000555", "测试", stock, index)
        for metric in result["metrics"]:
            n = metric["days"]
            # Independent endpoint-price oracle: no accumulated daily percentages or growth helper.
            expected = [(F(stock[-1]["close"])/F(stock[-length]["preclose"]) - F(index[-1]["close"])/F(index[-length]["preclose"]))*100 for length in range(1,n+1)]
            assert metric["maximum"]["deviation"] == float(max(expected))
            assert metric["minimum"]["deviation"] == float(min(expected))
            def future_deviation(price):
                return [(F(price)/F(stock[-length]["preclose"]) - F(index[-1]["close"])/F(index[-length]["preclose"]))*100 for length in range(1,n)] + [(F(price)/F(stock[-1]["close"])-1)*100]
            up = D(str(metric["tomorrow"]["up_price"]))
            assert max(future_deviation(up)) >= metric["upper"]
            if up > D("0.01"):
                assert max(future_deviation(up-D("0.01"))) < metric["upper"]
            down = metric["tomorrow"]["down_price"]
            if down is not None:
                down = D(str(down))
                assert min(future_deviation(down)) <= metric["lower"]
                assert min(future_deviation(down+D("0.01"))) > metric["lower"]


def test_abnormal_eastmoney_disables_push2test_failover(monkeypatch):
    seen = {}
    def fake_https(url, params, referer, **kw):
        seen["url"] = url
        seen["allow_failover"] = kw.get("allow_failover")
        raise RuntimeError("push2his blocked")
    calc._eastmoney.cache_clear()
    monkeypatch.setattr(calc.sync, "_https_json", fake_https)
    with pytest.raises(RuntimeError):
        calc._eastmoney("sz.002242", 0)
    assert seen["allow_failover"] is False
    calc._eastmoney.cache_clear()
