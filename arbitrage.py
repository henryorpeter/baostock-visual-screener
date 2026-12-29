"""A-share practical arbitrage & high-edge opportunity engines:
1. 14:30 Tail-Buy Overnight Arbitrage Radar (尾盘精选雷达)
2. Limit-Up Leader -> Same-Theme Elastic Catch-Up Scanner (龙头涨停同题材补涨)
3. Convertible Bond Stock-Bond Linkage T+0 & Double-Low Ranking (可转债债股联动 + 双低榜)
"""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from functools import lru_cache
import logging
import math
import re
import sqlite3
import statistics
import threading
import time

import db
import sync

_CHINA_TZ = sync._CHINA_TZ

_TAIL_LOCK = threading.Lock()
_TAIL_CACHE = OrderedDict()  # (mode, exclude_kcb) -> (mono, payload)

_CATCHUP_LOCK = threading.Lock()
_CATCHUP_CACHE = {}  # "default" -> (mono, payload)
_THEME_MEM_LOCK = threading.Lock()
_THEME_MEM_CACHE = OrderedDict()  # theme -> (mono, set[str])

_CB_CAT_LOCK = threading.Lock()
_CB_CAT_CACHE = (0.0, [])  # (mono, list[dict])
_CB_LIVE_LOCK = threading.Lock()
_CB_LIVE_CACHE = (0.0, None)  # (mono, payload)


def _is_live_session(now=None):
    dt = now or sync._quote_now()
    hm = dt.strftime("%H:%M")
    return dt.weekday() < 5 and "09:15" <= hm <= "15:05"


def _ttl(live_sec=15.0, closed_sec=120.0):
    return live_sec if _is_live_session() else closed_sec


def _finite(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _round_or_none(val, ndigits=2):
    v = _finite(val)
    return round(v, ndigits) if v is not None else None


def _is_20cm(code):
    return isinstance(code, str) and code.startswith(("sz.30", "sh.68"))


def _board_tag(code):
    if not isinstance(code, str):
        return "主板"
    if code.startswith("sz.30"):
        return "创业20cm"
    if code.startswith("sh.68"):
        return "科创20cm"
    return "主板"


def _stock_vwap(q):
    amt = _finite(q.get("amount"))
    vol = _finite(q.get("volume"))
    px = _finite(q.get("close"))
    if amt is None or vol is None or px is None or vol <= 0 or px <= 0:
        return None
    vw = amt / vol
    return vw if (0.5 * px <= vw <= 2.0 * px) else None


def _outer_ratio(q):
    out_v = _finite(q.get("outer_vol"))
    in_v = _finite(q.get("inner_vol"))
    if out_v is None or in_v is None or (out_v + in_v) <= 0:
        return None
    return (out_v / (out_v + in_v)) * 100.0


def _float_cap_yi(q):
    cap = _finite(q.get("float_market_cap"))
    if cap is not None and cap > 0:
        return round(cap / 1e8, 1), False
    amt = _finite(q.get("amount"))
    turn = _finite(q.get("turn"))
    if amt is not None and turn is not None and amt > 0 and turn > 0.05:
        return round((amt / (turn / 100.0)) / 1e8, 1), True
    return None, False


# ==================== 1. 14:30 尾盘精选雷达 ====================

@lru_cache(maxsize=4)
def _tail_history_stats(db_path, cache_ver, before_day):
    """一次 SQL 批量计算全市场近 20 日均价、5 日均价、20 日高点与 5 日均量（不含当日）。"""
    stats = {}
    try:
        with db.connect(timeout=3) as conn:
            dates = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT date FROM daily WHERE date < ? ORDER BY date DESC LIMIT 20",
                    (before_day,),
                ).fetchall()
            ]
            if not dates:
                return stats
            date_rank = {d: idx for idx, d in enumerate(dates)}
            marks = ",".join("?" for _ in dates)
            buckets = {}
            for code, dt_s, cl, vol, hi in conn.execute(
                f"SELECT code, date, close, volume, high FROM daily WHERE date IN ({marks})",
                dates,
            ):
                rank = date_rank.get(dt_s)
                if rank is None:
                    continue
                cl_f, vol_f, hi_f = _finite(cl), _finite(vol), _finite(hi)
                if cl_f is None or cl_f <= 0:
                    continue
                buckets.setdefault(code, []).append((rank, cl_f, vol_f or 0.0, hi_f or cl_f))
        for code, rows in buckets.items():
            rows.sort(key=lambda x: x[0])
            c5 = [r[1] for r in rows[:5]]
            v5 = [r[2] for r in rows[:5] if r[2] > 0]
            c20 = [r[1] for r in rows[:20]]
            h20 = [r[3] for r in rows[:20]]
            stats[code] = {
                "ma5": sum(c5) / len(c5) if c5 else None,
                "ma20": sum(c20) / len(c20) if c20 else None,
                "high20": max(h20) if h20 else None,
                "avg_vol5": sum(v5) / len(v5) if v5 else None,
                "days": len(rows),
            }
    except sqlite3.Error:
        logging.warning("尾盘历史统计查询失败", exc_info=True)
    return stats


def _cached_hot_sector_map():
    """非阻塞读取已缓存的主线龙头涨停板块，绝不拖慢尾盘扫描。"""
    sector_by_code = {}
    hot_sectors = set()
    try:
        with sync._LEADERS_LOCK:
            cached = sync._LEADERS_CACHE.get(5) or sync._LEADERS_CACHE.get(1)
        if cached and isinstance(cached[1], dict):
            res = cached[1]
            for s in res.get("sectors") or []:
                if (s.get("zt_cnt") or 0) >= 2 and s.get("sector"):
                    hot_sectors.add(str(s["sector"]))
            for it in res.get("items") or []:
                c = it.get("code")
                sec = it.get("sector")
                if c and sec:
                    sector_by_code[c] = str(sec)
    except Exception:
        pass
    return hot_sectors, sector_by_code


def _score_tail_candidates(snaps, hist_map, *, mode="standard", exclude_kcb=False, hot_sectors=None, profile_map=None):
    """纯函数：根据实时全市场快照与 20 日历史特征筛选并打分尾盘套利池。"""
    relaxed = mode == "relaxed"
    hot_sectors = hot_sectors or set()
    profile_map = profile_map or {}
    items = []
    scanned = 0

    for code, q in (snaps or {}).items():
        if not isinstance(q, dict):
            continue
        if exclude_kcb and code.startswith("sh.68"):
            continue
        if q.get("is_delisted") or str(q.get("isST") or "0") == "1":
            continue
        name = str(q.get("name") or "").strip()
        if "ST" in name.upper() or "退" in name:
            continue

        px = _finite(q.get("close"))
        prev_c = _finite(q.get("prev_close"))
        hi = _finite(q.get("high"))
        lo = _finite(q.get("low"))
        op = _finite(q.get("open"))
        pct = _finite(q.get("pctChg"))
        turn = _finite(q.get("turn"))
        amt = _finite(q.get("amount"))
        vol = _finite(q.get("volume"))
        if None in (px, prev_c, hi, lo, op, pct, turn, amt, vol):
            continue
        if px <= 0 or prev_c <= 0 or vol <= 0 or amt <= 0:
            continue
        scanned += 1

        # 剔除已封涨停（买不进）
        lu = _finite(q.get("limit_up"))
        if lu is not None and lu > 0 and px >= lu - 0.005:
            continue

        is20 = _is_20cm(code)
        min_pct = 1.0 if relaxed else 1.8
        max_pct = (11.5 if is20 else 8.0) if relaxed else (8.5 if is20 else 6.5)
        if not (min_pct <= pct <= max_pct):
            continue

        amt_yi = amt / 1e8
        if amt_yi < (0.8 if relaxed else 1.2):
            continue
        if not ((2.0 if relaxed else 3.0) <= turn <= (25.0 if relaxed else 20.0)):
            continue

        vw = _stock_vwap(q)
        if vw is None or vw <= 0:
            continue
        vwap_bias = ((px / vw) - 1.0) * 100.0
        if vwap_bias < (-0.35 if relaxed else 0.0):
            continue

        span = hi - lo
        close_pos = ((px - lo) / span * 100.0) if span > 1e-6 else (100.0 if px >= prev_c else 50.0)
        if close_pos < (60.0 if relaxed else 70.0):
            continue

        out_r = _outer_ratio(q)
        if not relaxed and out_r is not None and out_r < 50.0:
            continue

        h = hist_map.get(code) or {}
        avg_v5 = h.get("avg_vol5")
        vol_ratio = (vol / avg_v5) if (avg_v5 and avg_v5 > 0) else None
        if not relaxed and vol_ratio is not None and vol_ratio < 1.05:
            continue

        ma5, ma20, high20 = h.get("ma5"), h.get("ma20"), h.get("high20")
        above_ma5 = bool(ma5 and px >= ma5)
        above_ma20 = bool(ma20 and px >= ma20)
        near_breakout = bool(high20 and high20 > 0 and px >= high20 * 0.985)
        # 剔除暴涨远离 20 日线过热的末端追高风险
        if ma20 and ma20 > 0 and px > ma20 * 1.28:
            continue

        float_yi, cap_est = _float_cap_yi(q)
        prof = profile_map.get(code) or {}
        industry = str(prof.get("industry") or "").strip()
        hot_theme = bool(industry and any(industry in hs or hs in industry for hs in hot_sectors))

        # 多维综合评分（满分 100）
        score = 48.0
        # 1. 收盘强度（贴近当日高点不留上影）
        score += min(14.0, max(0.0, (close_pos - 60.0) * 0.35))
        # 2. 站稳全天均价优势
        score += min(10.0, max(0.0, vwap_bias * 4.0))
        # 3. 黄金涨幅区间加分（主板 2.5%~5.0%，20cm 3.5%~7.0%）
        sweet_lo, sweet_hi = (3.5, 7.0) if is20 else (2.5, 5.2)
        if sweet_lo <= pct <= sweet_hi:
            score += 8.0
        # 4. 放量温和倍增
        if vol_ratio is not None:
            if 1.2 <= vol_ratio <= 3.0:
                score += 9.0
            elif vol_ratio > 3.0:
                score += 5.0
            elif vol_ratio >= 1.05:
                score += 3.0
        # 5. 主动外盘占优
        if out_r is not None and out_r >= 52.0:
            score += min(9.0, (out_r - 50.0) * 0.45)
        # 6. 均线多头与突破加分
        if above_ma5 and above_ma20:
            score += 6.0
        if near_breakout:
            score += 6.0
        if hot_theme:
            score += 5.0
        if float_yi is not None and 20.0 <= float_yi <= 220.0:
            score += 4.0
        score = round(min(99.0, max(1.0, score)), 1)

        tags = []
        if vwap_bias >= 0.3:
            tags.append("站稳均价")
        if close_pos >= 85.0:
            tags.append("光头强势")
        if vol_ratio is not None and vol_ratio >= 1.3:
            tags.append(f"放量{vol_ratio:.1f}x")
        if out_r is not None and out_r >= 55.0:
            tags.append("外盘抢筹")
        if near_breakout:
            tags.append("近20日突破")
        elif above_ma5 and above_ma20:
            tags.append("多头顺势")
        if hot_theme:
            tags.append("热点助攻")
        if is20:
            tags.append("20cm弹性")

        items.append({
            "code": code,
            "name": name,
            "board": _board_tag(code),
            "industry": industry,
            "price": round(px, 2),
            "pctChg": round(pct, 2),
            "vwap": round(vw, 2),
            "vwap_bias_pct": round(vwap_bias, 2),
            "close_pos_pct": round(close_pos, 1),
            "turn": round(turn, 2),
            "amt_yi": round(amt_yi, 2),
            "vol_ratio": round(vol_ratio, 2) if vol_ratio is not None else None,
            "outer_ratio": round(out_r, 1) if out_r is not None else None,
            "float_cap_yi": float_yi,
            "cap_estimated": cap_est,
            "score": score,
            "tags": tags[:4],
            "quote_date": q.get("date"),
            "quote_time": str(q.get("quote_ts") or "")[8:14],
        })

    items.sort(key=lambda x: (-x["score"], -x["amt_yi"], x["code"]))
    return items[:40], scanned


def fetch_tail_buy_radar(mode="standard", exclude_kcb=False, force=False):
    """14:30 尾盘精选雷达：全市场实时扫描隔夜套利高胜率候选池。"""
    mode = "relaxed" if str(mode).strip().lower() == "relaxed" else "standard"
    exclude_kcb = bool(exclude_kcb)
    cache_key = (mode, exclude_kcb)
    now_mono = time.monotonic()
    ttl = _ttl(15.0, 120.0)
    if not force:
        with _TAIL_LOCK:
            hit = _TAIL_CACHE.get(cache_key)
            if hit is not None and (now_mono - hit[0]) < ttl:
                _TAIL_CACHE.move_to_end(cache_key)
                return hit[1]

    now_dt = sync._quote_now()
    today_s = now_dt.date().isoformat()
    hm = now_dt.strftime("%H:%M")
    codes = sync._leader_universe(today_s)
    if not codes:
        return {"available": False, "error": "股票池尚未初始化，请先同步基础行情", "items": []}

    snaps = sync._leader_quotes(codes, today_s, force=force)
    if not snaps:
        return {"available": False, "error": "暂未获取到全市场实时快照，请稍后重试", "items": []}

    # 识别实际有效行情日（周末/盘前自动落到最近交易日）
    dates = [q.get("date") for q in snaps.values() if isinstance(q, dict) and q.get("date")]
    trade_date = max(dates) if dates else today_s
    day_snaps = {c: q for c, q in snaps.items() if isinstance(q, dict) and q.get("date") == trade_date}

    hist_map = _tail_history_stats(str(db.CACHE_DB), db._cache_version(), trade_date)
    hot_sectors, _ = _cached_hot_sector_map()
    try:
        profile_map = db.stock_profiles_get(list(day_snaps.keys()), max_age_days=30) or {}
    except Exception:
        profile_map = {}

    items, scanned = _score_tail_candidates(
        day_snaps,
        hist_map,
        mode=mode,
        exclude_kcb=exclude_kcb,
        hot_sectors=hot_sectors,
        profile_map=profile_map,
    )

    is_golden = now_dt.weekday() < 5 and "14:25" <= hm <= "15:00" and trade_date == today_s
    is_live = _is_live_session(now_dt) and trade_date == today_s
    if is_golden:
        phase_label = "14:25–15:00 黄金尾盘窗口"
        phase_tone = "golden"
    elif is_live:
        phase_label = f"盘中实时预演 ({hm}) · 建议 14:25 后锁定"
        phase_tone = "live"
    else:
        phase_label = f"{trade_date} 盘后尾盘复盘样本"
        phase_tone = "closed"

    res = {
        "available": True,
        "mode": mode,
        "exclude_kcb": exclude_kcb,
        "trade_date": trade_date,
        "is_live": is_live,
        "is_golden_window": is_golden,
        "phase_label": phase_label,
        "phase_tone": phase_tone,
        "scanned_count": scanned,
        "matched_count": len(items),
        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
        "items": items,
    }
    with _TAIL_LOCK:
        _TAIL_CACHE[cache_key] = (time.monotonic(), res)
        _TAIL_CACHE.move_to_end(cache_key)
        while len(_TAIL_CACHE) > 8:
            _TAIL_CACHE.popitem(last=False)
    return res


# ==================== 2. 龙头涨停 → 同题材弹性补涨 ====================

def _cached_theme_members(themes):
    """缓存 15 分钟题材成分股，避免盘中高频刷新重复拉取同花顺题材目录。"""
    if not themes:
        return {}
    now_m = time.monotonic()
    out = {}
    missing = []
    with _THEME_MEM_LOCK:
        for t in themes:
            hit = _THEME_MEM_CACHE.get(t)
            if hit is not None and (now_m - hit[0]) < 900.0:
                _THEME_MEM_CACHE.move_to_end(t)
                out[t] = hit[1]
            else:
                missing.append(t)
    if missing:
        fetched = sync._leader_theme_members(missing) or {}
        with _THEME_MEM_LOCK:
            for t in missing:
                mset = fetched.get(t)
                if mset:
                    _THEME_MEM_CACHE[t] = (time.monotonic(), set(mset))
                    _THEME_MEM_CACHE.move_to_end(t)
                    out[t] = set(mset)
            while len(_THEME_MEM_CACHE) > 120:
                _THEME_MEM_CACHE.popitem(last=False)
    return out


def _score_catchup_group(theme_name, leaders_list, member_codes, snaps, active_zt_codes):
    """纯函数：为单个涨停题材筛选未涨停、小流通盘、放量启动的补涨弹性股。"""
    candidates = []
    for code in member_codes:
        if code in active_zt_codes:
            continue
        q = snaps.get(code)
        if not isinstance(q, dict) or q.get("is_delisted") or str(q.get("isST") or "0") == "1":
            continue
        name = str(q.get("name") or "").strip()
        if "ST" in name.upper() or "退" in name:
            continue

        px = _finite(q.get("close"))
        pct = _finite(q.get("pctChg"))
        turn = _finite(q.get("turn"))
        amt = _finite(q.get("amount"))
        lu = _finite(q.get("limit_up"))
        if None in (px, pct, turn, amt) or px <= 0 or amt <= 0:
            continue
        if lu is not None and lu > 0 and px >= lu - 0.005:
            continue  # 已经封板，不属于补涨候选

        amt_yi = amt / 1e8
        is20 = _is_20cm(code)
        if pct < 0.8 or amt_yi < 0.5 or turn < 2.0:
            continue
        # 剔除几乎封板只剩 0.8% 空间没有套利赔率的
        dist_lu = ((lu / px) - 1.0) * 100.0 if (lu is not None and lu > px) else None
        if dist_lu is not None and dist_lu < 0.8:
            continue

        vw = _stock_vwap(q)
        vwap_bias = ((px / vw) - 1.0) * 100.0 if (vw and vw > 0) else 0.0
        out_r = _outer_ratio(q)
        float_yi, cap_est = _float_cap_yi(q)

        # 弹性补涨评分（偏好：小中流通盘 + 20cm弹性 + 站稳均价 + 适中涨幅留有冲板空间 + 主动买盘）
        score = 45.0
        if is20:
            score += 12.0
        if float_yi is not None:
            if float_yi <= 60.0:
                score += 15.0
            elif float_yi <= 150.0:
                score += 10.0
            elif float_yi <= 300.0:
                score += 4.0
        sweet_lo, sweet_hi = (3.0, 12.5) if is20 else (2.0, 6.8)
        if sweet_lo <= pct <= sweet_hi:
            score += 11.0
        elif pct > sweet_hi:
            score += 5.0
        else:
            score += 4.0
        if vwap_bias >= 0.0:
            score += min(9.0, 3.0 + vwap_bias * 2.5)
        if out_r is not None and out_r >= 52.0:
            score += min(9.0, (out_r - 50.0) * 0.45)
        if amt_yi >= 2.0:
            score += 4.0
        score = round(min(99.0, score), 1)

        tags = []
        if is20:
            tags.append("20cm弹性")
        if float_yi is not None and float_yi <= 80.0:
            tags.append(f"小盘{float_yi:.0f}亿")
        if vwap_bias >= 0.2:
            tags.append("站稳均价")
        if out_r is not None and out_r >= 55.0:
            tags.append("主动抢筹")
        if dist_lu is not None and dist_lu >= 3.0:
            tags.append(f"距板+{dist_lu:.1f}%")

        candidates.append({
            "code": code,
            "name": name,
            "theme": theme_name,
            "board": _board_tag(code),
            "is_20cm": is20,
            "price": round(px, 2),
            "pctChg": round(pct, 2),
            "dist_limit_pct": round(dist_lu, 1) if dist_lu is not None else None,
            "vwap_bias_pct": round(vwap_bias, 2),
            "turn": round(turn, 2),
            "amt_yi": round(amt_yi, 2),
            "float_cap_yi": float_yi,
            "cap_estimated": cap_est,
            "outer_ratio": round(out_r, 1) if out_r is not None else None,
            "score": score,
            "tags": tags[:4],
        })

    candidates.sort(key=lambda x: (-x["score"], -x["pctChg"], x["code"]))
    return candidates[:8]


def fetch_limit_catchup(force=False):
    """龙头涨停 → 同题材弹性补涨扫描器。"""
    now_mono = time.monotonic()
    ttl = _ttl(15.0, 120.0)
    if not force:
        with _CATCHUP_LOCK:
            hit = _CATCHUP_CACHE.get("default")
            if hit is not None and (now_mono - hit[0]) < ttl:
                return hit[1]

    leaders = sync.fetch_market_leaders(force=force, days=5)
    if not isinstance(leaders, dict) or not leaders.get("items"):
        return {"available": False, "error": "暂未获取到当日涨停龙头池，请稍后刷新", "groups": [], "top_picks": []}

    trade_date = leaders.get("trade_date") or sync._quote_now().date().isoformat()
    items = leaders.get("items") or []
    active_items = [it for it in items if it.get("latest_zt") or it.get("today_zt")]
    active_zt_codes = {it["code"] for it in active_items if it.get("code")}
    by_code = {it["code"]: it for it in active_items if it.get("code")}

    # 选取当日有涨停股的前 10 大活跃题材
    raw_themes = leaders.get("themes") or []
    selected_themes = []
    for t in raw_themes:
        t_name = str(t.get("theme") or "").strip()
        if not t_name:
            continue
        t_leaders = [by_code[c] for c in (t.get("member_codes") or []) if c in by_code]
        if not t_leaders:
            continue
        t_leaders.sort(key=lambda x: (-int(x.get("current_lbc") or 0), -float(x.get("amt_yi") or 0)))
        selected_themes.append({
            "theme": t_name,
            "is_mainline": bool(t.get("is_mainline")),
            "zt_cnt": len(t_leaders),
            "max_lbc": max((int(x.get("current_lbc") or 1) for x in t_leaders), default=1),
            "leaders": t_leaders[:6],
        })
    selected_themes.sort(key=lambda x: (-int(x["is_mainline"]), -x["zt_cnt"], -x["max_lbc"], x["theme"]))
    selected_themes = selected_themes[:10]

    theme_names = [g["theme"] for g in selected_themes]
    members_map = _cached_theme_members(theme_names)

    # 合并全部题材未涨停成分股，一次并发拉取实时快照
    need_codes = set()
    for t_name in theme_names:
        for c in members_map.get(t_name) or ():
            if c not in active_zt_codes and re.fullmatch(r"(?:sh\.(?:60|68)|sz\.(?:00|30))\d{4}", c):
                need_codes.add(c)
    snaps = sync._leader_quotes(need_codes, trade_date, force=force) if need_codes else {}

    groups = []
    top_picks = []
    seen_top = set()
    for g in selected_themes:
        t_name = g["theme"]
        m_codes = members_map.get(t_name) or set()
        catchups = _score_catchup_group(t_name, g["leaders"], m_codes, snaps, active_zt_codes)
        leader_briefs = [
            {
                "code": it["code"],
                "name": it.get("name") or it["code"],
                "lbc": int(it.get("current_lbc") or 1),
                "board_label": f"{int(it.get('current_lbc') or 1)}板" if int(it.get("current_lbc") or 1) >= 2 else "首板",
                "price": _round_or_none(it.get("close"), 2),
                "amt_yi": _round_or_none(it.get("amt_yi"), 2),
                "turn": _round_or_none(it.get("turn"), 1),
                "seal_time": it.get("seal_time") or "",
            }
            for it in g["leaders"]
        ]
        groups.append({
            "theme": t_name,
            "is_mainline": g["is_mainline"],
            "zt_cnt": g["zt_cnt"],
            "max_lbc": g["max_lbc"],
            "member_total": len(m_codes),
            "leaders": leader_briefs,
            "catchups": catchups,
        })
        for cand in catchups[:2]:
            if cand["code"] not in seen_top:
                seen_top.add(cand["code"])
                top_picks.append({
                    **cand,
                    "lead_name": leader_briefs[0]["name"] if leader_briefs else "",
                    "lead_lbc": leader_briefs[0]["board_label"] if leader_briefs else "",
                })

    groups.sort(key=lambda g: (-int(bool(g["catchups"])), -int(g["is_mainline"]), -g["zt_cnt"], -g["max_lbc"], g["theme"]))
    top_picks.sort(key=lambda x: (-x["score"], -x["pctChg"]))
    res = {
        "available": True,
        "trade_date": trade_date,
        "is_live": _is_live_session() and trade_date == sync._quote_now().date().isoformat(),
        "total_zt": len(active_zt_codes),
        "theme_count": len(groups),
        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
        "top_picks": top_picks[:15],
        "groups": groups,
    }
    with _CATCHUP_LOCK:
        _CATCHUP_CACHE["default"] = (time.monotonic(), res)
    return res


# ==================== 3. 可转债 · 债股联动 T+0 + 双低轮动榜 ====================

def _bond_prefix(bond_code):
    c = str(bond_code or "").strip()
    if c.startswith(("11", "13")):
        return f"sh.{c}"
    if c.startswith("12"):
        return f"sz.{c}"
    return ""


def _stock_prefix(stock_code):
    c = str(stock_code or "").strip()
    if not re.fullmatch(r"\d{6}", c):
        return ""
    if c.startswith(("60", "68")):
        return f"sh.{c}"
    if c.startswith(("00", "30")):
        return f"sz.{c}"
    return ""


def _fetch_cbond_catalog(force=False):
    """拉取同花顺全量可转债目录（含最新修正转股价、剩余规模、到期日），缓存 6 小时。"""
    global _CB_CAT_CACHE
    now_m = time.monotonic()
    with _CB_CAT_LOCK:
        if not force and _CB_CAT_CACHE[1] and (now_m - _CB_CAT_CACHE[0]) < 21600.0:
            return _CB_CAT_CACHE[1]

    url = "https://data.10jqka.com.cn/ipo/kzz/"
    try:
        r = sync._http_session().get(
            url,
            headers={"Referer": "https://data.10jqka.com.cn/", "User-Agent": "Mozilla/5.0"},
            timeout=8.0,
        )
        r.raise_for_status()
        payload = r.json()
    except Exception:
        logging.warning("同花顺可转债目录拉取失败", exc_info=True)
        with _CB_CAT_LOCK:
            return _CB_CAT_CACHE[1]

    today_s = sync._quote_now().date().isoformat()
    raw_list = payload.get("list") if isinstance(payload, dict) else []
    catalog = []
    seen = set()
    for row in raw_list or []:
        if not isinstance(row, dict):
            continue
        b_num = str(row.get("bond_code") or "").strip()
        s_num = str(row.get("code") or "").strip()
        b_code = _bond_prefix(b_num)
        s_code = _stock_prefix(s_num)
        if not b_code or not s_code or b_code in seen:
            continue
        list_dt = str(row.get("listing_date") or "").strip()[:10]
        exp_dt = str(row.get("expire_date") or "").strip()[:10]
        if not list_dt or list_dt > today_s:
            continue
        if exp_dt and exp_dt <= today_s:
            continue
        conv_p = _finite(row.get("price"))
        if conv_p is None or conv_p <= 0:
            continue
        remain_yi = _finite(row.get("quota"))
        issue_yi = _finite(row.get("issue_total"))
        seen.add(b_code)
        catalog.append({
            "bond_code": b_code,
            "bond_num": b_num,
            "bond_name": str(row.get("bond_name") or b_num).strip(),
            "stock_code": s_code,
            "stock_num": s_num,
            "stock_name": str(row.get("name") or s_num).strip(),
            "convert_price": round(conv_p, 3),
            "remain_yi": round(remain_yi, 2) if (remain_yi is not None and remain_yi > 0) else (round(issue_yi, 2) if issue_yi else None),
            "listing_date": list_dt,
            "expire_date": exp_dt,
        })

    if catalog:
        with _CB_CAT_LOCK:
            _CB_CAT_CACHE = (time.monotonic(), catalog)
    return catalog


def _fetch_cb_qt_snapshots(bond_codes):
    """复用腾讯 qt.gtimg.cn 长连接并发批量拉取全部可转债实时行情（每批 200 只，~150ms）。"""
    batches = [bond_codes[i:i + 200] for i in range(0, len(bond_codes), 200)]

    def _one(batch):
        syms = [f"{c[:2]}{c[3:]}" for c in batch]
        url = "https://qt.gtimg.cn/q=" + ",".join(syms)
        r = sync._http_session().get(url, timeout=4.0)
        r.raise_for_status()
        r.encoding = "gbk"
        out = {}
        req_set = set(syms)
        for sym, body in re.findall(r'v_((?:sh|sz)\d{6})="([^"]*)"', r.text):
            if sym not in req_set:
                continue
            parts = body.split("~")
            if len(parts) < 39:
                continue
            ts = parts[30].strip()
            if len(ts) < 8 or not ts[:8].isdigit():
                continue
            status_flag = parts[40].strip() if len(parts) > 40 else ""
            if status_flag == "D":
                continue
            px = _finite(parts[3])
            prev_c = _finite(parts[4])
            pct = _finite(parts[32])
            hi = _finite(parts[33])
            lo = _finite(parts[34])
            amt_wan = _finite(parts[37])
            turn = _finite(parts[38])
            if px is None or px <= 0 or prev_c is None or prev_c <= 0 or pct is None:
                continue
            code = f"{sym[:2]}.{sym[2:]}"
            out[code] = {
                "code": code,
                "name": parts[1].strip(),
                "date": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}",
                "quote_time": f"{ts[8:10]}:{ts[10:12]}:{ts[12:14]}" if len(ts) >= 14 else "",
                "price": round(px, 3),
                "prev_close": round(prev_c, 3),
                "pctChg": round(pct, 2),
                "high": round(hi, 3) if hi is not None else None,
                "low": round(lo, 3) if lo is not None else None,
                "amt_yi": round((amt_wan or 0.0) / 10000.0, 3),
                "turn": round(turn, 2) if turn is not None else None,
            }
        return out

    merged = {}
    if not batches:
        return merged
    with ThreadPoolExecutor(max_workers=min(6, len(batches))) as pool:
        futs = [pool.submit(_one, b) for b in batches]
        for fut in as_completed(futs):
            try:
                merged.update(fut.result() or {})
            except Exception:
                logging.warning("可转债批量报价批次失败", exc_info=True)
    return merged


def _build_cbond_rankings(catalog, bond_snaps, stock_snaps, today_dt):
    """纯函数：融合转债条款 + 债股双边实时快照，产出债股联动、双低轮动、活跃强债三榜单。"""
    dates = [b.get("date") for b in bond_snaps.values() if isinstance(b, dict) and b.get("date")]
    latest_date = max(dates) if dates else today_dt.isoformat()
    rows = []

    for meta in catalog:
        b = bond_snaps.get(meta["bond_code"])
        s = stock_snaps.get(meta["stock_code"])
        if not b or not s:
            continue
        # 严密过滤已强赎/退市/停牌僵尸债：必须是最新交易日且有实际成交额
        if b.get("date") != latest_date or (b.get("amt_yi") or 0.0) <= 0:
            continue
        s_px = _finite(s.get("close"))
        s_pct = _finite(s.get("pctChg"))
        if s_px is None or s_px <= 0 or s_pct is None or s.get("is_delisted"):
            continue

        conv_p = meta["convert_price"]
        b_px = b["price"]
        b_pct = b["pctChg"]
        conv_val = (100.0 * s_px) / conv_p
        if conv_val <= 0:
            continue
        prem_rt = ((b_px / conv_val) - 1.0) * 100.0
        double_low = b_px + prem_rt
        lag_pct = s_pct - b_pct

        s_lu = _finite(s.get("limit_up"))
        s_sealed = bool(s_lu and s_lu > 0 and s_px >= s_lu - 0.005)
        s_near_lu = bool(s_lu and s_lu > s_px and not s_sealed and ((s_lu / s_px) - 1.0) * 100.0 <= 2.5)
        s_amt_yi = round((_finite(s.get("amount")) or 0.0) / 1e8, 2)

        years_left = None
        if meta.get("expire_date"):
            try:
                exp_d = date.fromisoformat(meta["expire_date"])
                years_left = round(max(0.0, (exp_d - today_dt).days / 365.0), 2)
            except ValueError:
                years_left = None

        s_name = str(s.get("name") or meta["stock_name"]).strip()
        is_distressed = ("ST" in s_name.upper()) or b_px < 75.0

        signal = ""
        signal_tone = "neutral"
        if is_distressed:
            signal = "ST/低价风险"
            signal_tone = "neutral"
        elif s_sealed and b_pct < 16.0:
            signal = "正股涨停·T+0联动"
            signal_tone = "hot"
        elif s_near_lu and lag_pct >= 1.5:
            signal = "正股冲板·滞涨套利"
            signal_tone = "hot"
        elif s_pct >= 4.0 and lag_pct >= 2.0 and prem_rt <= 40.0:
            signal = "正股领涨·跟涨窗口"
            signal_tone = "up"
        elif b_px <= 122.0 and prem_rt <= 22.0 and (years_left is None or years_left >= 0.5):
            signal = "优质双低"
            signal_tone = "calm"
        elif (meta.get("remain_yi") or 99.0) <= 3.0 and (b.get("amt_yi") or 0.0) >= 1.0:
            signal = "小盘活跃"
            signal_tone = "up"

        rows.append({
            "bond_code": meta["bond_code"],
            "bond_num": meta["bond_num"],
            "bond_name": b.get("name") or meta["bond_name"],
            "bond_price": round(b_px, 3),
            "bond_pct": round(b_pct, 2),
            "bond_amt_yi": round(b["amt_yi"], 2),
            "bond_turn": b.get("turn"),
            "stock_code": meta["stock_code"],
            "stock_num": meta["stock_num"],
            "stock_name": s_name,
            "stock_price": round(s_px, 2),
            "stock_pct": round(s_pct, 2),
            "stock_amt_yi": s_amt_yi,
            "stock_sealed": s_sealed,
            "stock_near_limit": s_near_lu,
            "is_distressed": is_distressed,
            "convert_price": round(conv_p, 2),
            "convert_value": round(conv_val, 2),
            "premium_rt": round(prem_rt, 2),
            "double_low": round(double_low, 2),
            "lag_pct": round(lag_pct, 2),
            "remain_yi": meta.get("remain_yi"),
            "years_left": years_left,
            "expire_date": meta.get("expire_date") or "",
            "signal": signal,
            "signal_tone": signal_tone,
        })

    # 1. 债股联动 T+0 榜：正股涨停 / 冲板 / 大涨且转债涨幅滞后优先，ST/违约风险债降权排后
    linkage_pool = [r for r in rows if not r["is_distressed"] and (r["stock_sealed"] or r["stock_near_limit"] or r["stock_pct"] >= 2.5 or r["lag_pct"] >= 2.5)]
    if len(linkage_pool) < 15:
        linkage_pool = [r for r in rows if not r["is_distressed"]] or list(rows)
    linkage = sorted(
        linkage_pool,
        key=lambda r: (
            int(r["is_distressed"]),
            -int(r["stock_sealed"]),
            -int(r["stock_near_limit"]),
            -int(r["stock_pct"] >= 4.0 and r["premium_rt"] <= 45.0),
            -r["lag_pct"],
            -r["stock_pct"],
        ),
    )[:35]

    # 2. 双低轮动榜：剔除 ST/违约低价债与半年内临期债
    dbl_pool = [
        r for r in rows
        if not r["is_distressed"] and r["bond_price"] >= 85.0 and (r["years_left"] is None or r["years_left"] >= 0.4) and r["bond_amt_yi"] >= 0.03
    ]
    double_low_list = sorted(dbl_pool, key=lambda r: (r["double_low"], r["bond_price"]))[:40]

    # 3. 日内活跃强债榜：按成交额与换手率盯高流动性 T+0 活跃债
    active_list = sorted(rows, key=lambda r: (-r["bond_amt_yi"], -abs(r["bond_pct"])))[:35]

    prices = [r["bond_price"] for r in rows]
    prems = [r["premium_rt"] for r in rows]
    dbls = [r["double_low"] for r in rows]
    summary = {
        "total_active": len(rows),
        "stock_zt_cnt": sum(1 for r in rows if r["stock_sealed"]),
        "linkage_hot_cnt": sum(1 for r in rows if r["signal_tone"] == "hot"),
        "median_price": round(statistics.median(prices), 2) if prices else None,
        "median_premium": round(statistics.median(prems), 2) if prems else None,
        "median_double_low": round(statistics.median(dbls), 2) if dbls else None,
    }
    return {
        "trade_date": latest_date,
        "summary": summary,
        "linkage": linkage,
        "double_low": double_low_list,
        "active": active_list,
    }


def fetch_cbond_arbitrage(force=False):
    """可转债债股联动 T+0 + 双低轮动 + 日内活跃三合一实时接口。"""
    global _CB_LIVE_CACHE
    now_m = time.monotonic()
    ttl = _ttl(10.0, 120.0)
    if not force:
        with _CB_LIVE_LOCK:
            if _CB_LIVE_CACHE[1] is not None and (now_m - _CB_LIVE_CACHE[0]) < ttl:
                return _CB_LIVE_CACHE[1]

    catalog = _fetch_cbond_catalog(force=False)
    if not catalog:
        return {"available": False, "error": "暂无法获取可转债条款目录，请稍后重试", "linkage": [], "double_low": [], "active": []}

    bond_codes = [m["bond_code"] for m in catalog]
    stock_codes = list(dict.fromkeys(m["stock_code"] for m in catalog))

    # 债 + 正股双通道并发拉取，全市场总耗时 ~200-350ms
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_bonds = pool.submit(_fetch_cb_qt_snapshots, bond_codes)
        f_stocks = pool.submit(sync._fetch_tencent_snapshots, stock_codes, None, (0.0, 1.0), timeout=5, attempts=1, max_pending=6)
        bond_snaps = f_bonds.result() or {}
        stock_snaps = f_stocks.result() or {}

    if not bond_snaps:
        return {"available": False, "error": "暂未获取到可转债实时行情，请稍后重试", "linkage": [], "double_low": [], "active": []}

    today_dt = sync._quote_now().date()
    built = _build_cbond_rankings(catalog, bond_snaps, stock_snaps, today_dt)
    res = {
        "available": True,
        "is_live": _is_live_session() and built["trade_date"] == today_dt.isoformat(),
        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
        **built,
    }
    with _CB_LIVE_LOCK:
        _CB_LIVE_CACHE = (time.monotonic(), res)
    return res
