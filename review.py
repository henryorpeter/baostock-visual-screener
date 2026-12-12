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
        "themes": ("items",), "theme": ("categories",),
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
        numeric(data, "changePercent")
        categories(data["categories"])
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
    query = {}
    if kind in _LISTS:
        path, ttl = _LISTS[kind]
        if kind in ("live", "dragon") and params.get("date"):
            query["trade_date"] = params["date"]
    elif kind == "theme":
        path, ttl = "/public/theme-library/" + params["id"], 300
    elif kind == "dragon-detail":
        path, ttl = "/public/map/dragon-tiger/review/detail", 300
        query = {"stockCode": params["code"], "tradeDate": params["date"]}
    else:
        raise ValueError("不支持的复盘功能")
    slot = _slot(kind, tuple(sorted(params.items())))
    if not slot["lock"].acquire(timeout=12):
        raise SourceError("数据源请求繁忙，请稍后重试")
    try:
        if slot["data"] is not None and time.monotonic() - slot["ts"] < ttl:
            return {**slot["data"], "cached": True}
        try:
            response = sync._http_session().get(
                BASE_URL + path, params=query,
                headers={"Referer": SOURCE_URL}, timeout=(3, 8),
            )
            if response.status_code in (401, 403):
                raise SourceError("数据暂时无法获取：接口访问受限")
            response.raise_for_status()
            data = _validate(kind, response.json(), params)
        except SourceError:
            raise
        except Exception as exc:
            raise SourceError("复盘数据暂不可用，请稍后重试") from exc
        result = {
            "source": SOURCE,
            "fetched_at": datetime.now(sync._CHINA_TZ).isoformat(timespec="seconds"),
            "cached": False, "data": data,
        }
        slot["data"], slot["ts"] = result, time.monotonic()
        return result
    finally:
        slot["lock"].release()
