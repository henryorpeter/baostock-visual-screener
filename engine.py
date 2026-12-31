"""纯 NumPy 向量化技术指标、选股策略引擎、历史胜率速验与外部软件导出工具。"""
from bisect import bisect_left, bisect_right
from collections import Counter, OrderedDict
from datetime import datetime, timedelta, timezone
from itertools import groupby
from operator import itemgetter
import math
import threading
import time
import requests

import numpy as np
import pandas as pd

import db
import charts
import patterns

_ARRAY_CACHE_LOCK = threading.Lock()
_ARRAY_LOAD_LOCK = threading.Lock()
_ARRAY_CACHE = OrderedDict()
_FEAT_CACHE = OrderedDict()
MIN_SCREEN_BARS = 70
_PULLBACK_STRATEGIES = frozenset(("上升趋势跌停反包", "涨停洗盘策略", "下降楔形策略"))


LIVE_ANALYSIS_VERSION = "snapshot-analysis-v1"


def _snapshot_error(q, now, *, _ctx=None):
    if not isinstance(q, dict) or not q:
        return "缺少快照"
    keys = ("open", "high", "low", "close", "prev_close", "volume", "amount", "turn", "pctChg")
    if any(not isinstance(q.get(k), (int, float, np.number)) or isinstance(q[k], (bool, np.bool_))
           or not math.isfinite(q[k]) for k in keys):
        return "快照字段无效"
    if q.get("status") in ("D", "S"):
        return "退市或停牌快照"
    if (min(q[k] for k in keys[:7]) <= 0 or not 0 <= q["turn"] <= 100 or q.get("is_delisted")
            or not q["low"] <= min(q["open"], q["close"]) <= max(q["open"], q["close"]) <= q["high"]):
        return "价格或交易量异常"
    if abs((q["close"] / q["prev_close"] - 1) * 100 - q["pctChg"]) > .06:
        return "涨跌幅与昨收不一致"
    avg = q["amount"] / q["volume"]
    tolerance = max(.02, q["close"] * .0005)
    if not q["low"] - tolerance <= avg <= q["high"] + tolerance:
        return "成交量额单位或价格不一致"
    raw = q.get("quote_ts", "")
    try:
        if not isinstance(raw, str) or len(raw) != 14 or not raw.isascii() or not raw.isdigit():
            raise ValueError()
        stamp = datetime(
            int(raw[0:4]), int(raw[4:6]), int(raw[6:8]),
            int(raw[8:10]), int(raw[10:12]), int(raw[12:14]),
            tzinfo=now.tzinfo,
        )
    except ValueError:
        return "快照时间无效"
    raw_hm = raw[8:10] + ":" + raw[10:12]
    raw_date = f"{raw[0:4]}-{raw[4:6]}-{raw[6:8]}"
    if _ctx is not None:
        now_date, now_weekday, now_hm, cutoff_min = _ctx
    else:
        now_date = now.date()
        now_weekday = now.weekday()
        now_hm = now.strftime("%H:%M")
        cutoff = now
        if "11:30" <= now_hm < "13:00":
            cutoff = now.replace(hour=11, minute=30, second=0, microsecond=0)
        elif now_hm >= "15:00":
            cutoff = now.replace(hour=15, minute=0, second=0, microsecond=0)
        cutoff_min = cutoff - timedelta(seconds=120)
    # 午休期间（11:30~13:00）腾讯快照会继续刷新服务器心跳时间，价格仍为上午收盘快照，不能误判为时间异常。
    in_lunch_break = (stamp.date() == now_date and "11:30" <= now_hm < "13:00")
    if stamp > now or q.get("date") != raw_date or raw_hm < "09:30" or ("11:30" < raw_hm < "13:00" and not in_lunch_break):
        return "快照日期或时间不匹配"
    if stamp.date() != now_date:
        if (now_weekday < 5 and now_hm >= "09:30"
                or not 0 <= (now_date - stamp.date()).days <= 7 or raw_hm < "15:00"):
            return "未取得当日行情"
    elif stamp < cutoff_min or (now_hm >= "15:00" and raw_hm < "15:00"):
        return "快照过期"
    return ""


def merge_live_market(frames, snapshots, now, history_date):
    """Build read-only analysis bars from verified cumulative snapshots; never persist unfinished bars."""
    now = now or datetime.now(timezone(timedelta(hours=8)))
    now_hm = now.strftime("%H:%M")
    cutoff = now
    if "11:30" <= now_hm < "13:00":
        cutoff = now.replace(hour=11, minute=30, second=0, microsecond=0)
    elif now_hm >= "15:00":
        cutoff = now.replace(hour=15, minute=0, second=0, microsecond=0)
    ctx = (now.date(), now.weekday(), now_hm, cutoff - timedelta(seconds=120))
    accepted, skipped = {}, Counter()
    for code in frames:
        q = snapshots.get(code)
        error = _snapshot_error(q, now, _ctx=ctx)
        if error:
            skipped[error] += 1
        elif q.get("code", code) != code:
            skipped["股票代码不匹配"] += 1
        else:
            accepted[code] = q
    day = max((q["date"] for q in accepted.values()), default="")
    history_day = history_date
    merged, used = {}, {}
    fields = ("open", "high", "low", "close", "volume", "amount", "turn", "pctChg")
    for code, q in accepted.items():
        if q["date"] != day:
            skipped["快照不属于最新交易日"] += 1
            continue
        item = frames[code]
        dates = item[0]
        cut = bisect_left(dates, day)
        if len(dates) and str(dates[-1]) > day:
            skipped["快照早于已有日线"] += 1
            continue
        if not history_day:
            skipped["无法独立确认前一交易日"] += 1
            continue
        if not cut or str(dates[cut - 1]) != history_day:
            skipped["历史日线尚未更新"] += 1
            continue
        last_close = float(item[4][cut - 1])
        if not math.isfinite(last_close) or abs(last_close - q["prev_close"]) > .00501:
            skipped["昨收或复权口径不一致"] += 1
            continue
        columns = []
        for values, field in zip(item[1:], fields):
            out = np.empty(cut + 1, dtype=np.float64)
            out[:cut] = values[:cut]
            out[cut] = q[field]
            out.setflags(write=False)
            columns.append(out)
        merged[code] = (dates[:cut] + (day,), *columns)
        used[code] = q
    stamps = sorted(q["quote_ts"] for q in used.values())
    closed = bool(stamps) and all(s[8:12] >= "1500" for s in stamps)
    return merged, used, {
        "mode": "latest_close" if closed else "intraday", "date": day, "history_date": history_day,
        "source": "腾讯行情", "as_of_start": stamps[0] if stamps else None, "as_of_end": stamps[-1] if stamps else None,
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"), "available": bool(merged),
        "volume_fraction": 1.0 if closed or not stamps else round(session_fraction(stamps[-1]), 4),
        "used": len(merged), "requested": len(frames), "skipped": dict(skipped),
        "notice": ("未取得有效快照，未回退为昨日信号" if not merged else "最新收盘快照分析" if closed
                   else "盘中未收盘信号，随行情变化；使用实际累计成交量额，不推算全天数据"),
    }


def _slice_market_arrays(data, start, end):
    """从已缓存的超集窗口零拷贝切出 [start, end]，避免重复扫描 SQLite。"""
    sliced = {}
    for code, item in data.items():
        dates = item[0]
        if not dates:
            continue
        lo = 0 if dates[0] >= start else bisect_left(dates, start)
        hi = len(dates) if dates[-1] <= end else bisect_right(dates, end)
        if lo >= hi:
            continue
        if lo == 0 and hi == len(dates):
            sliced[code] = item
        else:
            sliced[code] = (dates[lo:hi], *(col[lo:hi] for col in item[1:]))
    return sliced


def _find_superset_locked(db_path, start, end, db_rows, db_newest, db_rev):
    for (c_db, c_start, c_end, c_rows, c_newest, c_rev), c_data in reversed(_ARRAY_CACHE.items()):
        if (c_db == db_path and c_rows == db_rows and c_newest == db_newest and c_rev == db_rev
                and c_start <= start and c_end >= end):
            return c_data
    return None


def _trim_array_cache_locked(key):
    """行情版本更新后，旧版本整市场数组及其指标不再有用，立即释放。"""
    stale = [k for k in _ARRAY_CACHE if k[0] != key[0] or k[3:] != key[3:]]
    if stale:
        for k in stale:
            del _ARRAY_CACHE[k]
        _FEAT_CACHE.clear()
    while len(_ARRAY_CACHE) > 4:
        _ARRAY_CACHE.popitem(last=False)


def load_market_arrays(start, end, db_rows, db_newest, db_rev="0"):
    """纯 Python 线程安全 LRU 缓存版全市场 NumPy 数组加载（支持超集窗口零拷贝复用）。"""
    db_path = str(db.CACHE_DB.resolve())
    key = (db_path, start, end, db_rows, db_newest, db_rev)
    with _ARRAY_CACHE_LOCK:
        cached = _ARRAY_CACHE.get(key)
        if cached is not None:
            _ARRAY_CACHE.move_to_end(key)
            return cached
        superset = _find_superset_locked(db_path, start, end, db_rows, db_newest, db_rev)
    if superset is not None:
        data = _slice_market_arrays(superset, start, end)
        with _ARRAY_CACHE_LOCK:
            _ARRAY_CACHE[key] = data
            _ARRAY_CACHE.move_to_end(key)
            _trim_array_cache_locked(key)
        return data
    # ponytail: serialize cold loads to bound peak memory; split by key if cold-load contention matters.
    with _ARRAY_LOAD_LOCK:
        with _ARRAY_CACHE_LOCK:
            cached = _ARRAY_CACHE.get(key)
            if cached is not None:
                _ARRAY_CACHE.move_to_end(key)
                return cached
            superset = _find_superset_locked(db_path, start, end, db_rows, db_newest, db_rev)
        data = _slice_market_arrays(superset, start, end) if superset is not None else _load_market_arrays_raw(start, end)
        with _ARRAY_CACHE_LOCK:
            _ARRAY_CACHE[key] = data
            _ARRAY_CACHE.move_to_end(key)
            _trim_array_cache_locked(key)
        return data


def warm_market_cache(lookback_days=420):
    """启动后后台静默预热全市场内存缓存，覆盖选股、精选与 60~120 日回测窗口。"""
    try:
        db_rows, db_newest, db_rev = db._cache_version()
        if not db_newest or not db_rows:
            return
        start = (pd.Timestamp(db_newest) - pd.Timedelta(days=int(lookback_days))).strftime("%Y-%m-%d")
        today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        load_market_arrays(start, max(db_newest, today), db_rows, db_newest, db_rev)
    except Exception:
        pass


def _trim_indicators(feat):
    if feat is None:
        return None
    o, h, l, c, v, amt, pct, ma5, ma10, ma20, ma25, ma60, rsi, macd, sig, k_arr, d_arr, vol_ma5, vol_ma20 = feat
    n = len(c)
    valid = ~(np.isnan(ma25) | np.isnan(rsi) | np.isnan(macd) | np.isnan(sig) | np.isnan(k_arr) | np.isnan(d_arr))
    if not valid[-1]:
        return None
    if valid[24:].all():
        if n - 24 < 3:
            return None
        sl = slice(24, None)
        return tuple(arr[sl] for arr in feat)
    first_valid = int(np.flatnonzero(valid)[0])
    # Slice continuously instead of boolean-masking interior NaNs so lookback offsets stay aligned.
    if n - first_valid < 3:
        return None
    sl = slice(first_valid, None)
    return tuple(arr[sl] for arr in feat)


_UNSET = object()


def _cached_indicators(code, item, trim=True):
    _, o, h, l, c, v, amt, _, pct = item
    key = (code, id(c))
    with _ARRAY_CACHE_LOCK:
        cached = _FEAT_CACHE.get(key)
        if cached is not None and cached[0] is c:
            _FEAT_CACHE.move_to_end(key)
            full_feat, trimmed_feat = cached[1], cached[2]
            if not trim:
                return full_feat
            if trimmed_feat is not _UNSET:
                return trimmed_feat
        else:
            full_feat = _UNSET
    if full_feat is _UNSET:
        full_feat = _fast_indicators_np(o, h, l, c, v, amt, pct, trim=False)
    trimmed_feat = _trim_indicators(full_feat) if trim else _UNSET
    with _ARRAY_CACHE_LOCK:
        prev = _FEAT_CACHE.get(key)
        if prev is not None and prev[0] is c and prev[2] is not _UNSET and trimmed_feat is _UNSET:
            trimmed_feat = prev[2]
        _FEAT_CACHE[key] = (c, full_feat, trimmed_feat)
        _FEAT_CACHE.move_to_end(key)
        while len(_FEAT_CACHE) > 12000:
            _FEAT_CACHE.popitem(last=False)
    return trimmed_feat if trim else full_feat


STRATEGIES = {
    "底部趋势拐点": "深跌 + MACD/RSI 底部反转",
    "涨停回马枪策略": "涨停后缩量回调再次启动",
    "涨停横盘策略": "涨停后窄幅横盘突破",
    "启明星策略": "三根 K 线底部反转",
    "多金叉共振": "均线 + KDJ + MACD 金叉",
    "多方炮策略": "两阳夹一阴",
    "阻力位突破策略": "放量突破 20 日阻力",
    "强势洗盘弱转强": "强势股洗盘后反包",
    "趋势加速拐点": "上升趋势放量加速",
    "仙人指路策略": "近三日长上影后，收盘收复上影高点",
    "W底策略": "两个相近低点之间有反弹，收盘首次突破颈线",
    "下降楔形策略": "量能平稳整理并接近上沿，或放量突破后连续两个收盘站稳；过滤破位、过期和涨离过远的形态",
    "趋势起点策略": "短均线向上突破长均线",
    "2560战法": "收盘上穿 MA25 + 近三日 5/20 日均量金叉",
    "金三角策略": "均线多头价托初成 + 放量阳线确认",
    "金叉不绿策略": "均线金叉且阳线确认",
    "海龟突破策略": "突破前 20 日高点、成交量高于前 20 日均量并收阳",
    "高旗形整理策略": "强势上涨后高位收敛并缩量",
    "涨停洗盘策略": "昨日涨停后回踩支撑并放量",
    "上升趋势跌停反包": "多头趋势中放量跌停，观察错杀反弹",
    "RPS强势突破": "120 日相对强度前 10%，收盘接近 120 日新高（按本次扫描样本排名）",
}

STRATEGY_GROUPS = {
    "趋势突破": {
        "color": "#38bdf8",
        "bg": "rgba(56, 189, 248, 0.12)",
        "tag_color": "cyan",
        "desc": "顺势捕捉主升浪、平台突破与相对强度领涨标的",
        "items": ["海龟突破策略", "阻力位突破策略", "高旗形整理策略", "趋势加速拐点", "趋势起点策略", "RPS强势突破"],
    },
    "涨停战法": {
        "color": "#fb7185",
        "bg": "rgba(251, 113, 133, 0.13)",
        "tag_color": "red",
        "desc": "围绕涨停基因、强势换手洗盘与二次启动机会",
        "items": ["涨停回马枪策略", "涨停横盘策略", "涨停洗盘策略", "强势洗盘弱转强", "上升趋势跌停反包"],
    },
    "均线共振": {
        "color": "#f59e0b",
        "bg": "rgba(245, 158, 11, 0.13)",
        "tag_color": "gold",
        "desc": "均线系统与量能、MACD、KDJ 多指标协同确认",
        "items": ["多金叉共振", "2560战法", "金三角策略", "金叉不绿策略"],
    },
    "形态反转": {
        "color": "#a78bfa",
        "bg": "rgba(167, 139, 250, 0.13)",
        "tag_color": "purple",
        "desc": "经典 K 线组合与底部结构反转形态识别",
        "items": ["底部趋势拐点", "启明星策略", "多方炮策略", "仙人指路策略", "W底策略", "下降楔形策略"],
    },
}

STRATEGY_TO_GROUP = {
    name: group_name
    for group_name, meta in STRATEGY_GROUPS.items()
    for name in meta["items"]
}



def _to_float64_arr(buf):
    """高速转换为只读 float64 数组；遇到 SQLite 中残留的空字符串/非法文本自动安全回退为 NaN。"""
    try:
        arr = np.asarray(buf, dtype=np.float64)
    except (ValueError, TypeError):
        cleaned = []
        for v in buf:
            if v is None or v == "":
                cleaned.append(np.nan)
            else:
                try:
                    cleaned.append(float(v))
                except (ValueError, TypeError):
                    cleaned.append(np.nan)
        arr = np.asarray(cleaned, dtype=np.float64)
    if not np.isfinite(arr).all():
        arr = np.where(np.isfinite(arr), arr, np.nan)
    arr.setflags(write=False)
    return arr


def _load_market_arrays_raw(start, end):
    """一次性从 SQLite 载入全市场行情并按股票拆分为只读 NumPy 数组字典（纯 Python，无 Streamlit 依赖）。"""
    db._init_cache()
    with db.connect(timeout=30) as conn:
        # +date 抑制 idx_daily_date，直接按主键 (code, date) 顺序扫描：零临时盘排序，速度快 3 倍且规避 Windows %TEMP% 报错
        cur = conn.execute(
            f"SELECT code,date,open,high,low,close,volume,{db.DAILY_AMOUNT_SQL},"
            "CASE WHEN TRIM(turn_source)<>'' THEN turn END,pctChg "
            "FROM daily WHERE +date BETWEEN ? AND ? AND close IS NOT NULL AND volume>0 ORDER BY code,date",
            (start, end),
        )
        market = {}
        cur_code = None
        buf = []
        while True:
            chunk = cur.fetchmany(65536)
            if not chunk:
                break
            for row in chunk:
                code = row[0]
                if code != cur_code:
                    if cur_code is not None:
                        columns = tuple(zip(*buf))
                        market[cur_code] = (columns[1], *(_to_float64_arr(col) for col in columns[2:]))
                    cur_code = code
                    buf = [row]
                else:
                    buf.append(row)
        if cur_code is not None:
            columns = tuple(zip(*buf))
            market[cur_code] = (columns[1], *(_to_float64_arr(col) for col in columns[2:]))
    return market


_BOARD_LIMIT_FN = None


def _limit_pct_threshold(code, name="", trade_date=None):
    """策略阈值比当日板块限制低0.5个百分点；不作为实际涨跌停价格。"""
    global _BOARD_LIMIT_FN
    if _BOARD_LIMIT_FN is None:
        from sync import _board_limit_ratio
        _BOARD_LIMIT_FN = _board_limit_ratio
    return round(_BOARD_LIMIT_FN(code, name, trade_date) * 100 - .5, 1)


def _strategy_limit_context(code, name, dates, pct):
    """Keep recent ST boards on their own side of the rule's effective date."""
    if "ST" not in str(name).upper() or not len(dates):
        return {"limit_pct": _limit_pct_threshold(code, name, dates[-1] if len(dates) else None)}
    limits = np.array([_limit_pct_threshold(code, name, day) for day in dates[-11:]])
    return {"limit_pct": limits[-1], "previous_limit_pct": limits[-2] if len(limits) > 1 else limits[-1],
            "recent_limit": bool((np.asarray(pct[-11:-1]) >= limits[:-1]).any())}


def _is_gem_or_star(code):
    return code.startswith(("sh.688", "sh.689", "sz.300", "sz.301", "sz.302"))


def _rolling_mean_1d(arr, window):
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < window:
        return out
    if np.isnan(arr).any():
        return pd.Series(arr).rolling(window).mean().to_numpy(dtype=np.float64)
    cs = np.empty(n + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(arr, out=cs[1:])
    out[window - 1:] = (cs[window:] - cs[:-window]) / float(window)
    return out


def _rolling_mean_from_cs(cs, n, window):
    out = np.full(n, np.nan, dtype=np.float64)
    if n >= window:
        out[window - 1:] = (cs[window:] - cs[:-window]) / float(window)
    return out


def _ema_1d(arr, span):
    n = len(arr)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    if np.isnan(arr).any():
        return pd.Series(arr).ewm(span=span, adjust=False).mean().to_numpy(dtype=np.float64)
    alpha = 2.0 / (span + 1.0)
    one_minus = 1.0 - alpha
    vals = arr.tolist()
    val = vals[0]
    out = [val] * n
    for idx in range(1, n):
        val = alpha * vals[idx] + one_minus * val
        out[idx] = val
    return np.asarray(out, dtype=np.float64)


def _fast_indicators_np(o, h, l, c, v, amt, pct, trim=True):
    """纯 NumPy 计算技术指标，结果与 Pandas indicators() 严格一致。"""
    n = len(c)
    if n < 27:
        return None

    if np.isnan(c).any():
        ma5 = _rolling_mean_1d(c, 5)
        ma10 = _rolling_mean_1d(c, 10)
        ma20 = _rolling_mean_1d(c, 20)
        ma25 = _rolling_mean_1d(c, 25)
        ma60 = _rolling_mean_1d(c, 60)
    else:
        cs_c = np.empty(n + 1, dtype=np.float64)
        cs_c[0] = 0.0
        np.cumsum(c, out=cs_c[1:])
        ma5 = _rolling_mean_from_cs(cs_c, n, 5)
        ma10 = _rolling_mean_from_cs(cs_c, n, 10)
        ma20 = _rolling_mean_from_cs(cs_c, n, 20)
        ma25 = _rolling_mean_from_cs(cs_c, n, 25)
        ma60 = _rolling_mean_from_cs(cs_c, n, 60)

    # Wilder RSI 与看盘图表一致，避免策略金叉与图表读数采用不同算法。
    diff = np.diff(c)
    ag = np.full(n, np.nan, dtype=np.float64)
    al = np.full(n, np.nan, dtype=np.float64)
    ag[1:] = _ema_1d(np.maximum(diff, 0.0), 27)
    al[1:] = _ema_1d(np.maximum(-diff, 0.0), 27)
    ag[:14] = al[:14] = np.nan

    rsi = np.full(n, np.nan, dtype=np.float64)
    has_r = (~np.isnan(ag)) & (~np.isnan(al))
    pos_l = has_r & (al > 0.0)
    rsi[pos_l] = 100.0 - 100.0 / (1.0 + ag[pos_l] / al[pos_l])
    rsi[has_r & (al == 0.0) & (ag > 0.0)] = 100.0
    rsi[has_r & (al == 0.0) & (ag == 0.0)] = 50.0

    ema12 = _ema_1d(c, 12)
    ema26 = _ema_1d(c, 26)
    macd = ema12 - ema26
    sig = _ema_1d(macd, 9)

    if np.isnan(l).any() or np.isnan(h).any():
        low9 = pd.Series(l).rolling(9).min().to_numpy(dtype=np.float64)
        high9 = pd.Series(h).rolling(9).max().to_numpy(dtype=np.float64)
    else:
        low9 = np.full(n, np.nan, dtype=np.float64)
        high9 = np.full(n, np.nan, dtype=np.float64)
        l3 = np.minimum(np.minimum(l[:-2], l[1:-1]), l[2:])
        low9[8:] = np.minimum(np.minimum(l3[:-6], l3[3:-3]), l3[6:])
        h3 = np.maximum(np.maximum(h[:-2], h[1:-1]), h[2:])
        high9[8:] = np.maximum(np.maximum(h3[:-6], h3[3:-3]), h3[6:])

    diff_hl = high9 - low9
    rsv_arr = np.full(n, np.nan, dtype=np.float64)
    valid_hl = (~np.isnan(diff_hl)) & (diff_hl != 0.0) & (~np.isnan(c))
    rsv_arr[valid_hl] = 100.0 * (c[valid_hl] - low9[valid_hl]) / diff_hl[valid_hl]
    rsv_arr[(~np.isnan(diff_hl)) & (diff_hl == 0.0) & (~np.isnan(c))] = 50.0

    k_list = rsv_arr.tolist()
    d_list = [float("nan")] * n
    k_prev = d_prev = 50.0
    _isfinite = math.isfinite
    for idx, rsv in enumerate(k_list):
        if _isfinite(rsv):
            k_prev = (2.0 * k_prev + rsv) / 3.0
            d_prev = (2.0 * d_prev + k_prev) / 3.0
            k_list[idx] = k_prev
            d_list[idx] = d_prev
    k_arr = np.asarray(k_list, dtype=np.float64)
    d_arr = np.asarray(d_list, dtype=np.float64)

    if np.isnan(v).any():
        vol_ma5 = _rolling_mean_1d(v, 5)
        vol_ma20 = _rolling_mean_1d(v, 20)
    else:
        cs_v = np.empty(n + 1, dtype=np.float64)
        cs_v[0] = 0.0
        np.cumsum(v, out=cs_v[1:])
        vol_ma5 = _rolling_mean_from_cs(cs_v, n, 5)
        vol_ma20 = _rolling_mean_from_cs(cs_v, n, 20)

    full_feat = (o, h, l, c, v, amt, pct, ma5, ma10, ma20, ma25, ma60,
                 rsi, macd, sig, k_arr, d_arr, vol_ma5, vol_ma20)
    if not trim:
        # Backtests use original bar indices. Trimming 24 warm-up rows here shifts signals into the future.
        return full_feat
    return _trim_indicators(full_feat)


_WEDGE_CACHE = OrderedDict()
_WEDGE_LOCK = threading.Lock()


def _falling_wedge_reason(high, low, close, volume, *, last_bar_complete=True):
    """形态识别占全市场扫描的大部分时间：先用必要的量能条件排除，再按行情内容复用结果。"""
    if len(close) < MIN_SCREEN_BARS or not len(high) == len(low) == len(close) == len(volume):
        return None
    high, low, close, volume = high[-360:], low[-360:], close[-360:], volume[-360:]
    if not np.isfinite(volume).all() or np.any(volume <= 0):
        return None
    done = volume if last_bar_complete else volume[:-1]
    sums = np.concatenate(([0.], np.cumsum(volume)))
    recent = np.arange(max(20, len(volume) - 5), len(volume))
    if (np.mean(done[-5:]) > np.mean(done[-25:-5])
            and not np.any(volume[recent] >= (sums[recent] - sums[recent - 20]) / 20 * 1.2 * (1 - 1e-9))):
        return None
    key = (last_bar_complete, hash(high.tobytes()), hash(low.tobytes()), hash(close.tobytes()), hash(volume.tobytes()))
    with _WEDGE_LOCK:
        if key in _WEDGE_CACHE:
            _WEDGE_CACHE.move_to_end(key)
            return _WEDGE_CACHE[key]
    reason = _detect_falling_wedge(high, low, close, volume, last_bar_complete=last_bar_complete)
    with _WEDGE_LOCK:
        _WEDGE_CACHE[key] = reason
        while len(_WEDGE_CACHE) > 20000:
            _WEDGE_CACHE.popitem(last=False)
    return reason


def _detect_falling_wedge(high, low, close, volume, *, last_bar_complete=True):
    """复用图表形态，整理时检查量能，突破后检查放量与收盘确认。"""
    if len(close) < MIN_SCREEN_BARS:
        return None
    if not len(high) == len(low) == len(close) == len(volume):
        return None
    high, low, close, volume = high[-360:], low[-360:], close[-360:], volume[-360:]
    if (not all(np.isfinite(a).all() for a in (high, low, close, volume))
            or np.any(volume <= 0)
            or np.any(low <= 0) or np.any(low > close) or np.any(close > high)):
        return None
    prev = np.r_[close[0], close[:-1]]
    tr = np.maximum.reduce((high - low, np.abs(high - prev), np.abs(low - prev)))
    atr = _ema_1d(tr, 27)  # Wilder ATR14，与图表一致。
    fallback = max(float(np.median(high - low)), float(close[-1]) * 0.015, 0.01)
    atr[:13] = fallback
    atr = np.where(atr > 0, atr, fallback)
    shape, _ = patterns._detect_triangle_wedge_flag(high, low, close, atr, float(atr[-1]), 0, "日线", include_flag=False)
    if not shape or shape["kind"] != "falling_wedge" or shape["direction"] != "up":
        return None
    upper, lower = shape["hi_end"], shape["lo_end"]
    if not 0 < lower < upper:
        return None
    distance = float(close[-1]) - upper
    if shape["status"] == "收敛整理":
        completed_volume = volume if last_bar_complete else volume[:-1]
        if (np.mean(completed_volume[-5:]) <= np.mean(completed_volume[-25:-5])
                and -min(upper * 0.03, (upper - lower) * 0.35) <= distance <= 0.25 * atr[-1]):
            return f"准备突破 · 量能平稳 · 距上沿 {max(0.0, -distance / upper * 100):.1f}%"
    elif shape["status"] == "向上突破":
        age = len(close) - 1 - shape["end_idx"]
        breakout = shape["end_idx"]
        confirmed = age + int(last_bar_complete)
        if (0 <= age < 5 and confirmed >= 2 and breakout >= 20
                and volume[breakout] >= np.mean(volume[breakout - 20:breakout]) * 1.2
                and 0 <= distance <= min(upper * 0.08, 2 * atr[-1])
                and np.all(close[breakout:] >= upper)):
            return f"已突破 · 放量站稳 {confirmed} 个收盘 · 高于突破位 {distance / upper * 100:.1f}%"
    return None


def session_fraction(stamp):
    """报价时刻（YYYYMMDDHHMMSS）对应的当日连续竞价进度，用于把累计成交量与全天量比较。"""
    minutes = int(stamp[8:10]) * 60 + int(stamp[10:12])
    return max(1., min(minutes - 570, 120) + max(0, min(minutes - 780, 120))) / 240


def _double_bottom(h, l, c):
    """40 根内两个相近低点、其间反弹形成颈线、左侧有下跌，且最新收盘首次站上颈线。"""
    h, l, c = h[-40:], l[-40:], c[-40:]
    n = len(c)
    if n < 20 or not (np.isfinite(h).all() and np.isfinite(l).all()):
        return False
    second = n - 12 + int(np.argmin(l[n - 12:n - 1]))
    left = l[5:second - 4]
    if not len(left):
        return False
    first = 5 + int(np.argmin(left))
    neck = float(np.max(h[first + 1:second]))
    low, high = sorted((float(l[first]), float(l[second])))
    return bool(low > 0 and high / low <= 1.04 and neck >= high * 1.05 and np.max(h[:first]) >= l[first] * 1.08
                and c[-2] <= neck < c[-1])


def _eval_strategies_np(feat, strategies, limit_pct=9.5, previous_limit_pct=None, recent_limit=None, pattern_bars=None, last_bar_complete=True,
                        volume_fraction=1.0):
    """按需计算所选策略（排除 RPS）；pattern_bars 传入原始高低收与成交量。"""
    o, h, l, c, v, amt, pct, ma5, ma10, ma20, ma25, ma60, rsi, macd, sig, k_arr, d_arr, vol_ma5, vol_ma20 = feat
    matched = []
    cross_ma = None
    cross_macd = None
    cross_kdj = None
    lim_up_ratio = 1.0 + (limit_pct if previous_limit_pct is None else previous_limit_pct) / 100.0
    lim_dn_ratio = 1.0 - limit_pct / 100.0
    # “缩量”须按时间进度折算，否则早盘每只股票都像缩量；“放量”仍要求实际成交量已经达到。
    paced_volume = v[-1] / min(1.0, max(volume_fraction, 1 / 240))

    for name in strategies:
        ok = False
        reason = STRATEGIES.get(name, "")
        if name == "底部趋势拐点":
            ok = rsi[-1] < 32 and pct[-1] >= 2.0 and c[-1] > o[-1] and macd[-1] > macd[-2] and v[-1] > vol_ma5[-1]
        elif name == "涨停回马枪策略":
            if c[-1] > o[-1] and c[-1] > ma5[-1] and paced_volume < vol_ma20[-1]:
                if recent_limit is None:
                    recent_limit = bool((pct[-11:-1] >= limit_pct).any())
                ok = recent_limit
        elif name == "涨停横盘策略":
            if len(c) >= 6 and c[-1] > 0:
                if recent_limit is None:
                    recent_limit = bool((pct[-11:-1] >= limit_pct).any())
                ok = (
                    recent_limit
                    and (np.std(c[-5:], ddof=1) / c[-1] < 0.04)
                    and c[-1] > np.nanmax(h[-6:-1])
                )
        elif name == "启明星策略":
            ok = (
                c[-3] > 0
                and o[-1] > 0
                and c[-1] > o[-1]
                and c[-1] > c[-2]
                and c[-3] < o[-3]
                and c[-3] < ma10[-3]
                and (o[-3] - c[-3]) > c[-3] * 0.025
                and (c[-1] - o[-1]) > o[-1] * 0.02
                and abs(c[-2] - o[-2]) < (o[-3] - c[-3]) * 0.45
                and c[-1] > (o[-3] + c[-3]) / 2.0
            )
        elif name == "多金叉共振":
            if cross_ma is None:
                cross_ma = bool(ma5[-2] <= ma10[-2] and ma5[-1] > ma10[-1])
            if cross_ma:
                if cross_macd is None:
                    cross_macd = bool(macd[-2] <= sig[-2] and macd[-1] > sig[-1])
                if cross_macd:
                    if cross_kdj is None:
                        cross_kdj = bool(k_arr[-2] <= d_arr[-2] and k_arr[-1] > d_arr[-1])
                    ok = cross_kdj
        elif name == "金三角策略":
            # 均线价托初成：MA5>MA10>MA20 当日成型（前一日尚未完成多头排列）且放量收阳
            ok = (
                c[-1] > o[-1]
                and v[-1] > vol_ma5[-1]
                and ma5[-1] > ma10[-1] > ma20[-1]
                and (ma5[-2] <= ma10[-2] or ma10[-2] <= ma20[-2])
            )
        elif name == "多方炮策略":
            ok = c[-1] > o[-1] and c[-2] < o[-2] and c[-3] > o[-3] and c[-1] > c[-3]
        elif name == "阻力位突破策略":
            ok = v[-1] > vol_ma20[-1] * 1.5 and h[-21:-1].size > 0 and c[-1] > np.nanmax(h[-21:-1])
        elif name == "强势洗盘弱转强":
            ok = c[-1] > o[-1] and c[-1] > h[-2] and c[-2] < o[-2] and ma5[-1] > ma20[-1]
        elif name == "趋势加速拐点":
            ok = pct[-1] > 3 and v[-1] > vol_ma20[-1] * 1.3 and ma5[-1] > ma5[-2] > ma5[-3]
        elif name == "仙人指路策略":
            # 近三日内出现长上影（不短于收盘价 2%、且超过实体 1.8 倍），最新收盘首次收复上影高点。
            if len(c) >= 5 and c[-1] > o[-1] and c[-1] > ma20[-1]:
                for j in (-2, -3, -4):
                    shadow = h[j] - max(o[j], c[j])
                    if (shadow >= c[j] * 0.02 and shadow > abs(c[j] - o[j]) * 1.8 and c[j] > ma20[j]
                            and np.max(c[j:-1]) <= h[j] < c[-1]):
                        ok = True
                        break
        elif name == "W底策略":
            ok = c[-1] > c[-2] and _double_bottom(h, l, c)
        elif name == "下降楔形策略":
            # 指标预热/坏值剔除会压缩索引，形态必须使用原始 K 线间距。
            reason = _falling_wedge_reason(*(pattern_bars if pattern_bars is not None else (h, l, c, v)),
                                           last_bar_complete=last_bar_complete)
            ok = reason is not None
        elif name == "趋势起点策略":
            if ma20[-1] > ma20[-2]:
                if cross_ma is None:
                    cross_ma = bool(ma5[-2] <= ma10[-2] and ma5[-1] > ma10[-1])
                ok = cross_ma
        elif name == "2560战法":
            ok = (c[-2] <= ma25[-2] and c[-1] > ma25[-1] and vol_ma5[-1] > vol_ma20[-1]
                  and bool((vol_ma5[-4:-1] <= vol_ma20[-4:-1]).any()))
        elif name == "金叉不绿策略":
            if c[-1] >= o[-1]:
                if cross_ma is None:
                    cross_ma = bool(ma5[-2] <= ma10[-2] and ma5[-1] > ma10[-1])
                ok = cross_ma
        elif name == "海龟突破策略":
            ok = (
                math.isfinite(amt[-1])
                and amt[-1] > 100_000_000
                and c[-1] > o[-1]
                and c[-1] > c[-2]
                and h[-21:-1].size > 0
                and c[-1] > np.nanmax(h[-21:-1])
                and v[-1] > np.nanmean(v[-21:-1])
            )
        elif name == "高旗形整理策略":
            v20 = v[-21:-1]
            if v20.size > 0 and np.any(np.isfinite(v20)) and paced_volume < np.nanmean(v20) * 0.6:
                min_l10 = np.nanmin(l[-10:]) if l[-10:].size > 0 else np.nan
                if min_l10 > 0 and np.nanmax(h[-10:]) / min_l10 < 1.15:
                    min_l40 = np.nanmin(l[-40:]) if l[-40:].size > 0 else np.nan
                    max_h40 = np.nanmax(h[-40:]) if h[-40:].size > 0 else np.nan
                    ok = min_l40 > 0 and max_h40 / min_l40 > 1.6 and min_l10 >= max_h40 * 0.8
        elif name == "涨停洗盘策略":
            ok = c[-3] > 0 and c[-2] >= c[-3] * lim_up_ratio and c[-1] < o[-1] and v[-1] > v[-2] * 2 and l[-1] >= c[-2]
        elif name == "上升趋势跌停反包":
            ok = c[-2] > 0 and ma20[-2] > ma60[-2] and c[-1] <= c[-2] * lim_dn_ratio and v[-1] > vol_ma20[-1] * 2

        if bool(ok):
            matched.append((name, reason))
    return matched


def indicators(frame):
    d = frame.copy()
    for n in (5, 10, 20, 25, 60):
        d[f"ma{n}"] = d.close.rolling(n).mean()
    d["rsi"] = charts._rsi_series(d.close, 14)
    ema12, ema26 = d.close.ewm(span=12, adjust=False).mean(), d.close.ewm(span=26, adjust=False).mean()
    d["macd"] = ema12 - ema26
    d["signal"] = d.macd.ewm(span=9, adjust=False).mean()
    d["k"], d["d"], _ = charts._kdj_series(d.high, d.low, d.close, 9)
    d["vol_ma5"] = d.volume.rolling(5).mean()
    d["vol_ma20"] = d.volume.rolling(20).mean()
    return d.dropna(subset=["ma25", "rsi", "macd", "signal", "k", "d"])


def screen(
    codes, frames, strategies, min_change, min_turn, max_turn,
    on_progress=None, window_start=None,
    exclude_st=True, exclude_gem_star=False, min_amount=0.0, st_by_code=None,
    last_bar_complete=True, volume_fraction=1.0, cache_features=True,
):
    rows = []
    sparks = {}
    stats = {"ready": 0, "missing": 0, "short": 0, "filtered": 0, "missing_turn": 0, "missing_amount": 0}
    window_start_str = pd.Timestamp(window_start).strftime("%Y-%m-%d") if window_start is not None else None
    non_rps = [s for s in strategies if s != "RPS强势突破"]
    bull_strats = [s for s in non_rps if s not in _PULLBACK_STRATEGIES]
    pullback_strats = [s for s in non_rps if s in _PULLBACK_STRATEGIES]
    need_rps = "RPS强势突破" in strategies
    allow_missing_turn = min_turn <= 0 and max_turn >= 100
    min_amt_yuan = float(min_amount) * 1e8 if min_amount and min_amount > 0 else 0.0

    def _emit(ratio, stage, detail, hits=0, scanned=0, total=0):
        if on_progress:
            on_progress(ratio, stage=stage, detail=detail, hits=hits, scanned=scanned, total=total)

    def _record_spark(code, close_arr):
        if code not in sparks:
            tail = close_arr[-20:]
            sparks[code] = [round(float(v), 2) for v in tail if np.isfinite(v)]

    def _append_row(strategy, code, name, last_close, last_pct, last_turn, last_amt, reason):
        rows.append({
            "策略": strategy, "代码": code, "名称": name,
            "收盘": last_close, "涨跌幅%": last_pct,
            "换手率%": last_turn if not np.isnan(last_turn) else float("nan"),
            "成交额(亿)": round(last_amt / 1e8, 2) if not np.isnan(last_amt) else float("nan"),
            "信号说明": reason,
        })

    def run():
        rps_pool = {}
        total_codes = max(1, len(codes))
        last_tick = 0.0
        for i, (code, name) in enumerate(codes, 1):
            is_st = st_by_code.get(code) if st_by_code is not None else None
            if is_st is None:
                is_st = "ST" in str(name).upper()
            if exclude_st and is_st:
                stats["filtered"] += 1
                continue
            if exclude_gem_star and _is_gem_or_star(code):
                stats["filtered"] += 1
                continue
            item = frames.get(code)
            # 同一套校验同时覆盖 DataFrame 和本地只读行情数组；只有后者允许缓存指标。
            frame = isinstance(item, pd.DataFrame)
            if item is None or (frame and item.empty):
                stats["missing"] += 1
                continue
            if frame:
                dates = item["date"].to_numpy()
                o, h, l, c, v, amt, t, pct = (
                    np.where(np.isfinite(a), a, np.nan)
                    for a in (
                        item[k].to_numpy(dtype=np.float64) for k in
                        ("open", "high", "low", "close", "volume", "amount", "turn", "pctChg")
                    )
                )
                source = item["turn_source"].iloc[-1] if "turn_source" in item else None
                last_turn = float(t[-1]) if isinstance(source, str) and source.strip() else math.nan
            else:
                dates, o, h, l, c, v, amt, t, pct = item
                last_turn = float(t[-1]) if len(t) else math.nan
            if not len(c) or (window_start_str is not None and str(dates[-1])[:10] < window_start_str):
                stats["missing"] += 1
            elif len(c) < MIN_SCREEN_BARS:
                stats["short"] += 1
            elif not (0 < v[-1] < math.inf and 0 < l[-1] <= c[-1] <= h[-1] < math.inf
                      and l[-1] <= o[-1] <= h[-1]):
                stats["missing"] += 1
            else:
                stats["ready"] += 1
                last_close = float(c[-1])
                if not allow_missing_turn and np.isnan(last_turn):
                    stats["missing_turn"] += 1
                last_pct = float(pct[-1])
                last_amt = float(amt[-1])
                if min_amt_yuan > 0 and not math.isfinite(last_amt):
                    stats["missing_amount"] += 1
                if need_rps and len(c) >= 121:
                    rps_pool[code] = (name, c, h, last_close, last_turn, last_pct, last_amt)
                turn_ok = allow_missing_turn if np.isnan(last_turn) else min_turn <= last_turn <= max_turn
                pct_ok = math.isfinite(last_pct) and last_pct >= min_change
                pullback_pct_ok = math.isfinite(last_pct) and (min_change == 0.0 or last_pct >= min_change)
                amt_ok = min_amt_yuan <= 0.0 or (math.isfinite(last_amt) and last_amt >= min_amt_yuan)
                active_strats = (bull_strats if pct_ok else []) + (pullback_strats if pullback_pct_ok else [])
                if active_strats and turn_ok and amt_ok:
                    feat = (_fast_indicators_np(o, h, l, c, v, amt, pct) if frame
                            else _cached_indicators(code, item) if cache_features
                            else _fast_indicators_np(o, h, l, c, v, amt, pct))
                    if feat is not None:
                        limits = _strategy_limit_context(code, "ST" if is_st else "", dates, pct)
                        for strategy, reason in _eval_strategies_np(feat, active_strats, pattern_bars=(h, l, c, v),
                                                                   last_bar_complete=last_bar_complete,
                                                                   volume_fraction=volume_fraction, **limits):
                            _record_spark(code, c)
                            _append_row(strategy, code, name, last_close, last_pct, last_turn, last_amt, reason)

            now = time.monotonic()
            if i == total_codes or i % 500 == 0 or (now - last_tick) >= 0.25:
                last_tick = now
                pct_done = 0.22 + 0.72 * (i / total_codes)
                _emit(
                    pct_done,
                    stage=2,
                    detail=f"正在极速计算指标与匹配策略（当前：{code} {name}）",
                    hits=len(rows),
                    scanned=i,
                    total=total_codes,
                )

        if rps_pool:
            _emit(0.96, stage=3, detail=f"正在对 {len(rps_pool):,} 只标的执行 120 日 RPS 相对强度排名…",
                  hits=len(rows), scanned=total_codes, total=total_codes)
            returns = pd.Series({
                code: vals[1][-1] / vals[1][-121] - 1.0
                for code, vals in rps_pool.items()
                if np.isfinite(vals[1][-1]) and np.isfinite(vals[1][-121]) and vals[1][-121] > 0
            })
            ranks = returns.rank(pct=True) * 100.0 if not returns.empty else pd.Series(dtype=float)
            for code, rank in ranks.items():
                if rank < 90:
                    continue
                name, c, h, last_close, last_turn, last_pct, last_amt = rps_pool[code]
                turn_ok = allow_missing_turn if np.isnan(last_turn) else min_turn <= last_turn <= max_turn
                pct_ok = math.isfinite(last_pct) and last_pct >= min_change
                amt_ok = min_amt_yuan <= 0.0 or (math.isfinite(last_amt) and last_amt >= min_amt_yuan)
                if pct_ok and turn_ok and amt_ok and last_close >= float(np.nanmax(h[-120:])) * 0.9:
                    _record_spark(code, c)
                    _append_row(
                        "RPS强势突破", code, name, last_close, last_pct, last_turn, last_amt,
                        f"本次扫描样本 RPS {rank:.1f}，收盘处于 120 日高点 90% 内",
                    )

        _emit(0.97, stage=3, detail="正在排序信号榜并生成迷你走势数据…",
              hits=len(rows), scanned=total_codes, total=total_codes)
        return pd.DataFrame(rows).sort_values("涨跌幅%", ascending=False).reset_index(drop=True) if rows else pd.DataFrame()

    result = run()
    stats["sparks"] = sparks
    return result, stats


def compute_forward_returns(result_df, signal_end_str):
    """若本地 SQLite 存在 signal_end_str 之后的交易日，快速统计各策略后续 5 日 / 10 日收益与胜率。"""
    if result_df is None or result_df.empty:
        return pd.DataFrame()
    # 以全市场的交易日定位截止日和 T+5/T+10。停牌或缺数不能拿个股的下一根 K 线代替。
    base_close = dict(result_df[["代码", "收盘"]].drop_duplicates("代码").itertuples(index=False, name=None))
    db._init_cache()
    ret5_map, ret10_map = {}, {}
    with db.connect(timeout=30) as conn:
        conn.execute("BEGIN")  # 日历和价格读取同一份 SQLite 快照。
        cutoff = conn.execute("SELECT MAX(date) FROM daily WHERE date <= ?", (signal_end_str,)).fetchone()[0]
        dates = [row[0] for row in conn.execute(
            "SELECT DISTINCT date FROM daily WHERE date > ? ORDER BY date LIMIT 10", (signal_end_str,))]
        if not cutoff or len(dates) < 5:
            return pd.DataFrame()
        for code, initial, day, close in conn.execute(
            "SELECT d.code, b.close, d.date, d.close FROM daily d "
            "JOIN daily b ON b.code=d.code AND b.date=? WHERE d.date IN (?,?) AND b.volume>0 AND d.volume>0",
            (cutoff, dates[4], dates[9] if len(dates) >= 10 else None),
        ):
            if (not isinstance(initial, (int, float)) or not math.isfinite(initial) or initial <= 0
                    or pd.isna(base_close.get(code)) or initial != base_close[code]
                    or not isinstance(close, (int, float)) or not math.isfinite(close) or close <= 0):
                continue
            returns = ret5_map if day == dates[4] else ret10_map
            returns[code] = (close / initial - 1.0) * 100.0
    if not ret5_map and not ret10_map:
        return pd.DataFrame()

    def _make_row(label, c_list):
        r5 = [ret5_map[c] for c in c_list if c in ret5_map]
        r10 = [ret10_map[c] for c in c_list if c in ret10_map]
        return {
            "策略": label,
            "样本数": len(c_list), "5日样本数": len(r5), "10日样本数": len(r10),
            "5日胜率%": round(sum(1 for v in r5 if v > 0) / len(r5) * 100.0, 1) if r5 else float("nan"),
            "5日均涨幅%": round(float(np.mean(r5)), 2) if r5 else float("nan"),
            "10日胜率%": round(sum(1 for v in r10 if v > 0) / len(r10) * 100.0, 1) if r10 else float("nan"),
            "10日均涨幅%": round(float(np.mean(r10)), 2) if r10 else float("nan"),
        }

    summary = []
    for strat, grp in result_df.groupby("策略", sort=False):
        summary.append(_make_row(strat, grp["代码"].unique().tolist()))

    # 额外统计多策略共振（≥2 / ≥3）标的的表现，方便直接对比共振是否提升胜率
    hit_counts = result_df.groupby("代码")["策略"].nunique()
    for min_hits, label in ((2, "★ 多策略共振 (≥2)"), (3, "★ 强共振 (≥3)")):
        res_codes = hit_counts[hit_counts >= min_hits].index.tolist()
        if res_codes:
            summary.append(_make_row(label, res_codes))
    return pd.DataFrame(summary)


def _format_tdx_ebk(codes):
    """导出通达信自定义板块 .ebk 格式：沪市 1+6位，深市 0+6位，北交所 2+6位。"""
    lines = []
    for code in dict.fromkeys(codes):
        if "." in code:
            mkt, sym = code.split(".", 1)
            prefix = {"sh": "1", "sz": "0", "bj": "2"}.get(mkt)
            if prefix is None:
                continue
            lines.append(f"{prefix}{sym}")
    return ("\r\n".join(lines) + "\r\n").encode("ascii", errors="ignore")


def _format_plain_codes(codes):
    """导出纯 6 位股票代码（适配主流看盘软件自选股批量粘贴导入）。"""
    syms = [code.split(".", 1)[1] if "." in code else code for code in dict.fromkeys(codes)]
    return "\n".join(syms)


def push_wechat(result, sendkey, strategy_names):
    """通过 Server酱把结果推送到绑定的微信。"""
    import re
    key = (sendkey or "").strip()
    if not key:
        raise ValueError("请先填写 Server酱 SendKey")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", key):
        raise ValueError("SendKey 格式无效，仅允许字母、数字、下划线或连字符")
    if result.empty:
        raise ValueError("当前没有可推送的选股结果")
    lines = [f"策略：{'、'.join(strategy_names)}", f"共 {len(result)} 条"]
    for _, row in result.head(50).iterrows():
        lines.append(f"{row['代码']} {row['名称']} 收盘 {row['收盘']:.2f} 涨跌 {row['涨跌幅%']:.2f}%")
    response = requests.post(
        f"https://sctapi.ftqq.com/{key}.send",
        data={"title": f"KLineRadar选股 {datetime.now(timezone(timedelta(hours=8))).date():%Y-%m-%d}", "desp": "\n".join(lines)},
        proxies={"http": None, "https": None, "all": None},
        timeout=15,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != 0:
        raise RuntimeError(payload.get("message", "Server酱推送失败"))
