"""复盘数据只读查询与本地异动计算入口，不混改本地行情。"""
from datetime import datetime
from functools import lru_cache
import math
import re
import threading
import time

import sync


SOURCE = "复盘数据"
BASE_URL = "https://bigamap.cn/api/v1"
SOURCE_URL = "https://bigamap.cn/app"
_LISTS = {
    "themes": ("/public/theme-library", 300),
    "live": ("/public/map/market-live", 30),
    "dragon": ("/public/map/dragon-tiger/review", 300),
}


class SourceError(RuntimeError):
    pass


@lru_cache(maxsize=128)
def _slot(kind, params):
    return {"lock": threading.Lock(), "ts": 0.0, "data": None}


def _finite_json(value):
    if isinstance(value, float) and not math.isfinite(value):
        raise SourceError("上游数据包含无效数值，本次结果已拒绝")
    if isinstance(value, dict):
        for item in value.values():
            _finite_json(item)
    elif isinstance(value, list):
        for item in value:
            _finite_json(item)


def _validate(kind, data, params):
    """保留源字段、金额单位和空值；日期/身份不符时不把结果当作有效数据。"""
    if not isinstance(data, dict):
        raise SourceError("上游返回格式异常")
    _finite_json(data)
    arrays = {
        "themes": ("items",),
        "live": ("intraday_points", "live_items"),
        "dragon": ("stocks",), "dragon-detail": ("reason_groups", "daily_k_lines"),
    }
    for key in arrays.get(kind, ()):
        if not isinstance(data.get(key), list):
            raise SourceError("上游返回格式异常：" + key)
    def numeric(row, *keys):
        if not isinstance(row, dict):
            raise SourceError("上游记录格式异常")
        for key in keys:
            value = row.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                raise SourceError("上游数值类型异常：" + key)

    def stock(row, code_key, name_key, *keys):
        numeric(row, *keys)
        code = row.get(code_key)
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code) or not isinstance(row.get(name_key), str):
            raise SourceError("上游股票身份格式异常")

    def categories(items, depth=0):
        if not isinstance(items, list) or depth > 12:
            raise SourceError("上游题材分类格式异常")
        for item in items:
            numeric(item, "changePercent")
            if not isinstance(item.get("stocks"), list):
                raise SourceError("上游题材成分股格式异常")
            for row in item["stocks"]:
                stock(row, "code", "name", "price", "changePercent")
            categories(item.get("children", []), depth + 1)

    if kind == "themes":
        for row in data["items"]:
            numeric(row, "changePercent", "hot", "stockCount", "limitUpCount", "risingCount", "fallingCount")
            if not re.fullmatch(r"[0-9]{1,10}", str(row.get("id", ""))) or not isinstance(row.get("name"), str):
                raise SourceError("上游题材身份格式异常")
    if kind == "theme":
        # Flat themes return categories=null; grouped themes can return stocks=null.
        for key in ("categories", "stocks"):
            if data.get(key) is not None and not isinstance(data[key], list):
                raise SourceError("上游返回格式异常：" + key)
        if not any(isinstance(data.get(key), list) for key in ("categories", "stocks")):
            raise SourceError("上游题材缺少分类和成分股")
        numeric(data, "changePercent")
        categories(data.get("categories") or [])
        for row in data.get("stocks") or []:
            stock(row, "code", "name", "price", "changePercent")
    if kind == "live":
        numeric(data, "previous_close")
        previous_time = ""
        for row in data["intraday_points"]:
            numeric(row, "index_value", "leading_index_value", "minute_volume")
            minute = row.get("minute_time", "")
            if not isinstance(minute, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]", minute) or minute <= previous_time:
                raise SourceError("上游分时点乱序或重复，本次结果已拒绝")
            if row.get("minute_volume") is not None and row["minute_volume"] < 0:
                raise SourceError("上游成交量无效")
            previous_time = minute
        for item in data["live_items"]:
            if not isinstance(item, dict) or not isinstance(item.get("comment"), str) or not isinstance(item.get("related_stocks"), list):
                raise SourceError("上游直播记录格式异常")
            try:
                published = datetime.fromisoformat(item["published_at"])
                if published.tzinfo is None or published.astimezone(sync._CHINA_TZ).date().isoformat() != data.get("trade_date"):
                    raise ValueError()
            except (KeyError, TypeError, ValueError):
                raise SourceError("上游直播日期无效或与交易日不一致") from None
            for row in item["related_stocks"]:
                stock(row, "code", "name", "change_percent")
    if kind == "dragon":
        for row in data["stocks"]:
            stock(row, "stock_code", "stock_name", "change_percent", "latest_price", "net_buy_amount")
    if kind == "theme" and str(data.get("id")) != params["id"]:
        raise SourceError("题材身份不匹配，本次结果已拒绝")
    if kind == "dragon-detail" and data.get("stock_code") != params["code"]:
        raise SourceError("龙虎榜股票代码不匹配，本次结果已拒绝")
    if kind in ("live", "dragon", "dragon-detail", "abnormal"):
        try:
            actual_date = datetime.strptime(data["trade_date"], "%Y-%m-%d").date()
            if actual_date.isoformat() != data["trade_date"]:
                raise ValueError()
        except (KeyError, ValueError, TypeError):
            raise SourceError("上游未提供有效交易日期") from None
        if actual_date > datetime.now(sync._CHINA_TZ).date():
            raise SourceError("上游交易日期位于未来，本次结果已拒绝")
        if params.get("date") and data["trade_date"] != params["date"]:
            raise SourceError("上游交易日期与所选日期不一致，本次结果已拒绝")
    if kind == "dragon-detail":
        numeric(data, "current_price", "quote_change", "turnover_rate")
        previous_day = ""
        today = datetime.now(sync._CHINA_TZ).date()
        for row in data["daily_k_lines"]:
            numeric(row, "open_price", "close_price", "high_price", "low_price", "ma5", "ma10", "ma20", "ma60", "volume")
            if row.get("volume") is not None and row["volume"] < 0:
                raise SourceError("上游K线成交量无效")
            day = row.get("trade_date", "")
            try:
                parsed_day = datetime.strptime(day, "%Y-%m-%d").date()
                if parsed_day.isoformat() != day or parsed_day > today:
                    raise ValueError()
            except (TypeError, ValueError):
                raise SourceError("上游K线日期无效或位于未来") from None
            if day <= previous_day:
                raise SourceError("上游K线乱序或重复")
            previous_day = day
            ohlc = [row.get(k) for k in ("open_price", "close_price", "high_price", "low_price")]
            if all(v is not None for v in ohlc):
                op, cl, hi, lo = ohlc
                if lo <= 0 or hi < max(op, cl, lo) or lo > min(op, cl):
                    raise SourceError("上游K线价格关系无效")
        # The source can append newer bars to an older ranking. Bound the cached API result, too.
        if previous_day > data["trade_date"]:
            data = {**data, "daily_k_lines": [row for row in data["daily_k_lines"] if row["trade_date"] <= data["trade_date"]]}
        for group in data["reason_groups"]:
            numeric(group, "buy_total", "sell_total", "net_buy_total")
            if any(group.get(key) is not None and group[key] < 0 for key in ("buy_total", "sell_total")):
                raise SourceError("上游龙虎榜买卖金额不能为负")
            if not isinstance(group.get("seats"), list):
                raise SourceError("上游席位格式异常")
            for seat in group["seats"]:
                numeric(seat, "buy_amount", "sell_amount", "net_buy_amount")
                if any(seat.get(key) is not None and seat[key] < 0 for key in ("buy_amount", "sell_amount")):
                    raise SourceError("上游龙虎榜买卖金额不能为负")
    if kind == "abnormal":
        for key in ("today_predictions", "next_day_predictions", "monitors", "many", "general_abnormal", "near_threshold"):
            if not isinstance(data.get(key), dict) or not isinstance(data[key].get("items"), list):
                raise SourceError("上游异动名单格式异常")
            for row in data[key]["items"]:
                stock(row, "stock_code", "stock_name", "current_change_percent", "latest_price", "deviation_percent", "reference_price", "trigger_change_percent")
    if kind == "abnormal-detail":
        stock = data.get("stock")
        if not isinstance(stock, dict) or str(stock.get("stock_id")) != params["id"]:
            raise SourceError("异动计算股票身份不匹配，本次结果已拒绝")
    return data


def fetch(kind, **params):
    """每个查询独立短缓存与合并并发请求；失效后请求失败直接报错，不伪装成新数据。"""
    if kind in ("abnormal", "abnormal-detail"):
        import abnormal
        try:
            return abnormal.fetch(kind, **params)
        except abnormal.DataError as exc:
            raise SourceError(str(exc)) from exc
    now = sync._quote_now()
    auction = (kind == "live" and now.weekday() < 5 and "09:15" <= now.strftime("%H:%M") < "09:30"
               and params.get("date", now.date().isoformat()) == now.date().isoformat())
    phase = sync._market_phase(now) if kind == "live" else None
    query = {}
    if kind in _LISTS:
        path, ttl = _LISTS[kind]
        if kind in ("live", "dragon") and params.get("date"):
            query["trade_date"] = params["date"]
        if auction:
            query["trade_date"], ttl = now.date().isoformat(), 5
    elif kind == "theme":
        path, ttl = "/public/theme-library/" + params["id"], 300
    elif kind in ("dragon-seat", "dragon-seat-stock"):
        path, ttl = None, 300
    elif kind == "dragon-detail":
        path, ttl = "/public/map/dragon-tiger/review/detail", 300
        query = {"stockCode": params["code"], "tradeDate": params["date"]}
    else:
        raise ValueError("不支持的复盘功能")
    slot = _slot(kind, tuple(sorted(params.items())))
    if not slot["lock"].acquire(timeout=12):
        raise SourceError("数据源请求繁忙，请稍后重试")
    try:
        if slot["data"] is not None and slot.get("phase") == phase and time.monotonic() - slot["ts"] < ttl:
            return {**slot["data"], "cached": True}
        try:
            if kind == "dragon-seat":
                data = _seat_history(**params)
            elif kind == "dragon-seat-stock":
                data = _seat_stock(**params)
            else:
                response = sync._http_session().get(
                    BASE_URL + path, params=query,
                    headers={"Referer": SOURCE_URL}, timeout=(3, 8),
                )
                if response.status_code in (401, 403):
                    raise SourceError("数据暂时无法获取：接口访问受限")
                response.raise_for_status()
                data = _validate(kind, response.json(), params)
        except SourceError:
            if not auction:
                raise
            data = {"trade_date": now.date().isoformat(), "intraday_points": [], "live_items": []}
        except Exception as exc:
            if not auction:
                raise SourceError("复盘数据暂不可用，请稍后重试") from exc
            data = {"trade_date": now.date().isoformat(), "intraday_points": [], "live_items": []}
        if auction:
            quote = sync.fetch_intraday_minute("sh.000001", include_auction=False)
            if data.get("trade_date") != now.date().isoformat():
                data = {"trade_date": now.date().isoformat(), "intraday_points": [], "live_items": []}
            data = {**data, "phase": "auction",
                    "intraday_points": [p for p in data["intraday_points"] if p["minute_time"] <= now.strftime("%H:%M:%S")],
                    "live_items": [item for item in data["live_items"] if datetime.fromisoformat(item["published_at"]) <= now],
                    "auction_quote": quote if quote and quote.get("data_status") == "available" else None}
            if data.get("previous_close") is None and data["auction_quote"]:
                data["previous_close"] = quote["prev_close"]
        result = {
            "source": SOURCE,
            "fetched_at": datetime.now(sync._CHINA_TZ).isoformat(timespec="seconds"),
            "cached": False, "data": data,
        }
        slot["data"], slot["ts"], slot["phase"] = result, time.monotonic(), phase
        return result
    finally:
        slot["lock"].release()


def _department_name(name):
    return re.sub(r"股份有限公司|有限责任公司|有限公司|证券营业部|营业部|\s+", "", name)


def _department_records(query, page=1, size=20):
    response = sync._http_session().get(
        "https://datacenter-web.eastmoney.com/api/data/v1/get",
        params={"reportName": "RPT_OPERATEDEPT_TRADE_DETAILS", "columns": "ALL",
                "filter": query, "pageNumber": page, "pageSize": size,
                "sortColumns": "TRADE_DATE,SECURITY_CODE,EXPLANATION", "sortTypes": "-1,1,1",
                "source": "WEB", "client": "WEB"},
        headers={"Referer": "https://data.eastmoney.com/"}, timeout=(3, 8),
    )
    response.raise_for_status()
    payload = response.json()
    result = payload.get("result") if isinstance(payload, dict) and payload.get("success") is True else None
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise SourceError("席位历史数据暂不可用，未展示其他席位记录")
    _finite_json(result)
    count, pages = result.get("count"), result.get("pages")
    if type(count) is not int or type(pages) is not int or count < 0 or pages < 0 or len(result["data"]) > size:
        raise SourceError("席位历史分页数据异常")
    if (pages != math.ceil(count / size) or (pages and page > pages)
            or len(result["data"]) != max(0, min(size, count - (page - 1) * size))):
        raise SourceError("席位历史分页不完整，请重新加载")
    return result


def _seat_identity(code, date, id):
    detail = fetch("dragon-detail", code=code, date=date)["data"]
    seats = [seat for group in detail["reason_groups"] for seat in group["seats"] if seat.get("seat_id") == id]
    names = {seat.get("seat_name") for seat in seats}
    if len(names) != 1 or not isinstance(next(iter(names)), str) or not next(iter(names)).strip():
        raise SourceError("所选席位不在当前榜单中，请刷新后重试")
    name = next(iter(names))
    if any(word in name for word in ("机构专用", "交易单元", "股通专用")):
        raise SourceError("该条为机构或交易通道汇总，不能认定为同一营业部的历史记录")
    # Resolve the exact department using the clicked disclosure, never a fuzzy name search.
    anchor = _department_records(f'(SECURITY_CODE="{code}")(TRADE_DATE=\'{date}\')', size=100)
    if anchor["pages"] > 1:
        raise SourceError("当前榜单席位核验不完整，请稍后重试")
    candidates = {}
    for row in anchor["data"]:
        if not isinstance(row, dict) or not isinstance(row.get("OPERATEDEPT_NAME"), str):
            raise SourceError("席位身份数据异常")
        if row.get("SECURITY_CODE") != code or row.get("TRADE_DATE") != date + " 00:00:00":
            raise SourceError("席位核验数据日期或股票不匹配")
        if _department_name(row["OPERATEDEPT_NAME"]) != _department_name(name):
            continue
        reported = [(a, b) for a, b in (("buy_amount", "ACT_BUY"), ("sell_amount", "ACT_SELL"), ("net_buy_amount", "NET_AMT")) if row.get(b) is not None]
        if len(reported) >= 2 and any(all(type(seat.get(a)) in (int, float) and type(row[b]) in (int, float)
                                        and abs(seat[a] - row[b]) <= 0.51 for a, b in reported) for seat in seats):
            department = row.get("OPERATEDEPT_CODE")
            if not isinstance(department, str) or not re.fullmatch(r"[0-9]{1,16}", department):
                raise SourceError("营业部编号格式异常")
            candidates[department] = row["OPERATEDEPT_NAME"]
    if len(candidates) != 1:
        raise SourceError("未能唯一核对该营业部的身份与披露金额，暂不展示历史记录")
    department, full_name = next(iter(candidates.items()))
    return dict(seat_id=id, seat_name=name, department_code=department, department_name=full_name, as_of=date)


def _seat_records(rows, department, date, *, buying_only=False, stock=None):
    items = []
    previous_day = date
    for row in rows:
        if not isinstance(row, dict) or row.get("OPERATEDEPT_CODE") != department:
            raise SourceError("历史记录营业部身份不匹配")
        raw_day = row.get("TRADE_DATE", "")
        try:
            day = datetime.strptime(raw_day, "%Y-%m-%d %H:%M:%S").date()
            if raw_day != day.isoformat() + " 00:00:00" or day.weekday() > 4 or day.isoformat() > previous_day:
                raise ValueError()
        except (TypeError, ValueError):
            raise SourceError("席位历史日期无效、乱序或晚于所选榜单日") from None
        previous_day = day.isoformat()
        if not isinstance(row.get("SECURITY_CODE"), str) or not re.fullmatch(r"[0-9]{6}", row["SECURITY_CODE"]) or not isinstance(row.get("SECURITY_NAME_ABBR"), str):
            raise SourceError("席位历史股票身份无效")
        if stock is not None and row["SECURITY_CODE"] != stock:
            raise SourceError("席位历史包含其他股票，已拒绝展示")
        buy, sell, net = (row.get(key) for key in ("ACT_BUY", "ACT_SELL", "NET_AMT"))
        if (any(value is not None and (type(value) not in (int, float) or not math.isfinite(value)) for value in (buy, sell, net))
                or any(value is not None and value < 0 for value in (buy, sell)) or (buy is None and sell is None)
                or (buying_only and (buy is None or buy <= 0))):
            raise SourceError("席位历史买卖金额未通过核验")
        if all(value is not None for value in (buy, sell, net)) and not math.isclose(buy - sell, net, abs_tol=.02, rel_tol=0):
            raise SourceError("席位历史买卖金额未通过核验")
        reason = row.get("EXPLANATION")
        if not isinstance(reason, str) or not reason.strip():
            raise SourceError("席位历史缺少统计区间说明")
        items.append(dict(trade_date=day.isoformat(), stock_code=row["SECURITY_CODE"], stock_name=row["SECURITY_NAME_ABBR"],
                          buy_amount=buy, sell_amount=sell, net_buy_amount=net, reason=reason))
    return items


def _seat_history(code, date, id, page=1):
    identity = _seat_identity(code, date, id)
    department = identity["department_code"]
    result = _department_records(f'(OPERATEDEPT_CODE="{department}")(TRADE_DATE<=\'{date}\')(ACT_BUY>0)', page)
    items = _seat_records(result["data"], department, date, buying_only=True)
    return dict(**identity, page=page, pages=result["pages"], total=result["count"], items=items,
                source_name="东方财富龙虎榜披露", notice="仅含公开龙虎榜中买入额大于零的记录，不代表全部交易或当前持仓；未披露金额显示为 --，不补零。同日不同上榜原因及统计区间分别列示，金额不累加。")


def _seat_stock(code, date, id, stock):
    identity = _seat_identity(code, date, id)
    department = identity["department_code"]
    query = f'(OPERATEDEPT_CODE="{department}")(SECURITY_CODE="{stock}")(TRADE_DATE<=\'{date}\')'
    first = _department_records(query, size=500)
    total, pages = first["count"], first["pages"]
    if pages != math.ceil(total / 500):
        raise SourceError("席位披露分页不完整，请稍后重试")
    rows = list(first["data"])
    for page in range(2, pages + 1):
        part = _department_records(query, page=page, size=500)
        if part["count"] != total or part["pages"] != pages:
            raise SourceError("席位披露分页在读取时发生变化，请重新加载")
        rows.extend(part["data"])
    if len(rows) != total:
        raise SourceError("席位披露记录未全部取齐，请重新加载")
    items = _seat_records(rows, department, date, stock=stock)
    seen = set()
    for item in items:
        key = (item["trade_date"], item["reason"])
        if key in seen:
            raise SourceError("席位披露包含重复统计记录，请重新加载")
        seen.add(key)
        reason = item["reason"]
        item["period_label"] = ("3日累计" if re.search(r"(?:三|3)个?交易日|三日|3日", reason)
                                else "区间累计" if re.search(r"连续|累计|多日", reason) else "当日披露")
    if not items:
        raise SourceError("截至所选榜单日未取得该席位在该股票的公开披露")
    market = "sh" if stock.startswith(("5", "6", "9")) and not stock.startswith("92") else "bj" if stock.startswith(("4", "8", "92")) else "sz"
    full_code = market + "." + stock
    # Reuse the segmented history loader: the usual chart loader only returns 800 bars.
    # Unadjusted daily prices preserve early bars whose forward-adjusted prices can be negative.
    frame = sync._history_http(full_code, "1990-01-01", date, name=items[0]["stock_name"], adjustment="")
    if frame is None or frame.empty or not {"date", "code", "open", "high", "low", "close", "volume"}.issubset(frame.columns):
        raise SourceError("未取得有效的全历史日线，请重新加载")
    bars, previous_day = [], ""
    for row in frame.to_dict("records"):
        day = row["date"].date().isoformat()
        prices = [row[key] for key in ("open", "high", "low", "close")]
        volume = row["volume"]
        if (row["code"] != full_code or not sync._valid_market_date(day, date) or day <= previous_day
                or any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in prices)
                or row["high"] < max(prices) or row["low"] > min(prices)
                or (volume is not None and (type(volume) not in (int, float) or not math.isfinite(volume) or volume < 0))):
            raise SourceError("日线身份、日期或价量未通过核验，已停止展示")
        previous_day = day
        bars.append(dict(trade_date=day, open_price=row["open"], high_price=row["high"],
                         low_price=row["low"], close_price=row["close"], volume=volume))
    available = {bar["trade_date"] for bar in bars}
    return dict(**identity, stock_code=stock, stock_name=items[0]["stock_name"], items=items, total=total,
                daily_k_lines=bars, price_source="腾讯日线", adjustment="不复权", volume_unit="股",
                first_date=bars[0]["trade_date"], last_date=bars[-1]["trade_date"],
                missing_bar_dates=sorted({item["trade_date"] for item in items} - available),
                source_name="东方财富龙虎榜披露",
                notice="展示截至所选榜单日全部可获取的日线及该席位公开买卖披露，不代表完整成交或持仓。标记位于披露日，不是实际成交价；多日榜为截至该日的区间累计，不拆分到每天。同日不同原因分别列示、金额不累加；未披露显示 --。")
