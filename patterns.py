"""日/周/月 K 线自动画线、形态识别、支撑阻力、量度推演与标准缠论引擎（纯 NumPy/Python，零新增依赖）。"""
import math

import numpy as np


DRAW_LAYERS = [
    {"key": "sr", "label": "水平支撑/阻力", "desc": "密集成交与拐点聚类，标出距现价空间"},
    {"key": "trend", "label": "趋势线与通道", "desc": "防刺穿趋势线、平行轨道与右侧虚线延伸"},
    {"key": "box", "label": "箱体震荡区间", "desc": "横盘收敛矩形框及突破等幅目标位"},
    {"key": "fib", "label": "斐波那契回撤", "desc": "主波段 0.236~0.786 回调位与 1.272/1.618 扩展"},
    {"key": "pattern", "label": "形态与ABC波段", "desc": "双顶/双底、头肩顶底、ABC 波段与颈线量度预测"},
    {"key": "chan", "label": "缠论(笔/中枢/买卖点)", "desc": "K线包含处理、严格笔、笔中枢与 1/2/3 买卖点"},
]


def _r2(val):
    if val is None or not math.isfinite(float(val)):
        return None
    return round(float(val), 2)


def _swing_points(high, low, left_right):
    """严格局部高低点检测，返回 (swing_highs, swing_lows)，元素为 (idx, price)。"""
    n = len(high)
    highs, lows = [], []
    if n < left_right * 2 + 1:
        return highs, lows
    for i in range(left_right, n - left_right):
        h_win = high[i - left_right : i + left_right + 1]
        l_win = low[i - left_right : i + left_right + 1]
        hi = float(high[i])
        lo = float(low[i])
        if hi >= float(np.max(h_win)) and hi > float(np.min(h_win)):
            # 平台等高只保留最右侧确认点
            if hi > float(np.max(high[i + 1 : i + left_right + 1])) or not highs or highs[-1][0] < i - left_right:
                highs.append((i, hi))
        if lo <= float(np.min(l_win)) and lo < float(np.max(l_win)):
            if lo < float(np.min(low[i + 1 : i + left_right + 1])) or not lows or lows[-1][0] < i - left_right:
                lows.append((i, lo))
    return highs, lows


def _detect_sr(high, low, close, atr_now, offset, interval):
    """自动水平支撑 / 阻力位：局部拐点聚类 + 触碰次数与近期权重评分。"""
    n = len(close)
    if n < 15:
        return []
    last_close = float(close[-1])
    if last_close <= 0:
        return []
    win = min(n, 200)
    s0 = n - win
    h_sub, l_sub = high[s0:], low[s0:]
    lr = 3 if (win >= 50 and interval != "月线") else 2
    sh, sl = _swing_points(h_sub, l_sub, lr)
    raw_pts = [(idx + s0, px) for idx, px in sh + sl]
    if not raw_pts:
        return []

    tol = max(1.2 * atr_now, 0.018 * last_close)
    raw_pts.sort(key=lambda x: x[1])
    clusters = []
    for idx, px in raw_pts:
        if clusters and abs(px - clusters[-1]["avg"]) <= tol:
            c = clusters[-1]
            c["pts"].append((idx, px))
            c["avg"] = sum(p for _, p in c["pts"]) / len(c["pts"])
        else:
            clusters.append({"pts": [(idx, px)], "avg": px})

    scored = []
    touch_tol = 0.6 * tol
    for c in clusters:
        lvl = c["avg"]
        # 统计全窗口内真实触碰（至少间隔 3 根 K 线防重复计数）
        touch_idxs = []
        last_t = -10
        for j in range(s0, n):
            if abs(float(high[j]) - lvl) <= touch_tol or abs(float(low[j]) - lvl) <= touch_tol:
                if j - last_t >= 3:
                    touch_idxs.append(j)
                    last_t = j
        touches = max(len(c["pts"]), len(touch_idxs))
        first_idx = min(touch_idxs[0] if touch_idxs else c["pts"][0][0], c["pts"][0][0])
        last_idx = max(touch_idxs[-1] if touch_idxs else c["pts"][-1][0], c["pts"][-1][0])
        recency = 1.0 + 0.5 * (last_idx / max(1, n - 1))
        # 距离现价太远（>45%）降权，确保优先展示当下实用参考位
        dist_pct = (lvl / last_close - 1.0) * 100.0
        if abs(dist_pct) > 65.0:
            continue
        prox = 1.0 / (1.0 + abs(dist_pct) / 25.0)
        score = touches * recency * prox
        scored.append({
            "price": round(lvl, 2),
            "touches": int(touches),
            "start_idx": int(first_idx + offset),
            "pct_dist": round(dist_pct, 2),
            "score": score,
        })

    res_cands = [x for x in scored if x["price"] > last_close * 1.003]
    sup_cands = [x for x in scored if x["price"] < last_close * 0.997]

    def _pick(cands, kind, limit=3):
        strong = [x for x in cands if x["touches"] >= 2] or cands
        strong.sort(key=lambda x: x["score"], reverse=True)
        chosen = []
        for item in strong:
            if all(abs(item["price"] - ex["price"]) > tol * 0.85 for ex in chosen):
                chosen.append({
                    "kind": kind,
                    "price": item["price"],
                    "touches": item["touches"],
                    "start_idx": item["start_idx"],
                    "pct_dist": item["pct_dist"],
                })
            if len(chosen) >= limit:
                break
        chosen.sort(key=lambda x: x["price"], reverse=(kind == "support"))
        return chosen

    return _pick(res_cands, "resistance", 3) + _pick(sup_cands, "support", 3)


def _detect_trend_and_channel(high, low, close, atr_arr, atr_now, offset, interval):
    """自动趋势线（上升支撑 / 下降压力，严格防刺穿）+ 主导平行通道与右侧延伸预测。"""
    n = len(close)
    if n < 24:
        return [], None
    win = min(n, 160)
    s0 = n - win
    h_sub, l_sub = high[s0:], low[s0:]
    lr = 3 if (win >= 50 and interval != "月线") else 2
    sh_raw, sl_raw = _swing_points(h_sub, l_sub, lr)
    sh = [(i + s0, p) for i, p in sh_raw]
    sl = [(i + s0, p) for i, p in sl_raw]
    last_close = float(close[-1])
    proj_ext = 12

    def _best_line(pts, is_up):
        best = None
        m = len(pts)
        for a in range(m):
            i1, p1 = pts[a]
            for b in range(a + 1, m):
                i2, p2 = pts[b]
                span = i2 - i1
                if span < 8 or i2 < n - 95:
                    continue
                slope = (p2 - p1) / float(span)
                if is_up and slope <= 0:
                    continue
                if (not is_up) and slope >= 0:
                    continue
                # 校验斜率合理性：不能过于平缓（归为水平线）
                total_move = abs(slope * (n - 1 - i1))
                if total_move < 0.03 * last_close:
                    continue
                xs = np.arange(i1, n, dtype=np.float64)
                ys = p1 + slope * (xs - i1)
                atrs = atr_arr[i1:n]
                if is_up:
                    viol = int(np.sum(close[i1:n] < ys - 0.5 * atrs))
                    touches = int(np.sum(np.abs(low[i1:n] - ys) <= 0.65 * atrs))
                    broken = bool(close[-1] < ys[-1] - 0.8 * atr_now)
                    too_broken = bool(close[-1] < ys[-1] - 2.5 * atr_now)
                else:
                    viol = int(np.sum(close[i1:n] > ys + 0.5 * atrs))
                    touches = int(np.sum(np.abs(high[i1:n] - ys) <= 0.65 * atrs))
                    broken = bool(close[-1] > ys[-1] + 0.8 * atr_now)
                    too_broken = bool(close[-1] > ys[-1] + 2.5 * atr_now)
                max_viol = max(1, int(0.03 * (n - i1)))
                if viol > max_viol or too_broken:
                    continue
                end_px = float(ys[-1])
                proj_px = float(p1 + slope * (n - 1 + proj_ext - i1))
                if end_px <= 0 or proj_px <= 0:
                    continue
                # 评分：触碰多 + 跨度稳 + 近期确认 + 未破位加分
                score = touches * 3.0 + min(span, 80) * 0.08 + (i2 / max(1, n)) * 4.0 - viol * 2.5 - (3.0 if broken else 0.0)
                if best is None or score > best["_score"]:
                    best = {
                        "_score": score,
                        "_slope": slope,
                        "_i1_local": i1,
                        "kind": "up" if is_up else "down",
                        "i1": int(i1 + offset),
                        "p1": round(p1, 2),
                        "i2": int(i2 + offset),
                        "p2": round(p2, 2),
                        "end_idx": int(n - 1 + offset),
                        "end_px": round(end_px, 2),
                        "proj_idx": int(n - 1 + proj_ext + offset),
                        "proj_px": round(proj_px, 2),
                        "touches": int(max(2, touches)),
                        "broken": broken,
                    }
        return best

    up_line = _best_line(sl, True)
    dn_line = _best_line(sh, False)
    raw_lines = [x for x in (up_line, dn_line) if x is not None]

    # 为评分最高且未破位的主导趋势线构造平行通道
    channel = None
    active_lines = [x for x in raw_lines if not x["broken"]]
    dom = max(active_lines, key=lambda x: x["_score"]) if active_lines else None
    if dom is not None:
        i1 = dom["_i1_local"]
        slope = dom["_slope"]
        p1 = dom["p1"]
        xs = np.arange(i1, n, dtype=np.float64)
        base_ys = p1 + slope * (xs - i1)
        if dom["kind"] == "up":
            diffs = high[i1:n] - base_ys
            ch_w = float(np.percentile(diffs, 95))
            if 2.2 * atr_now <= ch_w <= 0.55 * last_close:
                low_p1, low_end, low_proj = p1, dom["end_px"], dom["proj_px"]
                high_p1 = p1 + ch_w
                high_end = low_end + ch_w
                high_proj = low_proj + ch_w
                if high_proj > 0:
                    channel = {
                        "kind": "up",
                        "i1": int(i1 + offset),
                        "end_idx": int(n - 1 + offset),
                        "proj_idx": int(n - 1 + proj_ext + offset),
                        "low_p1": round(low_p1, 2),
                        "low_end": round(low_end, 2),
                        "low_proj": round(low_proj, 2),
                        "high_p1": round(high_p1, 2),
                        "high_end": round(high_end, 2),
                        "high_proj": round(high_proj, 2),
                    }
        else:
            diffs = base_ys - low[i1:n]
            ch_w = float(np.percentile(diffs, 95))
            if 2.2 * atr_now <= ch_w <= 0.55 * last_close:
                high_p1, high_end, high_proj = p1, dom["end_px"], dom["proj_px"]
                low_p1 = p1 - ch_w
                low_end = high_end - ch_w
                low_proj = high_proj - ch_w
                if low_p1 > 0 and low_end > 0 and low_proj > 0:
                    channel = {
                        "kind": "down",
                        "i1": int(i1 + offset),
                        "end_idx": int(n - 1 + offset),
                        "proj_idx": int(n - 1 + proj_ext + offset),
                        "low_p1": round(low_p1, 2),
                        "low_end": round(low_end, 2),
                        "low_proj": round(low_proj, 2),
                        "high_p1": round(high_p1, 2),
                        "high_end": round(high_end, 2),
                        "high_proj": round(high_proj, 2),
                    }

    lines = [{k: v for k, v in ln.items() if not k.startswith("_")} for ln in raw_lines]
    return lines, channel


def _detect_box(high, low, close, atr_now, offset, interval):
    """自动箱体震荡区间识别（活跃横盘 + 近期突破/破位平台及等幅量度目标）。"""
    n = len(close)
    if n < 18:
        return None
    max_height_ratio = 0.48 if interval in ("周线", "月线") else 0.36
    windows = (70, 55, 42, 30, 22, 15)
    last_c = float(close[-1])

    def _eval_window(start_i, end_i, tail_off):
        w = end_i - start_i + 1
        h_seg = high[start_i : end_i + 1]
        l_seg = low[start_i : end_i + 1]
        c_seg = close[start_i : end_i + 1]

        top = float(np.percentile(h_seg, 95))
        bot = float(np.percentile(l_seg, 5))
        if bot <= 0 or top <= bot:
            return None
        # 贴合窗口内真实极值（±0.4 ATR 内）
        near_top = h_seg[np.abs(h_seg - top) <= 0.4 * atr_now]
        if near_top.size:
            top = float(np.max(near_top))
        near_bot = l_seg[np.abs(l_seg - bot) <= 0.4 * atr_now]
        if near_bot.size:
            bot = float(np.min(near_bot))

        height = top - bot
        h_ratio = height / bot
        if not (0.035 <= h_ratio <= max_height_ratio):
            return None

        # 水平度校验：低趋势拟合度(R^2 < 0.36) 且 回归总漂移 < 0.50 * 箱体高度
        x = np.arange(w, dtype=np.float64)
        xm = x - x.mean()
        yc = c_seg - c_seg.mean()
        ss_x = float(np.dot(xm, xm))
        ss_y = float(np.dot(yc, yc))
        if ss_x <= 0:
            return None
        cov = float(np.dot(xm, yc))
        slope = cov / ss_x
        r2 = (cov * cov) / (ss_x * ss_y) if ss_y > 1e-12 else 0.0
        if abs(slope * w) >= 0.50 * height or r2 >= 0.36:
            return None

        # 前后半段均跨过箱体中轴，避免单边台阶误判为横盘箱体
        mid_i = w // 2
        mid_px = 0.5 * (top + bot)
        if float(np.max(h_seg[:mid_i])) < mid_px or float(np.min(l_seg[:mid_i])) > mid_px:
            return None
        if float(np.max(h_seg[mid_i:])) < mid_px or float(np.min(l_seg[mid_i:])) > mid_px:
            return None

        # 收盘价包容度 >= 86%
        in_box = np.sum((c_seg >= bot - 0.3 * atr_now) & (c_seg <= top + 0.3 * atr_now))
        if in_box / float(w) < 0.86:
            return None

        # 上下沿各自至少 2 次独立触碰（间隔 >= 3 根）
        def _count_touches(arr, target, is_top):
            cnt, last_t = 0, -10
            band = 0.18 * height
            for idx_k, val in enumerate(arr):
                hit = (val >= target - band) if is_top else (val <= target + band)
                if hit and idx_k - last_t >= 3:
                    cnt += 1
                    last_t = idx_k
            return cnt

        if _count_touches(h_seg, top, True) < 2 or _count_touches(l_seg, bot, False) < 2:
            return None

        if tail_off > 0:
            if bot <= last_c <= top:
                return None  # 现价仍在箱体内，应由 tail_off=0 延伸到最新一根
            post_c = close[end_i + 1 :]
            if last_c > top:
                if float(np.min(post_c)) < bot:
                    return None
                target = round(top + height, 2)
                reached = last_c >= target
                status = "突破达标" if reached else "向上突破"
            else:
                if float(np.max(post_c)) > top:
                    return None
                target = round(max(0.01, bot - height), 2)
                reached = last_c <= target
                status = "破位达标" if reached else "向下破位"
        else:
            if last_c > top:
                target = round(top + height, 2)
                reached = last_c >= target
                status = "突破达标" if reached else "向上突破"
            elif last_c < bot:
                target = round(max(0.01, bot - height), 2)
                reached = last_c <= target
                status = "破位达标" if reached else "向下破位"
            else:
                status = "箱体震荡"
                target = None
                reached = False

        return {
            "start_idx": int(start_i + offset),
            "end_idx": int(end_i + offset),
            "top": round(top, 2),
            "bot": round(bot, 2),
            "status": status,
            "reached": reached,
            "target": target,
            "proj_idx": int(n - 1 + 10 + offset),
        }

    # 第一优先：当前仍在进行的横盘箱体（延伸到最新一根）
    for w in windows:
        if n < w + 1:
            continue
        res = _eval_window(n - w, n - 1, 0)
        if res is not None:
            return res

    # 第二优先：近期刚完成突破/破位的横盘箱体平台（优先距今最近的突破点）
    max_tail = min(40, n - 16)
    tail_offsets = list(range(1, min(11, max_tail + 1))) + list(range(12, max_tail + 1, 2))
    for tail_off in tail_offsets:
        end_i = n - 1 - tail_off
        for w in windows:
            start_i = end_i - w + 1
            if start_i < 0:
                continue
            res = _eval_window(start_i, end_i, tail_off)
            if res is not None:
                return res
    return None


def _detect_fib(high, low, offset):
    """自动斐波那契回撤（0.236~0.786）与扩展（1.272/1.618）。"""
    n = len(high)
    if n < 15:
        return None
    win = min(n, 150)
    s0 = n - win
    h_sub, l_sub = high[s0:], low[s0:]
    hi_rel = int(np.argmax(h_sub))
    lo_rel = int(np.argmin(l_sub))
    hi_px = float(h_sub[hi_rel])
    lo_px = float(l_sub[lo_rel])
    if lo_px <= 0 or abs(hi_rel - lo_rel) < 5:
        return None
    span = hi_px - lo_px
    if span / lo_px < 0.08:
        return None

    hi_idx = hi_rel + s0
    lo_idx = lo_rel + s0
    direction = "up" if lo_idx < hi_idx else "down"
    levels = []
    ratios = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0)
    for r in ratios:
        px = (hi_px - r * span) if direction == "up" else (lo_px + r * span)
        levels.append({
            "ratio": r,
            "label": f"{r * 100:.1f}%",
            "price": round(px, 2),
            "ext": False,
        })
    if direction == "up":
        for ext_r in (1.272, 1.618):
            px = lo_px + ext_r * span
            levels.append({
                "ratio": ext_r,
                "label": f"{ext_r * 100:.1f}%",
                "price": round(px, 2),
                "ext": True,
            })
    else:
        for ext_r in (1.272, 1.618):
            px = hi_px - ext_r * span
            if px > 0:
                levels.append({
                    "ratio": ext_r,
                    "label": f"{ext_r * 100:.1f}%",
                    "price": round(px, 2),
                    "ext": True,
                })

    return {
        "direction": direction,
        "start_idx": int(min(lo_idx, hi_idx) + offset),
        "end_idx": int(n - 1 + offset),
        "low_idx": int(lo_idx + offset),
        "low_px": round(lo_px, 2),
        "high_idx": int(hi_idx + offset),
        "high_px": round(hi_px, 2),
        "levels": levels,
    }


def _zigzag(high, low, min_pct):
    """自适应严格交替 ZigZag 拐点引擎，输出 [{idx, px, type: 'H'|'L'}]。"""
    n = len(high)
    if n < 5:
        return []
    pivots = []
    trend = 0  # 0=未定, 1=上升寻高, -1=下降寻低
    ext_idx = 0
    ext_hi = float(high[0])
    ext_lo = float(low[0])
    hi_idx = 0
    lo_idx = 0

    for i in range(1, n):
        hi = float(high[i])
        lo = float(low[i])
        if trend == 0:
            if hi > ext_hi:
                ext_hi, hi_idx = hi, i
            if lo < ext_lo:
                ext_lo, lo_idx = lo, i
            if ext_lo > 0 and (hi - ext_lo) / ext_lo >= min_pct and hi_idx >= lo_idx:
                pivots.append({"idx": lo_idx, "px": ext_lo, "type": "L"})
                trend = 1
                ext_idx, ext_hi = i, hi
            elif ext_hi > 0 and (ext_hi - lo) / ext_hi >= min_pct and lo_idx >= hi_idx:
                pivots.append({"idx": hi_idx, "px": ext_hi, "type": "H"})
                trend = -1
                ext_idx, ext_lo = i, lo
        elif trend == 1:
            if hi >= ext_hi:
                ext_hi, ext_idx = hi, i
            elif ext_hi > 0 and (ext_hi - lo) / ext_hi >= min_pct:
                pivots.append({"idx": ext_idx, "px": ext_hi, "type": "H"})
                trend = -1
                ext_lo, ext_idx = lo, i
        else:
            if lo <= ext_lo:
                ext_lo, ext_idx = lo, i
            elif ext_lo > 0 and (hi - ext_lo) / ext_lo >= min_pct:
                pivots.append({"idx": ext_idx, "px": ext_lo, "type": "L"})
                trend = 1
                ext_hi, ext_idx = hi, i

    # 补入末尾尚未反转确认的当前极值点
    if trend == 1:
        pivots.append({"idx": ext_idx, "px": ext_hi, "type": "H"})
    elif trend == -1:
        pivots.append({"idx": ext_idx, "px": ext_lo, "type": "L"})
    return pivots


def _detect_patterns_and_abc(high, low, close, atr_arr, offset):
    """基于自适应 ZigZag 识别 ABC 波段（含 0.618/1.0 推演）、双顶/双底、头肩顶/头肩底与颈线量度目标。"""
    n = len(close)
    if n < 20:
        return None, []
    valid_c = close[close > 0]
    if not valid_c.size:
        return None, []
    atr_pcts = atr_arr[close > 0] / valid_c
    med_atr_pct = float(np.nanmedian(atr_pcts)) if atr_pcts.size else 0.025
    if not math.isfinite(med_atr_pct) or med_atr_pct <= 0:
        med_atr_pct = 0.025
    min_pct = max(0.045, min(0.14, 2.6 * med_atr_pct))
    pivs = _zigzag(high, low, min_pct)
    if len(pivs) < 3:
        return None, []

    last_c = float(close[-1])
    proj_idx = int(n - 1 + 12 + offset)

    # 1. ABC 波段识别与等幅推演
    abc = None
    def _build_abc(p0, p1, p2, p3=None):
        leg_a = abs(p1["px"] - p0["px"])
        if leg_a <= 0:
            return None
        if p0["type"] == "L" and p1["type"] == "H" and p2["type"] == "L":
            if p2["px"] <= p0["px"] or last_c < p0["px"] * 0.99:
                return None
            ret = (p1["px"] - p2["px"]) / leg_a
            if not (0.236 <= ret <= 0.886):
                return None
            t618 = round(p2["px"] + 0.618 * leg_a, 2)
            t100 = round(p2["px"] + leg_a, 2)
            direction = "up"
            reached = last_c >= t100
        elif p0["type"] == "H" and p1["type"] == "L" and p2["type"] == "H":
            if p2["px"] >= p0["px"] or last_c > p0["px"] * 1.01:
                return None
            ret = (p2["px"] - p1["px"]) / leg_a
            if not (0.236 <= ret <= 0.886):
                return None
            t618 = round(max(0.01, p2["px"] - 0.618 * leg_a), 2)
            t100 = round(max(0.01, p2["px"] - leg_a), 2)
            direction = "down"
            reached = last_c <= t100
        else:
            return None
        pts = [
            {"idx": int(p0["idx"] + offset), "px": round(p0["px"], 2), "label": "O"},
            {"idx": int(p1["idx"] + offset), "px": round(p1["px"], 2), "label": "A"},
            {"idx": int(p2["idx"] + offset), "px": round(p2["px"], 2), "label": "B"},
        ]
        in_prog = True
        if p3 is not None:
            pts.append({"idx": int(p3["idx"] + offset), "px": round(p3["px"], 2), "label": "C"})
            in_prog = False
        return {
            "direction": direction,
            "points": pts,
            "retracement": round(ret, 3),
            "target_618": t618,
            "target_100": t100,
            "proj_idx": proj_idx,
            "in_progress": in_prog,
            "reached": reached,
        }

    # 优先检查最新 4 拐点 O-A-B-C（因 ZigZag 末尾自带当前极值点，展开中的 C 浪即为第 4 点），再回退 3 拐点
    if len(pivs) >= 4 and pivs[-1]["idx"] >= n - 45:
        abc = _build_abc(pivs[-4], pivs[-3], pivs[-2], pivs[-1])
    if abc is None and len(pivs) >= 3 and pivs[-1]["idx"] >= n - 28:
        abc = _build_abc(pivs[-3], pivs[-2], pivs[-1], None)

    # 2. 经典形态识别：优先头肩顶/底（5 拐点），再查双顶/双底（3 拐点）
    formations = []
    if len(pivs) >= 5:
        for start in range(len(pivs) - 5, max(-1, len(pivs) - 9), -1):
            ls, n1, hd, n2, rs = pivs[start : start + 5]
            if rs["idx"] < n - 45:
                continue
            # 头肩顶
            if ls["type"] == "H" and n1["type"] == "L" and hd["type"] == "H" and n2["type"] == "L" and rs["type"] == "H":
                sh_max = max(ls["px"], rs["px"])
                if (
                    hd["px"] > sh_max * 1.02
                    and abs(ls["px"] - rs["px"]) / sh_max <= 0.06
                    and abs(n1["px"] - n2["px"]) / max(n1["px"], n2["px"]) <= 0.05
                    and n2["idx"] > n1["idx"]
                ):
                    nslope = (n2["px"] - n1["px"]) / float(n2["idx"] - n1["idx"])
                    neck_now = n1["px"] + nslope * (n - 1 - n1["idx"])
                    height = hd["px"] - (n1["px"] + n2["px"]) / 2.0
                    if last_c > hd["px"] * 1.02:
                        continue  # 现价已创新高，旧头肩顶失效
                    target = round(max(0.01, neck_now - height), 2)
                    reached = last_c <= target
                    broken = last_c < neck_now
                    formations.append({
                        "kind": "head_shoulders_top",
                        "name": "头肩顶",
                        "direction": "down",
                        "status": "已达目标" if reached else ("已跌破颈线" if broken else "构筑中"),
                        "reached": reached,
                        "points": [
                            {"idx": int(ls["idx"] + offset), "px": round(ls["px"], 2), "label": "左肩"},
                            {"idx": int(n1["idx"] + offset), "px": round(n1["px"], 2), "label": ""},
                            {"idx": int(hd["idx"] + offset), "px": round(hd["px"], 2), "label": "头部"},
                            {"idx": int(n2["idx"] + offset), "px": round(n2["px"], 2), "label": ""},
                            {"idx": int(rs["idx"] + offset), "px": round(rs["px"], 2), "label": "右肩"},
                        ],
                        "neckline": {
                            "i1": int(n1["idx"] + offset), "p1": round(n1["px"], 2),
                            "i2": int(n - 1 + offset), "p2": round(neck_now, 2),
                        },
                        "target": target,
                        "proj_idx": proj_idx,
                    })
                    break
            # 头肩底
            if ls["type"] == "L" and n1["type"] == "H" and hd["type"] == "L" and n2["type"] == "H" and rs["type"] == "L":
                sh_min = min(ls["px"], rs["px"])
                if (
                    hd["px"] < sh_min * 0.98
                    and abs(ls["px"] - rs["px"]) / max(ls["px"], rs["px"]) <= 0.06
                    and abs(n1["px"] - n2["px"]) / max(n1["px"], n2["px"]) <= 0.05
                    and n2["idx"] > n1["idx"]
                ):
                    nslope = (n2["px"] - n1["px"]) / float(n2["idx"] - n1["idx"])
                    neck_now = n1["px"] + nslope * (n - 1 - n1["idx"])
                    height = (n1["px"] + n2["px"]) / 2.0 - hd["px"]
                    if last_c < hd["px"] * 0.98:
                        continue  # 现价已创新低，旧头肩底失效
                    target = round(neck_now + height, 2)
                    reached = last_c >= target
                    broken = last_c > neck_now
                    formations.append({
                        "kind": "head_shoulders_bottom",
                        "name": "头肩底",
                        "direction": "up",
                        "status": "已达目标" if reached else ("已突破颈线" if broken else "构筑中"),
                        "reached": reached,
                        "points": [
                            {"idx": int(ls["idx"] + offset), "px": round(ls["px"], 2), "label": "左肩"},
                            {"idx": int(n1["idx"] + offset), "px": round(n1["px"], 2), "label": ""},
                            {"idx": int(hd["idx"] + offset), "px": round(hd["px"], 2), "label": "头部"},
                            {"idx": int(n2["idx"] + offset), "px": round(n2["px"], 2), "label": ""},
                            {"idx": int(rs["idx"] + offset), "px": round(rs["px"], 2), "label": "右肩"},
                        ],
                        "neckline": {
                            "i1": int(n1["idx"] + offset), "p1": round(n1["px"], 2),
                            "i2": int(n - 1 + offset), "p2": round(neck_now, 2),
                        },
                        "target": target,
                        "proj_idx": proj_idx,
                    })
                    break

    # 若未命中头肩形态，检测最近双顶(M头)/双底(W底)
    if not formations and len(pivs) >= 3:
        for start in range(len(pivs) - 3, max(-1, len(pivs) - 7), -1):
            p1, nk, p2 = pivs[start : start + 3]
            if p2["idx"] < n - 40 or (p2["idx"] - p1["idx"]) < 5:
                continue
            if p1["type"] == "H" and nk["type"] == "L" and p2["type"] == "H":
                top_max = max(p1["px"], p2["px"])
                if abs(p1["px"] - p2["px"]) / top_max <= 0.035 and (top_max - nk["px"]) / top_max >= 0.05:
                    if last_c > top_max * 1.03:
                        continue  # 现价已突破双顶高点，旧 M 头失效
                    neck = nk["px"]
                    height = (p1["px"] + p2["px"]) / 2.0 - neck
                    target = round(max(0.01, neck - height), 2)
                    reached = last_c <= target
                    formations.append({
                        "kind": "double_top",
                        "name": "双顶(M头)",
                        "direction": "down",
                        "status": "已达目标" if reached else ("已跌破颈线" if last_c < neck else "颈线观察"),
                        "reached": reached,
                        "points": [
                            {"idx": int(p1["idx"] + offset), "px": round(p1["px"], 2), "label": "顶1"},
                            {"idx": int(nk["idx"] + offset), "px": round(nk["px"], 2), "label": "颈线"},
                            {"idx": int(p2["idx"] + offset), "px": round(p2["px"], 2), "label": "顶2"},
                        ],
                        "neckline": {
                            "i1": int(p1["idx"] + offset), "p1": round(neck, 2),
                            "i2": int(n - 1 + offset), "p2": round(neck, 2),
                        },
                        "target": target,
                        "proj_idx": proj_idx,
                    })
                    break
            if p1["type"] == "L" and nk["type"] == "H" and p2["type"] == "L":
                bot_min = min(p1["px"], p2["px"])
                if abs(p1["px"] - p2["px"]) / max(p1["px"], p2["px"]) <= 0.035 and (nk["px"] - bot_min) / nk["px"] >= 0.05:
                    if last_c < bot_min * 0.97:
                        continue  # 现价已跌破双底低点，旧 W 底失效
                    neck = nk["px"]
                    height = neck - (p1["px"] + p2["px"]) / 2.0
                    target = round(neck + height, 2)
                    reached = last_c >= target
                    formations.append({
                        "kind": "double_bottom",
                        "name": "双底(W底)",
                        "direction": "up",
                        "status": "已达目标" if reached else ("已突破颈线" if last_c > neck else "颈线观察"),
                        "reached": reached,
                        "points": [
                            {"idx": int(p1["idx"] + offset), "px": round(p1["px"], 2), "label": "底1"},
                            {"idx": int(nk["idx"] + offset), "px": round(nk["px"], 2), "label": "颈线"},
                            {"idx": int(p2["idx"] + offset), "px": round(p2["px"], 2), "label": "底2"},
                        ],
                        "neckline": {
                            "i1": int(p1["idx"] + offset), "p1": round(neck, 2),
                            "i2": int(n - 1 + offset), "p2": round(neck, 2),
                        },
                        "target": target,
                        "proj_idx": proj_idx,
                    })
                    break

    return abc, formations


def _chan_merge_bars(high, low):
    """标准缠论 K 线包含关系处理，严格保留真实高低点原始 K 线索引。"""
    n = len(high)
    merged = []
    for i in range(n):
        hi, lo = float(high[i]), float(low[i])
        if not merged:
            merged.append({"h": hi, "l": lo, "hi_idx": i, "lo_idx": i, "s": i, "e": i})
            continue
        prev = merged[-1]
        contained = (prev["h"] >= hi and prev["l"] <= lo) or (hi >= prev["h"] and lo <= prev["l"])
        if not contained:
            merged.append({"h": hi, "l": lo, "hi_idx": i, "lo_idx": i, "s": i, "e": i})
            continue
        # 趋势方向由前两根非包含合并 K 线决定
        up_dir = True if len(merged) < 2 else (prev["h"] > merged[-2]["h"])
        if up_dir:
            if hi >= prev["h"]:
                prev["h"] = hi
                prev["hi_idx"] = i
            if lo > prev["l"]:
                prev["l"] = lo
                prev["lo_idx"] = i
        else:
            if hi < prev["h"]:
                prev["h"] = hi
                prev["hi_idx"] = i
            if lo <= prev["l"]:
                prev["l"] = lo
                prev["lo_idx"] = i
        prev["e"] = i
    return merged


def _detect_chanlun(high, low, macd_hist, dif, offset):
    """标准缠论引擎：包含处理 -> 顶底分型 -> 严格笔(>=5根非包含K线) -> 笔中枢[ZD,ZG] -> MACD背驰与1/2/3类买卖点。"""
    n = len(high)
    if n < 12:
        return {"bis": [], "zhongshus": [], "signals": [], "merged_count": n}

    merged = _chan_merge_bars(high, low)
    m = len(merged)
    if m < 7:
        return {"bis": [], "zhongshus": [], "signals": [], "merged_count": m}

    # 1. 识别顶分型 / 底分型
    fractals = []
    for k in range(1, m - 1):
        p, c, nx = merged[k - 1], merged[k], merged[k + 1]
        if c["h"] > p["h"] and c["h"] > nx["h"] and c["l"] > p["l"] and c["l"] > nx["l"]:
            fractals.append({"k": k, "type": "top", "h": c["h"], "l": c["l"], "px": c["h"], "orig": c["hi_idx"]})
        elif c["l"] < p["l"] and c["l"] < nx["l"] and c["h"] < p["h"] and c["h"] < nx["h"]:
            fractals.append({"k": k, "type": "bot", "h": c["h"], "l": c["l"], "px": c["l"], "orig": c["lo_idx"]})

    # 2. 严格笔：顶底交替、合并索引距 >= 4（含两端至少 5 根非包含 K 线，顶底分型间至少 1 根独立 K 线）且高低不互相包含
    confirmed = []
    for fx in fractals:
        if not confirmed:
            confirmed.append(fx)
            continue
        last = confirmed[-1]
        if fx["type"] == last["type"]:
            if (fx["type"] == "top" and fx["px"] >= last["px"]) or (fx["type"] == "bot" and fx["px"] <= last["px"]):
                confirmed[-1] = fx
            continue
        # 反向分型：校验严格成笔条件
        if fx["k"] - last["k"] < 4:
            continue
        if fx["type"] == "top":
            # 向上笔：顶分型最高 > 底分型最高 且 顶分型最低 > 底分型最低
            if fx["h"] <= last["h"] or fx["l"] <= last["l"]:
                continue
        else:
            # 向下笔：底分型最低 < 顶分型最低 且 底分型最高 < 顶分型最高
            if fx["l"] >= last["l"] or fx["h"] >= last["h"]:
                continue
        confirmed.append(fx)

    if len(confirmed) < 2:
        return {"bis": [], "zhongshus": [], "signals": [], "merged_count": m}

    def _bi_macd(s_i, e_i, direction):
        a, b = min(s_i, e_i), max(s_i, e_i) + 1
        h_seg = macd_hist[a:b]
        d_seg = dif[a:b]
        if direction > 0:
            area = float(np.nansum(h_seg[h_seg > 0])) if h_seg.size else 0.0
            peak = float(np.nanmax(d_seg)) if d_seg.size and not np.isnan(d_seg).all() else 0.0
        else:
            area = float(np.nansum(np.abs(h_seg[h_seg < 0]))) if h_seg.size else 0.0
            peak = float(np.nanmin(d_seg)) if d_seg.size and not np.isnan(d_seg).all() else 0.0
        return area, peak

    bis_raw = []
    for idx_b in range(len(confirmed) - 1):
        a, b = confirmed[idx_b], confirmed[idx_b + 1]
        direction = 1 if b["type"] == "top" else -1
        area, peak = _bi_macd(a["orig"], b["orig"], direction)
        bis_raw.append({
            "start_local": a["orig"],
            "end_local": b["orig"],
            "start_idx": int(a["orig"] + offset),
            "end_idx": int(b["orig"] + offset),
            "start_px": round(a["px"], 2),
            "end_px": round(b["px"], 2),
            "hi": max(a["px"], b["px"]),
            "lo": min(a["px"], b["px"]),
            "dir": direction,
            "macd_area": area,
            "peak_dif": peak,
        })

    # 3. 笔中枢（连续 3 笔价格重叠 [ZD, ZG]，后续与 [ZD, ZG] 重叠的笔延伸中枢但不改核心区间）
    zhongshus_raw = []
    i = 0
    nb = len(bis_raw)
    while i + 2 < nb:
        b0, b1, b2 = bis_raw[i], bis_raw[i + 1], bis_raw[i + 2]
        zg = min(b0["hi"], b1["hi"], b2["hi"])
        zd = max(b0["lo"], b1["lo"], b2["lo"])
        if zg > zd:
            gg = max(b0["hi"], b1["hi"], b2["hi"])
            dd = min(b0["lo"], b1["lo"], b2["lo"])
            end_bi = i + 2
            j = i + 3
            while j < nb:
                bj = bis_raw[j]
                if bj["lo"] <= zg and bj["hi"] >= zd:
                    end_bi = j
                    gg = max(gg, bj["hi"])
                    dd = min(dd, bj["lo"])
                    j += 1
                else:
                    break
            zhongshus_raw.append({
                "start_bi": i,
                "end_bi": end_bi,
                "start_idx": bis_raw[i]["start_idx"],
                "end_idx": bis_raw[end_bi]["end_idx"],
                "zg": round(zg, 2),
                "zd": round(zd, 2),
                "gg": round(gg, 2),
                "dd": round(dd, 2),
            })
            i = end_bi + 1
        else:
            i += 1

    # 4. 一买/二买/三买 & 一卖/二卖/三卖 判定（同根同向共振自动合并标签，如「2买/3买」）
    signals_by_key = {}
    def _add_sig(bi_idx, kind, label, is_buy):
        b = bis_raw[bi_idx]
        side = "buy" if is_buy else "sell"
        key = (b["end_idx"], side)
        if key not in signals_by_key:
            signals_by_key[key] = {
                "idx": b["end_idx"],
                "px": b["end_px"],
                "kind": kind,
                "label": label,
                "side": side,
                "_labels": [label],
            }
        elif label not in signals_by_key[key]["_labels"]:
            signals_by_key[key]["_labels"].append(label)
            signals_by_key[key]["_labels"].sort()
            signals_by_key[key]["label"] = "/".join(signals_by_key[key]["_labels"])

    for zs in zhongshus_raw:
        s_bi = zs["start_bi"]
        e_bi = zs["end_bi"]
        zg, zd = zs["zg"], zs["zd"]

        # 离开中枢的下一笔（或末笔本身已跌破 ZD / 突破 ZG）
        cand_exit = []
        if e_bi + 1 < nb:
            cand_exit.append(e_bi + 1)
        cand_exit.append(e_bi)

        # 三买 / 三卖：向上离开突破 ZG 后下一向下笔低点 > ZG -> 3买；向下离开跌破 ZD 后下一向上笔高点 < ZD -> 3卖
        for ex_i in cand_exit:
            ex = bis_raw[ex_i]
            if ex["dir"] == 1 and ex["end_px"] > zg and ex_i + 1 < nb:
                pb = bis_raw[ex_i + 1]
                if pb["dir"] == -1 and pb["end_px"] > zg:
                    _add_sig(ex_i + 1, "3B", "3买", True)
                    break
            if ex["dir"] == -1 and ex["end_px"] < zd and ex_i + 1 < nb:
                pb = bis_raw[ex_i + 1]
                if pb["dir"] == 1 and pb["end_px"] < zd:
                    _add_sig(ex_i + 1, "3S", "3卖", False)
                    break

        # 一买 / 一卖（背驰）：扫描中枢尾部离开段中跌破 ZD 最深（或突破 ZG 最高）的一笔，与进入段同向笔比 MACD 力度
        dn_exits = [k for k in range(s_bi + 2, min(nb, e_bi + 2)) if bis_raw[k]["dir"] == -1 and bis_raw[k]["end_px"] < zd]
        if dn_exits:
            ex_i = min(dn_exits, key=lambda k: bis_raw[k]["end_px"])
            ex = bis_raw[ex_i]
            enter_cands = [bis_raw[k] for k in range(max(0, s_bi - 1), ex_i) if bis_raw[k]["dir"] == -1]
            ref = enter_cands[0] if enter_cands else None
            if ref is not None and ex["end_px"] < ref["end_px"]:
                area_div = ref["macd_area"] > 0 and ex["macd_area"] < ref["macd_area"] * 0.88
                dif_div = ex["peak_dif"] > ref["peak_dif"] and (
                    ref["macd_area"] <= 0 or ex["macd_area"] <= ref["macd_area"] * 1.05
                )
                if area_div or dif_div:
                    _add_sig(ex_i, "1B", "1买", True)
                    if ex_i + 2 < nb:
                        b2 = bis_raw[ex_i + 2]
                        if b2["dir"] == -1 and b2["end_px"] > ex["end_px"]:
                            _add_sig(ex_i + 2, "2B", "2买", True)

        up_exits = [k for k in range(s_bi + 2, min(nb, e_bi + 2)) if bis_raw[k]["dir"] == 1 and bis_raw[k]["end_px"] > zg]
        if up_exits:
            ex_i = max(up_exits, key=lambda k: bis_raw[k]["end_px"])
            ex = bis_raw[ex_i]
            enter_cands = [bis_raw[k] for k in range(max(0, s_bi - 1), ex_i) if bis_raw[k]["dir"] == 1]
            ref = enter_cands[0] if enter_cands else None
            if ref is not None and ex["end_px"] > ref["end_px"]:
                area_div = ref["macd_area"] > 0 and ex["macd_area"] < ref["macd_area"] * 0.88
                dif_div = ex["peak_dif"] < ref["peak_dif"] and (
                    ref["macd_area"] <= 0 or ex["macd_area"] <= ref["macd_area"] * 1.05
                )
                if area_div or dif_div:
                    _add_sig(ex_i, "1S", "1卖", False)
                    if ex_i + 2 < nb:
                        s2 = bis_raw[ex_i + 2]
                        if s2["dir"] == 1 and s2["end_px"] < ex["end_px"]:
                            _add_sig(ex_i + 2, "2S", "2卖", False)

    bis_out = [
        {
            "start_idx": b["start_idx"],
            "end_idx": b["end_idx"],
            "start_px": b["start_px"],
            "end_px": b["end_px"],
            "dir": b["dir"],
            "forming": False,
        }
        for b in bis_raw
    ]
    # 末尾未确认延伸笔（虚线表示，方便看盘衔接最新 K 线）
    last_fx = confirmed[-1]
    rem_start = last_fx["orig"] + 1
    if rem_start + 2 < n:
        if last_fx["type"] == "top":
            rel_i = int(np.argmin(low[rem_start:]))
            end_i = rem_start + rel_i
            end_px = float(low[end_i])
            if end_i - last_fx["orig"] >= 3 and end_px < last_fx["l"]:
                bis_out.append({
                    "start_idx": int(last_fx["orig"] + offset),
                    "end_idx": int(end_i + offset),
                    "start_px": round(last_fx["px"], 2),
                    "end_px": round(end_px, 2),
                    "dir": -1,
                    "forming": True,
                })
        else:
            rel_i = int(np.argmax(high[rem_start:]))
            end_i = rem_start + rel_i
            end_px = float(high[end_i])
            if end_i - last_fx["orig"] >= 3 and end_px > last_fx["h"]:
                bis_out.append({
                    "start_idx": int(last_fx["orig"] + offset),
                    "end_idx": int(end_i + offset),
                    "start_px": round(last_fx["px"], 2),
                    "end_px": round(end_px, 2),
                    "dir": 1,
                    "forming": True,
                })

    zs_out = [
        {
            "start_idx": z["start_idx"],
            "end_idx": z["end_idx"],
            "zg": z["zg"],
            "zd": z["zd"],
            "gg": z["gg"],
            "dd": z["dd"],
        }
        for z in zhongshus_raw
    ]
    sigs_out = [
        {k: v for k, v in s.items() if not k.startswith("_")}
        for s in sorted(signals_by_key.values(), key=lambda x: x["idx"])
    ]
    return {
        "bis": bis_out,
        "zhongshus": zs_out,
        "signals": sigs_out,
        "merged_count": m,
    }


def analyze_kline(kdf, interval="日线"):
    """对 charts._resample_kline 输出的日/周/月 K 线执行全套自动画线与形态/缠论分析。"""
    empty = {
        "sr": [],
        "trendlines": [],
        "channel": None,
        "box": None,
        "fib": None,
        "abc": None,
        "formations": [],
        "chan": {"bis": [], "zhongshus": [], "signals": [], "merged_count": 0},
        "summary": [],
    }
    if kdf is None or len(kdf) < 12:
        return empty

    n_all = len(kdf)
    win_start = max(0, n_all - 360)
    sub = kdf.iloc[win_start:]
    high = sub["high"].to_numpy(dtype=np.float64)
    low = sub["low"].to_numpy(dtype=np.float64)
    close = sub["close"].to_numpy(dtype=np.float64)
    if np.isnan(close).any() or float(close[-1]) <= 0:
        return empty

    if "atr14" in sub.columns:
        atr_arr = sub["atr14"].to_numpy(dtype=np.float64)
    else:
        atr_arr = high - low
    fallback_atr = max(float(np.nanmedian(high - low)), float(close[-1]) * 0.015, 0.01)
    atr_arr = np.where(np.isfinite(atr_arr) & (atr_arr > 0), atr_arr, fallback_atr)
    atr_now = float(atr_arr[-1])

    macd_hist = sub["macd_hist"].to_numpy(dtype=np.float64) if "macd_hist" in sub.columns else np.zeros(len(sub))
    dif = sub["dif"].to_numpy(dtype=np.float64) if "dif" in sub.columns else np.zeros(len(sub))

    sr = _detect_sr(high, low, close, atr_now, win_start, interval)
    trendlines, channel = _detect_trend_and_channel(high, low, close, atr_arr, atr_now, win_start, interval)
    box = _detect_box(high, low, close, atr_now, win_start, interval)
    fib = _detect_fib(high, low, win_start)
    abc, formations = _detect_patterns_and_abc(high, low, close, atr_arr, win_start)
    chan = _detect_chanlun(high, low, macd_hist, dif, win_start)

    summary = []
    n_sup = sum(1 for x in sr if x["kind"] == "support")
    n_res = sum(1 for x in sr if x["kind"] == "resistance")
    if n_sup or n_res:
        summary.append(f"{n_sup}支撑/{n_res}阻力")
    if channel:
        summary.append("上升通道" if channel["kind"] == "up" else "下降通道")
    elif trendlines:
        summary.append("上升趋势线" if trendlines[0]["kind"] == "up" else "下降趋势线")
    if box:
        summary.append(f"{box['status']}" + (f"(目标{box['target']:.2f})" if box.get("target") else ""))
    if formations:
        f0 = formations[0]
        summary.append(f"{f0['name']}·{f0['status']}(目标{f0['target']:.2f})")
    elif abc:
        summary.append(f"{'看涨' if abc['direction'] == 'up' else '看跌'}ABC(1:1={abc['target_100']:.2f})")
    if chan["signals"]:
        ls = chan["signals"][-1]
        summary.append(f"缠论{ls['label']}@{ls['px']:.2f}")
    elif chan["zhongshus"]:
        lz = chan["zhongshus"][-1]
        summary.append(f"缠论中枢[{lz['zd']:.2f}-{lz['zg']:.2f}]")

    return {
        "sr": sr,
        "trendlines": trendlines,
        "channel": channel,
        "box": box,
        "fib": fib,
        "abc": abc,
        "formations": formations,
        "chan": chan,
        "summary": summary,
    }
