"""A 股收盘价异动测算。十进制解析、分数精确计算，行情校验与公告重置校准。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from functools import lru_cache
from fractions import Fraction
import json
import re
import time

import hithink
import sync


RULE_DATE = "2026-07-06"
RULE_SOURCES = {
    "sh": "https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/10816482/files/e3a3b98e36894edca77841837936e006.docx",
    "sz": "https://docs.static.szse.cn/www/lawrules/rule/stock/trade/W020260424690713155663.pdf",
    "bj": "https://www.bse.cn/jygl_list/200028217.html",
}
_CENT = Decimal("0.01")


class DataError(RuntimeError):
    pass


def _decimal(value):
    if isinstance(value, bool):
        raise ValueError("数值不能为布尔值")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("缺少有效数值") from None
    if not result.is_finite():
        raise ValueError("数值必须有限")
    if (result and not -18 <= result.adjusted() <= 18) or abs(result.as_tuple().exponent) > 24 or len(result.as_tuple().digits) > 64:
        raise ValueError("数值或精度超出支持范围")
    return result


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("日期格式应为 YYYY-MM-DD")
    date.fromisoformat(value)
    return value


def stock_code(value):
    value = str(value or "").lower().strip()
    match = re.fullmatch(r"(?:(sh|sz|bj)[.]?)?([0-9]{6})", value)
    if not match:
        raise ValueError("请输入沪深北 A 股六位代码")
    prefix, symbol = match.groups()
    if symbol.startswith(("600", "601", "603", "605", "688")):
        market = "sh"
    elif symbol.startswith(("000", "001", "002", "003", "300", "301", "302")):
        market = "sz"
    elif symbol.startswith(("43", "83", "87", "88", "920")):
        market = "bj"
    else:
        raise ValueError("当前仅支持沪深北普通 A 股，不支持指数、B 股、基金及存托凭证")
    if prefix and prefix != market:
        raise ValueError("股票代码与交易所不匹配")
    return f"{market}.{symbol}"


def rules(code):
    if code.startswith("sh.688"):
        return dict(board="科创板", benchmark="sh.000688", benchmark_name="科创50", normal=30, upper10=100, lower10=-50, upper30=200, lower30=-70, repeat=3, limit=20)
    if code.startswith(("sz.300", "sz.301", "sz.302")):
        return dict(board="创业板", benchmark="sz.399102", benchmark_name="创业板综", normal=30, upper10=100, lower10=-50, upper30=200, lower30=-70, repeat=3, limit=20)
    if code.startswith("bj."):
        return dict(board="北交所", benchmark="bj.899050", benchmark_name="北证50", normal=40, upper10=150, lower10=-60, upper30=300, lower30=-80, repeat=3, limit=30)
    sh = code.startswith("sh.")
    return dict(board="沪市主板" if sh else "深市主板", benchmark="sh.000002" if sh else "sz.399107", benchmark_name="上证A指" if sh else "深证A指", normal=20, upper10=100, lower10=-50, upper30=200, lower30=-70, repeat=4, limit=10)


@lru_cache(maxsize=128)
def _eastmoney(code, bucket):
    market, symbol = code.split(".")
    now = datetime.now(sync._CHINA_TZ).date()
    payload = sync._https_json(
        "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        {"secid": f"{'1' if market == 'sh' else '0'}.{symbol}",
         "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
         "klt": "101", "fqt": "0", "beg": (now - timedelta(days=240)).strftime("%Y%m%d"), "end": now.strftime("%Y%m%d")},
        "https://quote.eastmoney.com/", timeout=5, retries=2, allow_failover=False,
    )
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("code") != symbol or data.get("market") != (1 if market == "sh" else 0):
        raise DataError("收盘行情的证券身份未通过校验")
    if not isinstance(data.get("name"), str) or not isinstance(data.get("klines"), list):
        raise DataError("收盘行情格式不完整")
    rows, previous = [], ""
    try:
        for line in data["klines"]:
            fields = line.split(",")
            if len(fields) != 11:
                raise ValueError("字段不完整")
            day = _day(fields[0])
            op, close, high, low, volume, amount = map(_decimal, fields[1:7])
            change, quoted_pct = _decimal(fields[9]), _decimal(fields[8])
            preclose = close - change
            if day <= previous or day > now.isoformat() or min(op, close, low, preclose) <= 0 or high < max(op, close, low) or low > min(op, close) or min(volume, amount) < 0:
                raise ValueError("日期、价格或成交量无效")
            # f60 is the unadjusted price change from the day's ex-rights reference close.
            # Never substitute the previous raw close across a corporate action.
            if abs((close / preclose - 1) * 100 - quoted_pct) > Decimal("0.011"):
                raise ValueError("涨跌额与涨跌幅不一致")
            turn = None if fields[10] in ("", "-") else _decimal(fields[10])
            if turn is not None and turn < 0:
                raise ValueError("换手率无效")
            rows.append(dict(date=day, close=close, preclose=preclose, turn=turn, volume=volume))
            previous = day
    except (ValueError, TypeError, AttributeError) as exc:
        raise DataError("收盘行情未通过完整性校验：" + str(exc)) from exc
    if not rows:
        raise DataError("未取得收盘行情")
    total = data.get("dktotal")
    if type(total) is not int or total < len(rows):
        raise DataError("未取得有效的上市交易日数量")
    return dict(name=data["name"], rows=rows, total=total)


@lru_cache(maxsize=128)
def _ths(code, bucket):
    symbol = code.split(".")[1]
    response = sync._http_session().get(f"https://d.10jqka.com.cn/v6/line/hs_{symbol}/00/last.js",
        headers={"Referer": "https://stockpage.10jqka.com.cn/"}, timeout=(3, 5))
    response.raise_for_status()
    match = re.fullmatch(rf"\s*quotebridge_v6_line_hs_{symbol}_00_last\((.*)\);?\s*", response.text, re.S)
    if not match:
        raise DataError("辅助日线的证券身份不匹配")
    payload = json.loads(match.group(1))
    result, previous = {}, ""
    for line in payload.get("data", "").split(";"):
        values = line.split(",")
        if len(values) < 8 or not re.fullmatch(r"[0-9]{8}", values[0]):
            raise DataError("辅助日线格式不完整")
        day = _day(f"{values[0][:4]}-{values[0][4:6]}-{values[0][6:]}")
        close = _decimal(values[4])
        if day <= previous or close <= 0:
            raise DataError("辅助日线日期乱序或价格无效")
        result[day], previous = close, day
    if not result or not isinstance(payload.get("name"), str):
        raise DataError("辅助日线为空")
    return dict(closes=result, name=payload["name"], total=int(payload["total"]), start=payload.get("start"))


def _sina(code, bucket):
    symbol = code.replace(".", "")
    session = sync._http_session()
    response = session.get(f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_{symbol}=/CN_MarketDataService.getKLineData",
        params={"symbol": symbol, "scale": "240", "ma": "no", "datalen": "180", "_": bucket},
        headers={"Referer": "https://finance.sina.com.cn/"}, timeout=(3, 5))
    response.raise_for_status()
    match = re.search(rf"var\s+_{symbol}\s*=\s*\((\[.*\])\)\s*;?\s*$", response.text, re.S)
    if not match:
        raise DataError("备用日线未返回对应证券的数据")
    bars = json.loads(match.group(1))
    is_index = code in {"sh.000002", "sz.399107", "sz.399102", "sh.000688", "bj.899050"}
    factors = []
    metadata = None
    if not is_index:
        factor_response = session.get(f"https://finance.sina.com.cn/realstock/company/{symbol}/qfq.js",
            headers={"Referer": "https://finance.sina.com.cn/"}, timeout=(3, 5))
        factor_response.raise_for_status()
        factor_text = re.sub(r"/\*.*?\*/", "", factor_response.text, flags=re.S)
        factor_match = re.fullmatch(rf"\s*var\s+{symbol}qfq\s*=\s*(\{{.*\}})\s*;?\s*", factor_text, re.S)
        if not factor_match:
            raise DataError("缺少可核验的除权除息因子")
        raw_factors = json.loads(factor_match.group(1)).get("data", [])
        factors = sorted([(_day(item["d"]), _decimal(item["f"])) for item in raw_factors], reverse=True)
        if not factors or any(value <= 0 for _, value in factors) or len({day for day, _ in factors}) != len(factors):
            raise DataError("除权除息因子无效")
        metadata = _ths(code, bucket)

    def factor(day):
        for start, value in factors:
            if day >= start:
                return value
        raise DataError("除权除息因子未覆盖计算区间")

    result, previous = [], None
    for bar in bars:
        day = _day(bar["day"])
        op, hi, lo, close, volume = (_decimal(bar[key]) for key in ("open", "high", "low", "close", "volume"))
        if min(op, lo, close) <= 0 or hi < max(op, lo, close) or lo > min(op, close) or volume < 0 or day > datetime.now(sync._CHINA_TZ).date().isoformat() or previous and day <= previous["date"]:
            raise DataError("备用日线日期或价格未通过校验")
        if previous:
            preclose = previous["close"]
            if not is_index and factor(day) != factor(previous["date"]):
                # Reconstruct the exchange's tick-sized ex-rights reference, never a rounded qfq close.
                preclose = (preclose * factor(day) / factor(previous["date"])).quantize(_CENT, rounding=ROUND_HALF_UP)
            result.append(dict(date=day, close=close, preclose=preclose, turn=None, volume=volume))
        previous = dict(date=day, close=close)
    if not result:
        raise DataError("备用日线未覆盖任何完整收益日")
    # The first bar is reserved as a baseline and is not a return observation.
    return dict(name=metadata["name"] if metadata else code, rows=result, total=metadata["total"] if metadata else len(bars)+1000,
                listing_start=metadata.get("start") if metadata else None, resolution=Decimal("0.001") if is_index else None,
                excluded_dates=[bar["day"] for bar in bars[:1 if code.startswith("bj.") else 5]]
                    if metadata and metadata.get("start") == bars[0]["day"].replace("-", "") else [])


def _hithink(code, bucket):
    """同花顺官方不复权日线兜底（东财 push2his 限流时启用；个股用前复权/不复权比值精确还原除权昨收）。"""
    if not hithink.is_available():
        return None
    thscode = hithink.to_thscode(code)
    if not thscode:
        return None
    now = datetime.now(sync._CHINA_TZ).date()
    start_ms = hithink.day_to_shanghai_ms((now - timedelta(days=260)).isoformat())
    end_ms = hithink.day_to_shanghai_ms(now.isoformat(), end_of_day=True)
    is_index = code in {"sh.000002", "sz.399107", "sz.399102", "sh.000688", "bj.899050"}
    if is_index:
        raw_data = hithink.request_json(
            "/api/a-share-index/prices/historical",
            {"thscode": thscode, "interval": "1d", "start": start_ms, "end": end_ms},
            timeout=5.0,
        )
        qfq_closes = {}
        metadata = None
    else:
        raw_data = hithink.request_json(
            "/api/a-share/prices/historical",
            {"thscode": thscode, "interval": "1d", "start": start_ms, "end": end_ms, "adjust": "none"},
            timeout=5.0,
        )
        qfq_data = hithink.request_json(
            "/api/a-share/prices/historical",
            {"thscode": thscode, "interval": "1d", "start": start_ms, "end": end_ms, "adjust": "forward"},
            timeout=5.0,
        )
        if not isinstance(qfq_data, dict) or not isinstance(qfq_data.get("item"), list):
            return None
        qfq_closes = {}
        for b in qfq_data["item"]:
            dt = hithink.ms_to_shanghai_dt((b or {}).get("date_ms"))
            if dt is not None and b.get("close_price") is not None:
                c_val = _decimal(b["close_price"])
                if c_val > 0:
                    qfq_closes[dt.date().isoformat()] = c_val
        metadata = _ths(code, bucket)
    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("item"), list):
        return None
    bars = []
    for b in raw_data["item"]:
        if not isinstance(b, dict):
            continue
        dt = hithink.ms_to_shanghai_dt(b.get("date_ms"))
        if dt is None:
            continue
        day = _day(dt.date().isoformat())
        op = _decimal(b["open_price"])
        hi = _decimal(b["high_price"])
        lo = _decimal(b["low_price"])
        close = _decimal(b["close_price"])
        vol = _decimal(b["volume"])
        if min(op, lo, close) <= 0 or hi < max(op, lo, close) or lo > min(op, close) or vol < 0 or day > now.isoformat():
            return None
        bars.append(dict(day=day, close=close, volume=vol))
    bars.sort(key=lambda x: x["day"])
    dedup = []
    for bar in bars:
        if dedup and bar["day"] == dedup[-1]["day"]:
            dedup[-1] = bar
        else:
            dedup.append(bar)
    bars = dedup
    if len(bars) < 2:
        return None
    result, previous = [], None
    for bar in bars:
        day, close, volume = bar["day"], bar["close"], bar["volume"]
        if previous:
            preclose = previous["close"]
            if not is_index:
                qc_cur = qfq_closes.get(day)
                qc_prev = qfq_closes.get(previous["day"])
                if not qc_cur or not qc_prev:
                    return None
                f_cur = qc_cur / close
                f_prev = qc_prev / previous["close"]
                if abs(f_cur - f_prev) > Decimal("0.0001") * f_cur:
                    preclose = (previous["close"] * f_prev / f_cur).quantize(_CENT, rounding=ROUND_HALF_UP)
            result.append(dict(date=day, close=close, preclose=preclose, turn=None, volume=volume))
        previous = bar
    if not result:
        return None
    return dict(
        name=metadata["name"] if metadata else code,
        rows=result,
        total=metadata["total"] if metadata else len(bars) + 1000,
        listing_start=metadata.get("start") if metadata else None,
        resolution=Decimal("0.001") if is_index else None,
        excluded_dates=[bar["day"] for bar in bars[:1 if code.startswith("bj.") else 5]]
            if metadata and metadata.get("start") == bars[0]["day"].replace("-", "") else [],
    )


@lru_cache(maxsize=128)
def _primary(code, bucket):
    try:
        try:
            return _eastmoney(code, bucket)
        except DataError:
            raise
        except RuntimeError:
            if hithink.is_available():
                try:
                    ht = _hithink(code, bucket)
                    if ht is not None:
                        return ht
                except Exception:
                    pass
            return _sina(code, bucket)
    except (ValueError, KeyError, TypeError) as exc:
        raise DataError("日线或除权因子格式未通过校验") from exc


@lru_cache(maxsize=128)
def _secondary(code, bucket):
    if code.startswith("bj.") and code != "bj.899050":
        return _ths(code, bucket)["closes"]
    symbol = code.replace(".", "")
    payload = sync._ifzq_json("/appstock/app/fqkline/get", {"param": f"{symbol},day,,,180,"}, timeout=4, retries=1)
    node = payload.get("data", {}).get(symbol, {})
    result, previous = {}, ""
    try:
        for row in node.get("day", []):
            day, close = _day(row[0]), _decimal(row[2])
            if day <= previous or close <= 0:
                raise ValueError("日线乱序或价格无效")
            result[day], previous = close, day
    except (ValueError, TypeError, IndexError) as exc:
        raise DataError("交叉行情未通过校验") from exc
    if not result:
        raise DataError("缺少用于交叉核验的原始收盘价")
    return result


def _bse_latest_index_check(rows, selected, cutoff, bucket):
    calendar = sorted(day for day in _secondary("sz.399107", bucket) if day <= (selected or cutoff))
    if calendar[-36:] != [row["date"] for row in rows[-36:]]:
        raise DataError("北证50交易日与独立交易日历不一致")
    response = sync._http_session().get("https://qt.gtimg.cn/q=bj899050", timeout=(3, 4))
    response.raise_for_status()
    match = re.search(r'v_bj899050="([^"]*)"', response.text)
    values = match.group(1).split("~") if match else []
    if len(values) < 31 or values[2] != "899050" or not re.fullmatch(r"[0-9]{14}", values[30]):
        raise DataError("北证50独立收盘快照无效")
    snapshot = datetime.strptime(values[30], "%Y%m%d%H%M%S").replace(tzinfo=sync._CHINA_TZ)
    now = datetime.now(sync._CHINA_TZ)
    if snapshot > now + timedelta(seconds=60):
        raise DataError("北证50快照时间位于未来")
    day, actual = snapshot.date().isoformat(), rows[-1]["date"]
    if day == actual and snapshot.strftime("%H:%M") >= "15:00":
        price = _decimal(values[3])
    elif day > actual:
        known_previous = sorted(d for d in _secondary("sz.399107", bucket) if d < day)
        if not known_previous or actual != known_previous[-1]:
            raise DataError("所选北证50历史日期缺少独立行情，拒绝无法核验的结果")
        price = _decimal(values[4])
    else:
        raise DataError("北证50收盘快照过旧或尚未收盘")
    if abs(price-rows[-1]["close"]) > Decimal("0.005"):
        raise DataError("北证50最新收盘价两路核验不一致")


def _number(value):
    return None if value is None else float(value)


def _validated_history(rows, *, stock=False):
    """Normalize without mutating shared source bars; a non-trading day is a gap for all stock metrics."""
    history, previous = {}, ""
    for row in rows:
        day = _day(row["date"])
        close, preclose = _decimal(row["close"]), _decimal(row["preclose"])
        if day <= previous or min(close, preclose) <= 0:
            raise DataError("计算输入日线乱序、重复或价格无效")
        previous = day
        bar = dict(date=day, close=close, preclose=preclose)
        if stock:
            if row.get("volume") is None or _decimal(row["volume"]) <= 0:
                continue
            if row.get("turn") is not None:
                bar["turn"] = _decimal(row["turn"])
                if bar["turn"] < 0:
                    raise DataError("换手率无效")
        history[day] = bar
    return history


def _suffix_growth(days, history, benchmark):
    """Exact stock/index factors by suffix length; stop at the first unverified session."""
    growth = [(Fraction(1), Fraction(1))]
    for day in reversed(days):
        if day not in history:
            break
        stock, index = history[day], benchmark[day]
        sg, ig = growth[-1]
        growth.append((sg * Fraction(stock["close"]) / Fraction(stock["preclose"]),
                       ig * Fraction(index["close"]) / Fraction(index["preclose"])))
    return growth


def _threshold(current_close, stock_growth, index_growth, threshold, upward):
    exact = Fraction(current_close) * (Fraction(threshold, 100) + index_growth) / stock_growth
    if not upward and exact < Fraction(1, 100):
        return None
    ticks = exact * 100
    units = -(-ticks.numerator // ticks.denominator) if upward else ticks.numerator // ticks.denominator
    return Decimal(max(1, units)) / 100


def calculate(code, name, stock_rows, index_rows, *, normal_reset="", severe_reset="", index_change="0", events="", listing_day=None, excluded_dates=()):
    """Pure calculation. Every candidate ends on the selected session; no rounded daily % sums."""
    code = stock_code(code)
    config = rules(code)
    index_change = _decimal(index_change)
    if not -50 <= index_change <= 50:
        raise ValueError("假设的指数涨跌幅需在 -50% 至 50% 之间")
    if not stock_rows or not index_rows:
        raise DataError("缺少股票或基准指数日线")
    history = _validated_history(stock_rows, stock=True)
    benchmark = _validated_history(index_rows)
    index_rows = list(benchmark.values())
    as_of = index_rows[-1]["date"]
    if as_of < RULE_DATE:
        raise ValueError("当前规则版本仅支持 2026-07-06 起的交易日")
    if stock_rows[-1]["date"] != as_of:
        raise DataError("股票与基准指数的最后交易日不一致，可能停牌或行情尚未补齐")
    for reset in (normal_reset, severe_reset):
        if reset and (_day(reset) < RULE_DATE or reset >= as_of):
            raise ValueError("公告日期需在规则生效日至计算日之前；公告次一交易日起重新计算")
    excluded_dates = {day for day in excluded_dates if _day(day) <= as_of}
    eligible_day = max(RULE_DATE, _day(listing_day) if listing_day else RULE_DATE, *excluded_dates)
    eligible = [day for day in benchmark if day >= eligible_day and day not in excluded_dates]
    if not eligible or as_of in excluded_dates:
        raise DataError("上市初期无涨跌幅限制的交易日不参与异动计算")
    warnings = ["这是价格与换手率条件测算，交易所最终认定以公告为准。"]
    if not normal_reset or not severe_reset:
        warnings.append("尚未完整校准普通/严重异动公告重置日期；滚动结果不作为正式异动认定。")
    warnings.append("下一交易日价格假设未发生除权除息、复牌或无涨跌幅限制等特殊情形。")
    current = history[as_of]["close"] if as_of in history else None
    growth = _suffix_growth(eligible[-30:], history, benchmark)
    index_factor = 1 + Fraction(index_change) / 100
    metrics = []
    daily = []
    with localcontext() as ctx:
        ctx.prec = 40
        for n, upper, lower, reset in ((3, config["normal"], -config["normal"], normal_reset),
                                        (10, config["upper10"], config["lower10"], severe_reset),
                                        (30, config["upper30"], config["lower30"], severe_reset)):
            window = [day for day in eligible[-n:] if not reset or day > reset]
            missing = [day for day in window if day not in history]
            metric = dict(days=n, upper=upper, lower=lower, reset=reset or None, available=not missing, missing_dates=missing)
            if missing:
                metric["message"] = "股票缺失交易日或停牌，拒绝跨缺口计算"
                metrics.append(metric)
                continue
            candidates = []
            for length in range(len(window), 0, -1):
                sg, ig = growth[length]
                candidates.append(dict(start=window[-length], sessions=length, deviation=(sg - ig) * 100,
                                       stock_return=(sg - 1) * 100, index_return=(ig - 1) * 100))
            if not candidates:
                metric.update(available=False, message="公告重置后暂无可计算的交易日")
                metrics.append(metric)
                continue
            maximum = max(candidates, key=lambda item: item["deviation"])
            minimum = min(candidates, key=lambda item: item["deviation"])
            metric.update(maximum={k: _number(v) if isinstance(v, (Decimal, Fraction)) else v for k, v in maximum.items()},
                          minimum={k: _number(v) if isinstance(v, (Decimal, Fraction)) else v for k, v in minimum.items()},
                          upper_hit=maximum["deviation"] >= upper, lower_hit=minimum["deviation"] <= lower,
                          sessions=len(window), window_start=window[0])
            # Consider every suffix of up to N-1 sessions, since the next session rolls out one day.
            tomorrow_up, tomorrow_down = [], []
            for sg, previous_index in growth[:min(n, len(window) + 1)]:
                ig = previous_index * index_factor
                tomorrow_up.append(_threshold(current, sg, ig, upper, True))
                down = _threshold(current, sg, ig, lower, False)
                if down is not None:
                    tomorrow_down.append(down)
            up, down = min(tomorrow_up), max(tomorrow_down, default=None)
            low_limit = (current * (1 - Decimal(config["limit"]) / 100)).quantize(_CENT, rounding=ROUND_HALF_UP)
            high_limit = (current * (1 + Decimal(config["limit"]) / 100)).quantize(_CENT, rounding=ROUND_HALF_UP)
            metric["tomorrow"] = dict(up_price=_number(up), down_price=_number(down),
                up_change=_number((up / current - 1) * 100), down_change=_number((down / current - 1) * 100) if down is not None else None,
                up_reachable=up <= high_limit,
                down_reachable=down is not None and down >= low_limit,
                limit_up=_number(high_limit), limit_down=_number(low_limit))
            metrics.append(metric)
        for row in index_rows[-35:]:
            stock = history.get(row["date"])
            sp = (stock["close"] / stock["preclose"] - 1) * 100 if stock else None
            ip = (row["close"] / row["preclose"] - 1) * 100
            daily.append(dict(date=row["date"], close=_number(stock["close"]) if stock else None,
                              preclose=_number(stock["preclose"]) if stock else None,
                              stock_change=_number(sp), index_close=_number(row["close"]),
                              index_preclose=_number(row["preclose"]), index_change=_number(ip),
                              deviation=_number(sp-ip) if sp is not None else None,
                              excluded=row["date"] in excluded_dates))
        turnover = dict(available=False, hit=None)
        days8 = eligible[-8:]
        if code.startswith(("sh.60", "sz.00")) and len(days8) == 8 and all(day in history and history[day].get("turn") is not None for day in days8) and (not normal_reset or days8[-3] > normal_reset):
            past = sum(history[day]["turn"] for day in days8[:5]) / 5
            recent = sum(history[day]["turn"] for day in days8[-3:])
            if past > 0:
                ratio = recent / 3 / past
                # Published turnover is rounded to 0.01%; near a boundary it cannot prove a hit.
                recent_low, recent_high = max(Decimal(0), recent-Decimal("0.015")), recent+Decimal("0.015")
                past_low, past_high = max(Decimal(0), past-Decimal("0.005")), past+Decimal("0.005")
                definite_hit = recent_low / 3 / past_high >= 30 and recent_low >= 20
                definite_miss = recent_high < 20 or past_low > 0 and recent_high / 3 / past_low < 30
                turnover = dict(available=True, ratio=_number(ratio), total=_number(recent), hit=True if definite_hit else False if definite_miss else None)
    event_rows = []
    if events:
        if len(events) > 1024:
            raise ValueError("公告事件过长")
        used = set()
        for event in events.split(","):
            parts = event.strip().split(":")
            if len(parts) != 2 or parts[1] not in ("up", "down") or _day(parts[0]) > as_of or parts[0] not in benchmark or parts[0] in used:
                raise ValueError("事件格式应为 2026-12-01:up，多条以英文逗号分隔，不得重复或填写非交易日")
            used.add(parts[0])
            event_rows.append(parts)
    event_window = {day for day in eligible[-10:] if not severe_reset or day > severe_reset}
    repeats = dict(required=config["repeat"], up=sum(day in event_window and direction == "up" for day, direction in event_rows),
                   down=sum(day in event_window and direction == "down" for day, direction in event_rows), verified=False)
    return dict(engine="local", code=code, name=name, trade_date=as_of, price=_number(current), rule_version=RULE_DATE,
                rules=config, metrics=metrics, turnover=turnover, repeated_events=repeats, daily=daily,
                index_assumption=_number(index_change), warnings=warnings,
                formula="累计偏离值 = 股票区间累计涨跌幅 − 对应基准指数区间累计涨跌幅；除权除息按每日参考前收盘价连乘调整。")


def fetch(kind, **params):
    if kind == "abnormal":
        return dict(data=dict(engine="local", rule_version=RULE_DATE), fetched_at=datetime.now(sync._CHINA_TZ).isoformat(timespec="seconds"), cached=False)
    code = stock_code(params.get("code"))
    selected = params.get("date", "")
    now = datetime.now(sync._CHINA_TZ)
    cutoff = (now.date() if now.strftime("%H:%M") >= "15:10" else now.date() - timedelta(days=1)).isoformat()
    if selected and (_day(selected) > cutoff or selected < RULE_DATE):
        raise ValueError("请选择 2026-07-06 起且已完成收盘的交易日；盘中不把最新价当收盘价")
    for reset in (params.get("normal_reset", ""), params.get("severe_reset", "")):
        if reset:
            _day(reset)
            if reset < RULE_DATE or reset >= (selected or cutoff):
                raise ValueError("交易所公布日需在规则生效日至计算日之前")
    assumption = _decimal(params.get("index_change", "0"))
    if not -50 <= assumption <= 50:
        raise ValueError("假设的指数涨跌幅需在 -50% 至 50% 之间")
    config = rules(code)
    bucket = int(time.time() // 60)
    try:
        # Four reads are independent; the existing backend's scheduler/database are never invoked.
        with ThreadPoolExecutor(max_workers=4) as pool:
            a = pool.submit(_primary, code, bucket)
            b = pool.submit(_primary, config["benchmark"], bucket)
            c = pool.submit(_secondary, code, bucket)
            d = pool.submit(_secondary, config["benchmark"], bucket)
            stock, index, stock_check, index_check = a.result(), b.result(), c.result(), d.result()
        if not selected:
            # A slow source must not silently roll a latest-date calculation back a day.
            known_days = [row["date"] for data in (stock, index) for row in data["rows"] if row["date"] <= cutoff]
            known_days += [day for check in (stock_check, index_check) for day in check if day <= cutoff]
            latest_day = max(known_days, default="")
            refresh_bucket = time.time_ns()
            with ThreadPoolExecutor(max_workers=2) as pool:
                stock_retry = pool.submit(_sina, code, refresh_bucket) if latest_day and max((row["date"] for row in stock["rows"] if row["date"] <= cutoff), default="") < latest_day else None
                index_retry = pool.submit(_sina, config["benchmark"], refresh_bucket) if latest_day and max((row["date"] for row in index["rows"] if row["date"] <= cutoff), default="") < latest_day else None
                if stock_retry:
                    stock = stock_retry.result()
                if index_retry:
                    index = index_retry.result()
            if latest_day and any(not any(row["date"] == latest_day for row in data["rows"]) for data in (stock, index)):
                raise DataError(f"最新已收盘交易日 {latest_day} 的股票或基准日线尚未同步齐全，请稍后重试；未使用旧日期替代")
        if "退" in stock["name"]:
            raise DataError("退市整理等特殊交易状态暂不纳入自动测算")
        index_rows = [row for row in index["rows"] if row["date"] <= (selected or cutoff)]
        if not index_rows or selected and index_rows[-1]["date"] != selected:
            raise DataError("所选日期不是已取得行情的交易日")
        as_of = index_rows[-1]["date"]
        if not selected and (date.fromisoformat(cutoff) - date.fromisoformat(as_of)).days > 12:
            raise DataError("行情日期过旧，拒绝用陈旧数据计算")
        checked_index_days = sorted(day for day in index_check if day <= as_of)
        bse_latest_only = code.startswith("bj.") and len(checked_index_days) < 36
        if bse_latest_only:
            _bse_latest_index_check(index_rows, as_of, cutoff, bucket)
        elif not checked_index_days or checked_index_days[-36:] != [row["date"] for row in index_rows[-36:]]:
            raise DataError("两路基准指数的交易日不完整或未同步，拒绝使用缺失行情")
        stock_rows = [row for row in stock["rows"] if row["date"] <= as_of]
        # Exact raw-close agreement, including the baseline session, not a loose percentage tolerance.
        checks = [(stock_rows[-36:], stock_check, Decimal(0))]
        if not bse_latest_only:
            checks.append((index_rows[-36:], index_check, Decimal("0.005")))
        for rows, check, tolerance in checks:
            for row in rows:
                if row["date"] not in check or abs(check[row["date"]]-row["close"]) > tolerance:
                    raise DataError(f"{row['date']} 的收盘价缺失或两路行情不一致，本次结果已拒绝")
        if stock_rows and stock_rows[-1]["date"] != as_of:
            raise DataError("股票当日停牌或行情未补齐，拒绝与指数错日计算")
        excluded = stock.get("excluded_dates", [])
        listing_day = None
        if stock["total"] == len(stock["rows"]):
            listing_day = stock["rows"][0]["date"]
            excluded = [row["date"] for row in stock["rows"][:1 if code.startswith("bj.") else 5]]
        result = calculate(code, stock["name"], stock_rows, index_rows,
            normal_reset=params.get("normal_reset", ""), severe_reset=params.get("severe_reset", ""),
            index_change=params.get("index_change", "0"), events=params.get("events", ""),
            listing_day=listing_day, excluded_dates=excluded)
        if bse_latest_only:
            result["warnings"].append("北证50历史为单路日线，已核对完整交易日历及最新收盘快照；历史日线未完成逐日双源核验。")
    except (DataError, ValueError):
        raise
    except Exception as exc:
        raise DataError("计算所需收盘行情暂不可用，请稍后重试") from exc
    return dict(data=result, fetched_at=datetime.now(sync._CHINA_TZ).isoformat(timespec="seconds"), cached=False,
                price_check="股票逐日收盘价交叉核验；北证50核验最新收盘及交易日历" if bse_latest_only else "股票与指数收盘价逐日交叉核验；指数允许半个报价最小单位的舍入差异")
