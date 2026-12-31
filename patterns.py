"""日/周/月 K 线自动画线、形态识别、支撑阻力、量度推演与标准缠论引擎（纯 NumPy/Python，零新增依赖）。"""
import math

import numpy as np


DRAW_LAYERS = [
    {"key": "sr", "label": "水平支撑/阻力", "desc": "密集成交与拐点聚类，标出距现价空间"},
    {"key": "trend", "label": "趋势线与通道", "desc": "防刺穿趋势线、平行轨道与右侧虚线延伸"},
    {"key": "box", "label": "箱体震荡区间", "desc": "横盘收敛矩形框及突破等幅目标位"},
    {"key": "fib", "label": "斐波那契回撤", "desc": "主波段 0.236~0.786 回调与 1.272/1.618 扩展"},
    {"key": "triangle", "label": "三角/楔形/旗形", "desc": "上升/下降/对称三角、楔形收敛与牛熊旗目标"},
    {"key": "pattern", "label": "经典形态与ABC", "desc": "双顶底、三重顶底、头肩、杯柄与 ABC 推演"},
    {"key": "gap", "label": "未补跳空缺口", "desc": "追踪未完全回补的向上/向下缺口支撑压力带"},
    {"key": "chan", "label": "缠论(笔/段/走势中枢)", "desc": "严格笔、特征序列线段、双级中枢与 1/2/3 买卖点"},
    {"key": "avwap", "label": "锚定VWAP主力成本", "desc": "自动锚定波段高低与放量起爆日，追踪主力动态持仓均价"},
    {"key": "pillar", "label": "涨停/黄金柱攻防线", "desc": "倍量缩守黄金柱与涨停柱，自动画实顶/1/2中轴/实底"},
    {"key": "smc", "label": "SMC订单块与结构", "desc": "机构 BOS/CHoCH 结构突破、未回踩订单块 OB 与失衡区 FVG"},
    {"key": "divergence", "label": "顶/底背离自动连线", "desc": "价格与 MACD/量能共振背离，拐点直连预警顶底反转"},
    {"key": "vp", "label": "成交量分布(POC/价值区)", "desc": "可视区间实时量价分布，标出密集成交 POC 与 70% 价值区"},
]


def _swing_points(high, low, left_right):
    """严格局部高低点检测，返回 (swing_highs, swing_lows)，元素为 (idx, price)。"""
    n = len(high)
    if n < left_right * 2 + 1:
        return [], []

    def extrema(values, sign):
        # 低点取反后与高点共用相同的平台去重规则。只遍历已确认的窗口极值。
        windows = np.lib.stride_tricks.sliding_window_view(sign * np.asarray(values, dtype=np.float64), 2 * left_right + 1)
        center = windows[:, left_right]
        candidates = np.flatnonzero((center >= windows.max(axis=1)) & (center > windows.min(axis=1)))
        points = []
        for j in candidates.tolist():
            i = j + left_right
            if not points or points[-1][0] < j or center[j] > windows[j, left_right + 1:].max():
                points.append((i, float(values[i])))
        return points

    return extrema(high, 1), extrema(low, -1)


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
                end_px = p1 + slope * (n - 1 - i1)
                proj_px = p1 + slope * (n - 1 + proj_ext - i1)
                too_broken = last_close < end_px - 2.5 * atr_now if is_up else last_close > end_px + 2.5 * atr_now
                if end_px <= 0 or proj_px <= 0 or too_broken:
                    continue
                ys = p1 + slope * np.arange(n - i1, dtype=np.float64)
                atrs = atr_arr[i1:n]
                violations = close[i1:n] < ys - 0.5 * atrs if is_up else close[i1:n] > ys + 0.5 * atrs
                viol = np.count_nonzero(violations)
                if viol > max(1, int(0.03 * (n - i1))):
                    continue
                touches = np.count_nonzero(np.abs((low if is_up else high)[i1:n] - ys) <= 0.65 * atrs)
                broken = last_close < end_px - 0.8 * atr_now if is_up else last_close > end_px + 0.8 * atr_now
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

    # 为评分最高且未破位的主导趋势线构造平行通道（要求对侧轨道至少 2 次独立触碰，避免无依据硬画平行轨）
    channel = None
    active_lines = [x for x in raw_lines if not x["broken"]]
    dom = max(active_lines, key=lambda x: x["_score"]) if active_lines else None
    if dom is not None:
        i1 = dom["_i1_local"]
        slope = dom["_slope"]
        p1 = dom["p1"]
        xs = np.arange(i1, n, dtype=np.float64)
        base_ys = p1 + slope * (xs - i1)
        ch_atrs = atr_arr[i1:n]

        def _opp_distinct_touches(vals, rail_ys):
            cnt, last_t = 0, -5
            for idx_t in np.flatnonzero(np.abs(vals - rail_ys) <= 0.85 * ch_atrs):
                it = int(idx_t)
                if it - last_t >= 4:
                    cnt += 1
                    last_t = it
            return cnt

        if dom["kind"] == "up":
            diffs = high[i1:n] - base_ys
            ch_w = float(np.percentile(diffs, 95))
            if 2.2 * atr_now <= ch_w <= 0.55 * last_close and _opp_distinct_touches(high[i1:n], base_ys + ch_w) >= 2:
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
            if 2.2 * atr_now <= ch_w <= 0.55 * last_close and _opp_distinct_touches(low[i1:n], base_ys - ch_w) >= 2:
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


def _detect_triangle_wedge_flag(high, low, close, atr_arr, atr_now, offset, interval, *, include_flag=True):
    """自动识别收敛三角形（上升/下降/对称）、楔形（上升/下降）及旗形（牛旗/熊旗）与突破等幅目标。"""
    n = len(close)
    if n < 22:
        return None, None
    last_c = float(close[-1])
    proj_ext = 12

    # ---------- 1. 收敛三角形 & 楔形 ----------
    win = min(n, 140)
    s0 = n - win
    lr = 3 if (win >= 50 and interval != "月线") else 2
    sh_raw, sl_raw = _swing_points(high[s0:], low[s0:], lr)
    sh = [(i + s0, p) for i, p in sh_raw]
    sl = [(i + s0, p) for i, p in sl_raw]

    best_tri = None
    hi_pairs = []
    for a in range(len(sh)):
        for b in range(a + 1, len(sh)):
            i1, p1 = sh[a]
            i2, p2 = sh[b]
            if i2 - i1 >= 6 and i2 >= n - 55:
                hi_pairs.append((i1, p1, i2, p2, (p2 - p1) / float(i2 - i1)))
    lo_pairs = []
    for a in range(len(sl)):
        for b in range(a + 1, len(sl)):
            i1, p1 = sl[a]
            i2, p2 = sl[b]
            if i2 - i1 >= 6 and i2 >= n - 55:
                lo_pairs.append((i1, p1, i2, p2, (p2 - p1) / float(i2 - i1)))

    # 限制组合规模以保 O(1) 毫秒级耗时（只取最近的 14 条候选上下边）
    hi_pairs = hi_pairs[-14:]
    lo_pairs = lo_pairs[-14:]

    for hi1, hp1, hi2, hp2, kh in hi_pairs:
        for li1, lp1, li2, lp2, kl in lo_pairs:
            pat_s = min(hi1, li1)
            pat_e = max(hi2, li2)
            span = pat_e - pat_s
            if span < 14 or span > 110 or pat_e < n - 24:
                continue
            ov = min(hi2, li2) - max(hi1, li1)
            if ov < max(4, int(0.35 * span)):
                continue
            # 两条边起点不能过于错位，避免反向外推落入无 K 线的空白区域
            if abs(hi1 - li1) > max(8, int(0.40 * span)):
                continue
            # 必须向右收敛：kl > kh
            if kl - kh <= 1e-9:
                continue
            hi_s = hp1 + kh * (pat_s - hi1)
            lo_s = lp1 + kl * (pat_s - li1)
            hi_e = hp1 + kh * (pat_e - hi1)
            lo_e = lp1 + kl * (pat_e - li1)
            w_start = hi_s - lo_s
            w_end = hi_e - lo_e
            if lo_s <= 0 or w_start <= 0 or w_end <= 0:
                continue
            if lo_s < float(np.min(low[pat_s : pat_e + 1])) - 1.5 * atr_now or hi_s > float(np.max(high[pat_s : pat_e + 1])) + 1.5 * atr_now:
                continue
            if w_start / lo_s < 0.05 or w_start / lo_s > 0.55:
                continue
            if not (0.12 <= w_end / w_start <= 0.65):
                continue
            # 交点必须在右侧合理范围内
            apex_x = pat_e + w_end / (kl - kh)
            if apex_x <= pat_e or apex_x > pat_e + max(40, span * 1.5):
                continue

            # 收敛区间内部防刺穿校验（严禁 K 线大幅穿透上下沿）
            def _distinct_touches(mask, min_gap=3):
                cnt = 0
                last_t = -min_gap - 1
                for idx_t in np.flatnonzero(mask):
                    it = int(idx_t)
                    if it - last_t >= min_gap:
                        cnt += 1
                        last_t = it
                return cnt

            xs = np.arange(pat_s, pat_e + 1, dtype=np.float64)
            hi_ys = hp1 + kh * (xs - hi1)
            lo_ys = lp1 + kl * (xs - li1)
            atrs = atr_arr[pat_s : pat_e + 1]
            c_seg = close[pat_s : pat_e + 1]
            h_seg = high[pat_s : pat_e + 1]
            l_seg = low[pat_s : pat_e + 1]
            viol_up = int(np.sum(c_seg > hi_ys + 0.35 * atrs))
            viol_dn = int(np.sum(c_seg < lo_ys - 0.35 * atrs))
            deep_breach = bool(np.any(
                (c_seg > hi_ys + 0.75 * atrs)
                | (c_seg < lo_ys - 0.75 * atrs)
                | (h_seg > hi_ys + 1.25 * atrs)
                | (l_seg < lo_ys - 1.25 * atrs)
            ))
            max_v = max(1, int(0.03 * (span + 1)))
            if deep_breach or viol_up > max_v or viol_dn > max_v:
                continue

            t_up = _distinct_touches(np.abs(h_seg - hi_ys) <= 0.55 * atrs)
            t_dn = _distinct_touches(np.abs(l_seg - lo_ys) <= 0.55 * atrs)
            if t_up < 2 or t_dn < 2 or (t_up + t_dn) < 4:
                continue

            # 精确分类：归一化斜率 (总斜移 / 开口高度)
            nk_h = (kh * span) / w_start
            nk_l = (kl * span) / w_start
            if abs(nk_h) <= 0.22 and nk_l > 0.22:
                kind, name, bias = "asc_triangle", "上升三角形", "up"
            elif abs(nk_l) <= 0.22 and nk_h < -0.22:
                kind, name, bias = "desc_triangle", "下降三角形", "down"
            elif nk_h < -0.22 and nk_l > 0.22:
                kind, name, bias = "sym_triangle", "对称三角形", "neutral"
            elif nk_h > 0.22 and nk_l > 0.22 and (nk_l - nk_h) >= 0.32 and w_end / w_start <= 0.56 and span >= 18 and (t_up + t_dn) >= 5:
                kind, name, bias = "rising_wedge", "上升楔形", "down"
            elif nk_h < -0.22 and nk_l < -0.22 and (nk_l - nk_h) >= 0.32 and w_end / w_start <= 0.56 and span >= 18 and (t_up + t_dn) >= 5:
                kind, name, bias = "falling_wedge", "下降楔形", "up"
            else:
                continue

            # 评估突破状态与延伸终点
            eval_e = min(n - 1, int(math.floor(apex_x)) - 1)
            if eval_e < pat_e:
                eval_e = pat_e
            hi_now = hp1 + kh * (eval_e - hi1)
            lo_now = lp1 + kl * (eval_e - li1)
            if hi_now <= lo_now:
                eval_e = pat_e
                hi_now, lo_now = hi_e, lo_e

            # 校验 pat_e 之后至 eval_e 的延续区间，防止后段 K 线刺穿上下沿却仍被判为有效收敛
            if last_c > hi_now + 0.25 * atr_now:
                # 突破后若又大幅砸回下沿下方则视为失效
                if pat_e < n - 1:
                    post_xs = np.arange(pat_e, n, dtype=np.float64)
                    post_lo = lp1 + kl * (post_xs - li1)
                    if bool(np.any(close[pat_e:] < post_lo - 0.6 * atr_arr[pat_e:])):
                        continue
                # 将收敛实体终点精确对齐到首个突破确认 K 线，避免把突破后十几根行情误包进三角实体
                brk_xs = np.arange(pat_e, eval_e + 1, dtype=np.float64)
                brk_hi = hp1 + kh * (brk_xs - hi1)
                brk_hits = np.flatnonzero(close[pat_e : eval_e + 1] > brk_hi + 0.25 * atr_arr[pat_e : eval_e + 1])
                if not brk_hits.size:
                    continue
                eval_e = int(pat_e + int(brk_hits[0]))
                hi_now = hp1 + kh * (eval_e - hi1)
                lo_now = lp1 + kl * (eval_e - li1)
                if eval_e - 1 > pat_e:
                    pre_xs = np.arange(pat_e + 1, eval_e, dtype=np.float64)
                    pre_lo = lp1 + kl * (pre_xs - li1)
                    if bool(np.any(close[pat_e + 1 : eval_e] < pre_lo - 0.75 * atr_arr[pat_e + 1 : eval_e])):
                        continue
                # 突破后现价必须仍站稳在突破位上方且距今不超过 15 根，过滤已跌回内部的假突破
                if hi_now <= lo_now or last_c < hi_now or (n - 1 - eval_e) > 15:
                    continue
                direction = "up"
                target = round(hi_now + w_start, 2)
                reached = last_c >= target
                status = "突破达标" if reached else "向上突破"
            elif last_c < lo_now - 0.25 * atr_now:
                if pat_e < n - 1:
                    post_xs = np.arange(pat_e, n, dtype=np.float64)
                    post_hi = hp1 + kh * (post_xs - hi1)
                    if bool(np.any(close[pat_e:] > post_hi + 0.6 * atr_arr[pat_e:])):
                        continue
                brk_xs = np.arange(pat_e, eval_e + 1, dtype=np.float64)
                brk_lo = lp1 + kl * (brk_xs - li1)
                brk_hits = np.flatnonzero(close[pat_e : eval_e + 1] < brk_lo - 0.25 * atr_arr[pat_e : eval_e + 1])
                if not brk_hits.size:
                    continue
                eval_e = int(pat_e + int(brk_hits[0]))
                hi_now = hp1 + kh * (eval_e - hi1)
                lo_now = lp1 + kl * (eval_e - li1)
                if eval_e - 1 > pat_e:
                    pre_xs = np.arange(pat_e + 1, eval_e, dtype=np.float64)
                    pre_hi = hp1 + kh * (pre_xs - hi1)
                    if bool(np.any(close[pat_e + 1 : eval_e] > pre_hi + 0.75 * atr_arr[pat_e + 1 : eval_e])):
                        continue
                # 破位后现价必须仍在破位点下方且距今不超过 15 根，过滤已拉回内部的假破位
                if hi_now <= lo_now or last_c > lo_now or (n - 1 - eval_e) > 15:
                    continue
                direction = "down"
                target = round(max(0.01, lo_now - w_start), 2)
                reached = last_c <= target
                status = "破位达标" if reached else "向下破位"
            else:
                # 已超过交点却未突破的过期三角直接放弃，不再伪标为“收敛整理”
                if apex_x <= n - 1:
                    continue
                direction = bias
                target = None
                reached = False
                status = "收敛整理"
                eval_e = n - 1
                hi_now = hp1 + kh * (eval_e - hi1)
                lo_now = lp1 + kl * (eval_e - li1)
                if hi_now <= lo_now:
                    continue
                if eval_e > pat_e:
                    ext_xs = np.arange(pat_e + 1, eval_e + 1, dtype=np.float64)
                    ext_hi = hp1 + kh * (ext_xs - hi1)
                    ext_lo = lp1 + kl * (ext_xs - li1)
                    ext_atr = atr_arr[pat_e + 1 : eval_e + 1]
                    ext_c = close[pat_e + 1 : eval_e + 1]
                    ext_h = high[pat_e + 1 : eval_e + 1]
                    ext_l = low[pat_e + 1 : eval_e + 1]
                    ext_viol_up = int(np.sum(ext_c > ext_hi + 0.35 * ext_atr))
                    ext_viol_dn = int(np.sum(ext_c < ext_lo - 0.35 * ext_atr))
                    ext_deep = bool(np.any(
                        (ext_c > ext_hi + 0.75 * ext_atr)
                        | (ext_c < ext_lo - 0.75 * ext_atr)
                        | (ext_h > ext_hi + 1.25 * ext_atr)
                        | (ext_l < ext_lo - 1.25 * ext_atr)
                    ))
                    full_max_v = max(1, int(0.03 * (eval_e - pat_s + 1)))
                    if ext_deep or (viol_up + ext_viol_up) > full_max_v or (viol_dn + ext_viol_dn) > full_max_v:
                        continue
                    viol_up += ext_viol_up
                    viol_dn += ext_viol_dn

            conv_score = (1.0 - w_end / w_start) * 4.0
            recency = (pat_e / max(1, n - 1)) * 4.0
            score = (t_up + t_dn) * 1.5 + conv_score + recency - (viol_up + viol_dn) * 2.0 + (1.5 if status in ("收敛整理", "向上突破", "向下破位") else 0.0)
            if best_tri is None or score > best_tri["_score"]:
                apex_clamped = min(float(n - 1 + proj_ext), apex_x)
                apex_hi_px = max(0.01, hp1 + kh * (apex_clamped - hi1))
                apex_lo_px = apex_hi_px if apex_clamped >= apex_x - 1e-6 else max(0.01, lp1 + kl * (apex_clamped - li1))
                best_tri = {
                    "_score": score,
                    "kind": kind,
                    "name": name,
                    "direction": direction,
                    "status": status,
                    "reached": reached,
                    "start_idx": int(pat_s + offset),
                    "end_idx": int(eval_e + offset),
                    "hi_start": round(hi_s, 2),
                    "lo_start": round(lo_s, 2),
                    "hi_end": round(hi_now, 2),
                    "lo_end": round(lo_now, 2),
                    "apex_idx": round(float(apex_clamped + offset), 1),
                    "apex_px": round(apex_hi_px, 2),
                    "apex_hi_px": round(apex_hi_px, 2),
                    "apex_lo_px": round(apex_lo_px, 2),
                    "target": target,
                    "proj_idx": int(n - 1 + proj_ext + offset),
                }

    tri_out = {k: v for k, v in best_tri.items() if not k.startswith("_")} if best_tri else None
    if not include_flag:
        return tri_out, None

    # ---------- 2. 旗形整理（牛旗 / 熊旗） ----------
    valid_c = close[close > 0]
    med_atr_pct = float(np.nanmedian(atr_arr[close > 0] / valid_c)) if valid_c.size else 0.025
    if not math.isfinite(med_atr_pct) or med_atr_pct <= 0:
        med_atr_pct = 0.025
    min_pole_pct = max(0.11, min(0.24, 3.8 * med_atr_pct))

    best_flag = None
    for tail_off in (0, 1, 2, 3, 5, 7):
        e_i = n - 1 - tail_off
        if e_i < 16:
            continue
        for fw in (20, 14, 10, 7):
            f_s = e_i - fw + 1
            if f_s < 6:
                continue
            for pl in (15, 10, 6):
                p_s = f_s - pl
                if p_s < 0:
                    continue
                h_flag = high[f_s : e_i + 1]
                l_flag = low[f_s : e_i + 1]
                c_flag = close[f_s : e_i + 1]
                xf = np.arange(fw, dtype=np.float64)
                xm = xf - xf.mean()
                denom = float(np.dot(xm, xm))
                if denom <= 0:
                    continue
                f_slope = float(np.dot(xm, c_flag - c_flag.mean()) / denom)
                fit = c_flag.mean() + f_slope * xm
                up_off = float(np.percentile(h_flag - fit, 92))
                dn_off = float(np.percentile(fit - l_flag, 92))
                ch_h = up_off + dn_off
                if ch_h <= 0:
                    continue

                # 牛旗：急涨旗杆 + 温和回撤平行旗面
                pole_lo_rel = int(np.argmin(low[p_s : f_s + 1]))
                pole_hi_rel = int(np.argmax(high[p_s : f_s + 1]))
                pole_lo = float(low[p_s + pole_lo_rel])
                pole_hi = float(high[p_s + pole_hi_rel])
                if pole_lo > 0 and pole_hi_rel > pole_lo_rel and (f_s - (p_s + pole_hi_rel)) <= 2:
                    pole_h = pole_hi - pole_lo
                    if pole_h / pole_lo >= min_pole_pct:
                        flag_lo = float(np.min(l_flag))
                        flag_hi = float(np.max(h_flag))
                        retrace = (pole_hi - flag_lo) / pole_h
                        pole_slope = pole_h / max(1.0, float(pole_hi_rel - pole_lo_rel))
                        if (
                            0.08 <= retrace <= 0.48
                            and -0.45 * pole_slope <= f_slope <= 0.08 * atr_now
                            and ch_h <= 0.46 * pole_h
                            and flag_hi <= pole_hi + 0.5 * atr_now
                        ):
                            hi_s_f = float(fit[0] + up_off)
                            hi_e_f = float(fit[-1] + up_off)
                            lo_s_f = float(fit[0] - dn_off)
                            lo_e_f = float(fit[-1] - dn_off)
                            if tail_off == 0 or last_c > hi_e_f:
                                broken = last_c > hi_e_f + 0.15 * atr_now
                                target = round(flag_lo + pole_h, 2)
                                reached = last_c >= target
                                status = "突破达标" if (broken and reached) else ("向上突破" if broken else "旗面蓄势")
                                sc = (pole_h / pole_lo) * 10.0 + (1.0 - retrace) * 3.0 - tail_off * 0.4
                                if best_flag is None or sc > best_flag["_score"]:
                                    best_flag = {
                                        "_score": sc,
                                        "kind": "bull_flag",
                                        "name": "牛旗整理",
                                        "direction": "up",
                                        "status": status,
                                        "reached": reached,
                                        "pole_start_idx": int(p_s + pole_lo_rel + offset),
                                        "pole_start_px": round(pole_lo, 2),
                                        "pole_end_idx": int(p_s + pole_hi_rel + offset),
                                        "pole_end_px": round(pole_hi, 2),
                                        "start_idx": int(f_s + offset),
                                        "end_idx": int(e_i + offset),
                                        "hi_start": round(hi_s_f, 2),
                                        "lo_start": round(lo_s_f, 2),
                                        "hi_end": round(hi_e_f, 2),
                                        "lo_end": round(lo_e_f, 2),
                                        "target": target,
                                        "proj_idx": int(n - 1 + proj_ext + offset),
                                    }

                # 熊旗：急跌旗杆 + 温和反弹平行旗面
                if pole_hi > 0 and pole_lo_rel > pole_hi_rel and (f_s - (p_s + pole_lo_rel)) <= 2:
                    pole_h = pole_hi - pole_lo
                    if pole_h / pole_hi >= min_pole_pct:
                        flag_lo = float(np.min(l_flag))
                        flag_hi = float(np.max(h_flag))
                        retrace = (flag_hi - pole_lo) / pole_h
                        pole_slope = pole_h / max(1.0, float(pole_lo_rel - pole_hi_rel))
                        if (
                            0.08 <= retrace <= 0.48
                            and -0.08 * atr_now <= f_slope <= 0.45 * pole_slope
                            and ch_h <= 0.46 * pole_h
                            and flag_lo >= pole_lo - 0.5 * atr_now
                        ):
                            hi_s_f = float(fit[0] + up_off)
                            hi_e_f = float(fit[-1] + up_off)
                            lo_s_f = float(fit[0] - dn_off)
                            lo_e_f = float(fit[-1] - dn_off)
                            if tail_off == 0 or last_c < lo_e_f:
                                broken = last_c < lo_e_f - 0.15 * atr_now
                                target = round(max(0.01, flag_hi - pole_h), 2)
                                reached = last_c <= target
                                status = "破位达标" if (broken and reached) else ("向下破位" if broken else "旗面整理")
                                sc = (pole_h / pole_hi) * 10.0 + (1.0 - retrace) * 3.0 - tail_off * 0.4
                                if best_flag is None or sc > best_flag["_score"]:
                                    best_flag = {
                                        "_score": sc,
                                        "kind": "bear_flag",
                                        "name": "熊旗整理",
                                        "direction": "down",
                                        "status": status,
                                        "reached": reached,
                                        "pole_start_idx": int(p_s + pole_hi_rel + offset),
                                        "pole_start_px": round(pole_hi, 2),
                                        "pole_end_idx": int(p_s + pole_lo_rel + offset),
                                        "pole_end_px": round(pole_lo, 2),
                                        "start_idx": int(f_s + offset),
                                        "end_idx": int(e_i + offset),
                                        "hi_start": round(hi_s_f, 2),
                                        "lo_start": round(lo_s_f, 2),
                                        "hi_end": round(hi_e_f, 2),
                                        "lo_end": round(lo_e_f, 2),
                                        "target": target,
                                        "proj_idx": int(n - 1 + proj_ext + offset),
                                    }

    flag_out = {k: v for k, v in best_flag.items() if not k.startswith("_")} if best_flag else None
    return tri_out, flag_out


def _detect_gaps(high, low, close, atr_arr, offset):
    """自动识别尚未完全回补的向上/向下跳空缺口带（实时扣减部分回补后的剩余有效缺口区）。"""
    n = len(close)
    if n < 5:
        return []
    win = min(n, 160)
    s0 = n - win
    up_gaps, dn_gaps = [], []
    # 从最新一根反向扫描并实时维护后缀极值，O(n) 精确追踪剩余未补缺口
    suf_min_low = float(low[-1])
    suf_max_high = float(high[-1])

    for i in range(n - 1, max(0, s0), -1):
        prev_h = float(high[i - 1])
        prev_l = float(low[i - 1])
        prev_c = float(close[i - 1])
        cur_h = float(high[i])
        cur_l = float(low[i])
        min_gap = max(0.004 * prev_c, 0.25 * float(atr_arr[i]))
        if cur_l > prev_h and (cur_l - prev_h) >= min_gap:
            if suf_min_low > prev_h:
                rem_hi = min(cur_l, suf_min_low)
                if rem_hi - prev_h >= min_gap * 0.4:
                    up_gaps.append({
                        "kind": "up",
                        "start_idx": int(i - 1 + offset),
                        "end_idx": int(n - 1 + offset),
                        "bot": round(prev_h, 2),
                        "top": round(rem_hi, 2),
                        "partial": rem_hi < cur_l - 1e-6,
                    })
        elif cur_h < prev_l and (prev_l - cur_h) >= min_gap:
            if suf_max_high < prev_l:
                rem_lo = max(cur_h, suf_max_high)
                if prev_l - rem_lo >= min_gap * 0.4:
                    dn_gaps.append({
                        "kind": "down",
                        "start_idx": int(i - 1 + offset),
                        "end_idx": int(n - 1 + offset),
                        "bot": round(rem_lo, 2),
                        "top": round(prev_l, 2),
                        "partial": rem_lo > cur_h + 1e-6,
                    })
        if cur_l < suf_min_low:
            suf_min_low = cur_l
        if cur_h > suf_max_high:
            suf_max_high = cur_h

    # 最多保留最近 2 个向上未补缺口（支撑）+ 2 个向下未补缺口（压力），保持图面清爽
    return up_gaps[:2] + dn_gaps[:2]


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
            elif (ext_lo > 0 and (hi - ext_lo) / ext_lo >= min_pct) or (ext_lo <= 0 and hi > 0 and (hi - ext_lo) >= max(abs(ext_lo), hi) * min_pct):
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
            if min(ls["px"], n1["px"], hd["px"], n2["px"], rs["px"]) <= 0:
                continue
            # 头肩顶
            if ls["type"] == "H" and n1["type"] == "L" and hd["type"] == "H" and n2["type"] == "L" and rs["type"] == "H":
                sh_max = max(ls["px"], rs["px"])
                n_avg = (n1["px"] + n2["px"]) / 2.0
                hd_h = hd["px"] - n_avg
                sh_h = min(ls["px"], rs["px"]) - n_avg
                if (
                    hd["px"] > sh_max * 1.02
                    and abs(ls["px"] - rs["px"]) / sh_max <= 0.06
                    and abs(n1["px"] - n2["px"]) / max(n1["px"], n2["px"]) <= 0.05
                    and n2["idx"] > n1["idx"]
                    and (n1["idx"] - ls["idx"]) >= 4
                    and (rs["idx"] - n2["idx"]) >= 3
                    and hd_h > 0 and sh_h >= 0.28 * hd_h
                ):
                    nslope = (n2["px"] - n1["px"]) / float(n2["idx"] - n1["idx"])
                    neck_now = n1["px"] + nslope * (n - 1 - n1["idx"])
                    if neck_now <= 0 or abs(neck_now - n_avg) > 0.35 * n_avg:
                        continue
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
                n_avg = (n1["px"] + n2["px"]) / 2.0
                hd_d = n_avg - hd["px"]
                sh_d = n_avg - max(ls["px"], rs["px"])
                if (
                    hd["px"] < sh_min * 0.98
                    and abs(ls["px"] - rs["px"]) / max(ls["px"], rs["px"]) <= 0.06
                    and abs(n1["px"] - n2["px"]) / max(n1["px"], n2["px"]) <= 0.05
                    and n2["idx"] > n1["idx"]
                    and (n1["idx"] - ls["idx"]) >= 4
                    and (rs["idx"] - n2["idx"]) >= 3
                    and hd_d > 0 and sh_d >= 0.28 * hd_d
                ):
                    nslope = (n2["px"] - n1["px"]) / float(n2["idx"] - n1["idx"])
                    neck_now = n1["px"] + nslope * (n - 1 - n1["idx"])
                    if neck_now <= 0 or abs(neck_now - n_avg) > 0.35 * n_avg:
                        continue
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
            # 三重顶：三高点相近（<=3.5%）+ 两低点相近（<=5%）；若第3顶仍在末端创出新高放量突破则属于三重底突破而非三重顶
            if ls["type"] == "H" and n1["type"] == "L" and hd["type"] == "H" and n2["type"] == "L" and rs["type"] == "H":
                t_max = max(ls["px"], hd["px"], rs["px"])
                t_min = min(ls["px"], hd["px"], rs["px"])
                n_avg = (n1["px"] + n2["px"]) / 2.0
                if (
                    (t_max - t_min) / t_max <= 0.035
                    and abs(n1["px"] - n2["px"]) / max(n1["px"], n2["px"]) <= 0.05
                    and (t_max - n_avg) / t_max >= 0.05
                    and n2["idx"] > n1["idx"]
                ):
                    if last_c > t_max * 1.03 or (rs["idx"] >= n - 2 and last_c > max(ls["px"], hd["px"])):
                        continue
                    nslope = (n2["px"] - n1["px"]) / float(n2["idx"] - n1["idx"])
                    neck_now = n1["px"] + nslope * (n - 1 - n1["idx"])
                    if neck_now <= 0 or abs(neck_now - n_avg) > 0.35 * n_avg:
                        continue
                    height = (ls["px"] + hd["px"] + rs["px"]) / 3.0 - n_avg
                    target = round(max(0.01, neck_now - height), 2)
                    reached = last_c <= target
                    formations.append({
                        "kind": "triple_top",
                        "name": "三重顶",
                        "direction": "down",
                        "status": "已达目标" if reached else ("已跌破颈线" if last_c < neck_now else "颈线观察"),
                        "reached": reached,
                        "points": [
                            {"idx": int(ls["idx"] + offset), "px": round(ls["px"], 2), "label": "顶1"},
                            {"idx": int(n1["idx"] + offset), "px": round(n1["px"], 2), "label": ""},
                            {"idx": int(hd["idx"] + offset), "px": round(hd["px"], 2), "label": "顶2"},
                            {"idx": int(n2["idx"] + offset), "px": round(n2["px"], 2), "label": ""},
                            {"idx": int(rs["idx"] + offset), "px": round(rs["px"], 2), "label": "顶3"},
                        ],
                        "neckline": {
                            "i1": int(n1["idx"] + offset), "p1": round(n1["px"], 2),
                            "i2": int(n - 1 + offset), "p2": round(neck_now, 2),
                        },
                        "target": target,
                        "proj_idx": proj_idx,
                    })
                    break
            # 三重底：三低点相近（<=3.5%）+ 两高点相近（<=5%）；若第3底仍在末端创新低破位则属三重顶破位而非三重底
            if ls["type"] == "L" and n1["type"] == "H" and hd["type"] == "L" and n2["type"] == "H" and rs["type"] == "L":
                b_max = max(ls["px"], hd["px"], rs["px"])
                b_min = min(ls["px"], hd["px"], rs["px"])
                n_avg = (n1["px"] + n2["px"]) / 2.0
                if (
                    (b_max - b_min) / b_max <= 0.035
                    and abs(n1["px"] - n2["px"]) / max(n1["px"], n2["px"]) <= 0.05
                    and (n_avg - b_min) / n_avg >= 0.05
                    and n2["idx"] > n1["idx"]
                ):
                    if last_c < b_min * 0.97 or (rs["idx"] >= n - 2 and last_c < min(ls["px"], hd["px"])):
                        continue
                    nslope = (n2["px"] - n1["px"]) / float(n2["idx"] - n1["idx"])
                    neck_now = n1["px"] + nslope * (n - 1 - n1["idx"])
                    if neck_now <= 0 or abs(neck_now - n_avg) > 0.35 * n_avg:
                        continue
                    height = n_avg - (ls["px"] + hd["px"] + rs["px"]) / 3.0
                    target = round(neck_now + height, 2)
                    reached = last_c >= target
                    formations.append({
                        "kind": "triple_bottom",
                        "name": "三重底",
                        "direction": "up",
                        "status": "已达目标" if reached else ("已突破颈线" if last_c > neck_now else "颈线观察"),
                        "reached": reached,
                        "points": [
                            {"idx": int(ls["idx"] + offset), "px": round(ls["px"], 2), "label": "底1"},
                            {"idx": int(n1["idx"] + offset), "px": round(n1["px"], 2), "label": ""},
                            {"idx": int(hd["idx"] + offset), "px": round(hd["px"], 2), "label": "底2"},
                            {"idx": int(n2["idx"] + offset), "px": round(n2["px"], 2), "label": ""},
                            {"idx": int(rs["idx"] + offset), "px": round(rs["px"], 2), "label": "底3"},
                        ],
                        "neckline": {
                            "i1": int(n1["idx"] + offset), "p1": round(n1["px"], 2),
                            "i2": int(n - 1 + offset), "p2": round(neck_now, 2),
                        },
                        "target": target,
                        "proj_idx": proj_idx,
                    })
                    break

    # 2.5 杯柄形态（Cup & Handle）：在未跌破颈线的双顶之前优先识别真正的圆弧杯底+浅回撤柄部（避免把杯柄误判为看跌M头）
    if not formations and n >= 32:
        win_c = min(n, 160)
        s_c = n - win_c
        best_ch = None
        for h_len in range(4, min(23, n - 24)):
            i_r_cand_s = max(s_c + 18, n - 1 - h_len - 2)
            i_r_cand_e = min(n - 4, n - 1 - h_len + 2)
            if i_r_cand_s > i_r_cand_e:
                continue
            i_r = i_r_cand_s + int(np.argmax(high[i_r_cand_s : i_r_cand_e + 1]))
            hr = float(high[i_r])
            if hr <= 0 or n - 1 - i_r < 3:
                continue
            l_s = max(s_c, i_r - 115)
            l_e = i_r - 16
            if l_s >= l_e:
                continue
            i_l = l_s + int(np.argmax(high[l_s : l_e + 1]))
            hl = float(high[i_l])
            if hl <= 0 or abs(hr - hl) / max(hl, hr) > 0.06:
                continue
            cup_len = i_r - i_l
            if cup_len < 18:
                continue
            b_s = i_l + max(4, cup_len // 6)
            b_e = i_r - max(4, cup_len // 6)
            if b_s >= b_e:
                continue
            i_b = b_s + int(np.argmin(low[b_s : b_e + 1]))
            hb = float(low[i_b])
            rim = max(hl, hr)
            depth = rim - hb
            depth_pct = depth / rim
            if not (0.12 <= depth_pct <= 0.48):
                continue
            if float(np.max(high[i_l + 2 : i_r - 1])) > rim * 1.03:
                continue
            q1 = i_l + cup_len // 4
            q3 = i_r - cup_len // 4
            if float(np.median(close[q1 : q3 + 1])) > rim - 0.30 * depth:
                continue
            hdl_lows = low[i_r + 1 :]
            hdl_rel = int(np.argmin(hdl_lows))
            i_hdl = i_r + 1 + hdl_rel
            h_lo = float(hdl_lows[hdl_rel])
            hdl_depth = hr - h_lo
            if hdl_depth <= 0 or hdl_depth > 0.42 * depth or h_lo < hb + 0.50 * depth:
                continue
            if last_c < h_lo * 0.97:
                continue
            target = round(rim + depth, 2)
            reached = last_c >= target
            broken = last_c > rim
            sc = cup_len * 0.1 + (1.0 - hdl_depth / depth) * 4.0 - abs(hr - hl) / rim * 20.0
            if best_ch is None or sc > best_ch["_score"]:
                best_ch = {
                    "_score": sc,
                    "kind": "cup_handle",
                    "name": "杯柄形态",
                    "direction": "up",
                    "status": "已达目标" if reached else ("已突破杯口" if broken else "柄部蓄势"),
                    "reached": reached,
                    "points": [
                        {"idx": int(i_l + offset), "px": round(hl, 2), "label": "左杯沿"},
                        {"idx": int(i_b + offset), "px": round(hb, 2), "label": "杯底"},
                        {"idx": int(i_r + offset), "px": round(hr, 2), "label": "右杯沿"},
                        {"idx": int(i_hdl + offset), "px": round(h_lo, 2), "label": "柄底"},
                    ],
                    "neckline": {
                        "i1": int(i_l + offset), "p1": round(rim, 2),
                        "i2": int(n - 1 + offset), "p2": round(rim, 2),
                    },
                    "target": target,
                    "proj_idx": proj_idx,
                }
        if best_ch is not None:
            formations.append({k: v for k, v in best_ch.items() if not k.startswith("_")})

    # 若未命中头肩/三重/杯柄形态，检测最近双顶(M头)/双底(W底)
    if not formations and len(pivs) >= 3:
        for start in range(len(pivs) - 3, max(-1, len(pivs) - 7), -1):
            p1, nk, p2 = pivs[start : start + 3]
            if p2["idx"] < n - 40 or (p2["idx"] - p1["idx"]) < 5:
                continue
            if min(p1["px"], nk["px"], p2["px"]) <= 0:
                continue
            if p1["type"] == "H" and nk["type"] == "L" and p2["type"] == "H":
                top_max = max(p1["px"], p2["px"])
                if abs(p1["px"] - p2["px"]) / top_max <= 0.035 and (top_max - nk["px"]) / top_max >= 0.05:
                    if last_c > top_max * 1.005:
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
                    if last_c < bot_min * 0.995:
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


def _chan_merge_char_seq(elems, merge_dir):
    """标准缠论特征序列包含关系处理（遵循第71课：新极值吞噬前一特征元素时不跨转折点合并，避免制造假缺口）。"""
    merged = []
    for el in elems:
        cur = dict(el)
        if not merged:
            merged.append(cur)
            continue
        prev = merged[-1]
        # 新极值元素向外吞噬前元素（即一笔强反向突破前特征元素）：保留为独立第二元素，不跨转折合并
        if merge_dir > 0 and cur["h"] > prev["h"] and cur["l"] < prev["l"]:
            merged.append(cur)
            continue
        if merge_dir < 0 and cur["l"] < prev["l"] and cur["h"] > prev["h"]:
            merged.append(cur)
            continue
        contained = (cur["h"] <= prev["h"] and cur["l"] >= prev["l"]) or (prev["h"] <= cur["h"] and prev["l"] >= cur["l"])
        if not contained:
            merged.append(cur)
            continue
        if merge_dir > 0:
            if cur["h"] >= prev["h"]:
                prev["h"] = cur["h"]
                prev["ext_bi"] = cur["ext_bi"]
            if cur["l"] > prev["l"]:
                prev["l"] = cur["l"]
        else:
            if cur["h"] < prev["h"]:
                prev["h"] = cur["h"]
            if cur["l"] <= prev["l"]:
                prev["l"] = cur["l"]
                prev["ext_bi"] = cur["ext_bi"]
        prev["bi_end"] = cur["bi_end"]
    return merged


def _chan_has_reverse_fractal(bis_raw, rev_start_bi, rev_dir, ref_extreme_px):
    """缠论线段破坏第二种情况（特征序列存在缺口）：反向特征序列在未破前极值前形成反向分型。"""
    nb = len(bis_raw)
    rev_elems = []
    for k in range(rev_start_bi + 1, nb, 2):
        # 校验此前的笔是否已突破原线段极值（若突破则原线段延续，非破坏）
        prev_b = bis_raw[k - 1]
        cur_b = bis_raw[k]
        if rev_dir < 0 and (prev_b["hi"] > ref_extreme_px or cur_b["hi"] > ref_extreme_px):
            break
        if rev_dir > 0 and (prev_b["lo"] < ref_extreme_px or cur_b["lo"] < ref_extreme_px):
            break
        rev_elems.append({"h": cur_b["hi"], "l": cur_b["lo"], "ext_bi": k, "bi_end": k})
    if len(rev_elems) < 3:
        return False
    merged = _chan_merge_char_seq(rev_elems, rev_dir)
    for m_i in range(1, len(merged) - 1):
        p, c, nx = merged[m_i - 1], merged[m_i], merged[m_i + 1]
        if rev_dir < 0:
            if c["l"] < p["l"] and c["l"] < nx["l"] and c["h"] < p["h"] and c["h"] < nx["h"]:
                return True
        else:
            if c["h"] > p["h"] and c["h"] > nx["h"] and c["l"] > p["l"] and c["l"] > nx["l"]:
                return True
    return False


def _chan_detect_segments(bis_raw, macd_fn):
    """标准特征序列线段划分：至少 3 笔成段、顶底严格交替、支持无缺口(情况一)与有缺口反向分型(情况二)。"""
    nb = len(bis_raw)
    if nb < 3:
        return [], []

    segs_confirmed = []
    start_bi = 0
    fallback_start = 0
    while start_bi + 2 < nb:
        seg_dir = bis_raw[start_bi]["dir"]
        start_px = bis_raw[start_bi]["start_px"]
        # 初始段起点校正：窗口首笔若只是截断残笔（次笔即破起点，或尚未成段即被反向击穿），向后顺延寻找真实段起点
        if not segs_confirmed:
            b1_end = bis_raw[start_bi + 1]["end_px"]
            if (seg_dir > 0 and b1_end < start_px) or (seg_dir < 0 and b1_end > start_px):
                start_bi += 1
                fallback_start = start_bi
                continue

        # 构造本方向线段的特征序列（方向与线段相反的所有笔：start_bi+1, +3, +5, ...）
        char_elems = [
            {"h": bis_raw[k]["hi"], "l": bis_raw[k]["lo"], "ext_bi": k, "bi_end": k}
            for k in range(start_bi + 1, nb, 2)
        ]
        if len(char_elems) < 3:
            if not segs_confirmed and start_bi + 3 < nb:
                start_bi += 1
                continue
            break
        merged = _chan_merge_char_seq(char_elems, seg_dir)
        found_end = None
        for m_i in range(1, len(merged) - 1):
            p, c, nx = merged[m_i - 1], merged[m_i], merged[m_i + 1]
            if seg_dir > 0:
                std_fx = c["h"] > p["h"] and c["h"] > nx["h"] and c["l"] > p["l"] and c["l"] > nx["l"]
                engulf_fx = (
                    c["h"] > p["h"] and c["l"] < p["l"]
                    and nx["h"] < c["h"] and (nx["l"] < c["l"] or nx["h"] < p["l"])
                )
                is_fx = std_fx or engulf_fx
                no_gap = engulf_fx or (p["h"] >= c["l"])
            else:
                std_fx = c["l"] < p["l"] and c["l"] < nx["l"] and c["h"] < p["h"] and c["h"] < nx["h"]
                engulf_fx = (
                    c["l"] < p["l"] and c["h"] > p["h"]
                    and nx["l"] > c["l"] and (nx["h"] > c["h"] or nx["l"] > p["h"])
                )
                is_fx = std_fx or engulf_fx
                no_gap = engulf_fx or (p["l"] <= c["h"])
            if not is_fx:
                continue
            end_bi = c["ext_bi"] - 1
            if end_bi < start_bi + 2:
                continue
            end_px = bis_raw[end_bi]["end_px"]
            if (seg_dir > 0 and end_px <= start_px) or (seg_dir < 0 and end_px >= start_px):
                continue
            if no_gap or _chan_has_reverse_fractal(bis_raw, c["ext_bi"], -seg_dir, end_px):
                found_end = end_bi
                break

        if found_end is None:
            # 尚未确认任何线段时，若后续笔已击穿 start_px，说明当前 start_bi 只是窗口截断余笔，顺延起点重试
            if not segs_confirmed and start_bi + 3 < nb:
                breached = any(
                    (bis_raw[q]["lo"] < start_px) if seg_dir > 0 else (bis_raw[q]["hi"] > start_px)
                    for q in range(start_bi + 1, nb)
                )
                if breached:
                    start_bi += 1
                    fallback_start = start_bi
                    continue
            break

        b_s, b_e = bis_raw[start_bi], bis_raw[found_end]
        area, peak = macd_fn(b_s["start_local"], b_e["end_local"], seg_dir)
        segs_confirmed.append({
            "start_bi": start_bi,
            "end_bi": found_end,
            "start_local": b_s["start_local"],
            "end_local": b_e["end_local"],
            "start_idx": b_s["start_idx"],
            "end_idx": b_e["end_idx"],
            "start_px": b_s["start_px"],
            "end_px": b_e["end_px"],
            "hi": max(b_s["start_px"], b_e["end_px"]),
            "lo": min(b_s["start_px"], b_e["end_px"]),
            "dir": seg_dir,
            "bi_count": found_end - start_bi + 1,
            "macd_area": area,
            "peak_dif": peak,
            "forming": False,
        })
        start_bi = found_end + 1

    # 末尾延伸中的未确认线段（虚线，至少包含 1 笔同向极值延伸）
    segs_all = list(segs_confirmed)
    tail_start = start_bi if segs_confirmed else min(fallback_start, nb - 1)
    if tail_start < nb:
        seg_dir = bis_raw[tail_start]["dir"]
        cands = [k for k in range(tail_start, nb) if bis_raw[k]["dir"] == seg_dir]
        if cands:
            ext_k = max(cands, key=lambda k: bis_raw[k]["end_px"]) if seg_dir > 0 else min(cands, key=lambda k: bis_raw[k]["end_px"])
            b_s, b_e = bis_raw[tail_start], bis_raw[ext_k]
            if (seg_dir > 0 and b_e["end_px"] > b_s["start_px"]) or (seg_dir < 0 and b_e["end_px"] < b_s["start_px"]):
                segs_all.append({
                    "start_bi": tail_start,
                    "end_bi": ext_k,
                    "start_local": b_s["start_local"],
                    "end_local": b_e["end_local"],
                    "start_idx": b_s["start_idx"],
                    "end_idx": b_e["end_idx"],
                    "start_px": b_s["start_px"],
                    "end_px": b_e["end_px"],
                    "hi": max(b_s["start_px"], b_e["end_px"]),
                    "lo": min(b_s["start_px"], b_e["end_px"]),
                    "dir": seg_dir,
                    "bi_count": ext_k - tail_start + 1,
                    "macd_area": 0.0,
                    "peak_dif": 0.0,
                    "forming": True,
                })
    return segs_confirmed, segs_all


def _chan_zhongshu_and_signals(items, level=1):
    """通用递归缠论中枢与 1/2/3 类买卖点判定器（level=1 笔中枢，level=2 线段走势中枢）。"""
    nb = len(items)
    zhongshus_raw = []
    i = 0
    while i + 2 < nb:
        b0, b1, b2 = items[i], items[i + 1], items[i + 2]
        zg = min(b0["hi"], b1["hi"], b2["hi"])
        zd = max(b0["lo"], b1["lo"], b2["lo"])
        if zg > zd:
            gg = max(b0["hi"], b1["hi"], b2["hi"])
            dd = min(b0["lo"], b1["lo"], b2["lo"])
            end_i = i + 2
            j = i + 3
            while j < nb:
                bj = items[j]
                if bj["lo"] <= zg and bj["hi"] >= zd:
                    end_i = j
                    gg = max(gg, bj["hi"])
                    dd = min(dd, bj["lo"])
                    j += 1
                else:
                    break
            cnt = end_i - i + 1
            zhongshus_raw.append({
                "start_pos": i,
                "end_pos": end_i,
                "start_idx": items[i]["start_idx"],
                "end_idx": items[end_i]["end_idx"],
                "zg": round(zg, 2),
                "zd": round(zd, 2),
                "gg": round(gg, 2),
                "dd": round(dd, 2),
                "count": cnt,
                "level": level,
                "upgraded": cnt >= 9,
                "expanded": False,
            })
            i = end_i + 1
        else:
            i += 1

    lbl_pre = "" if level == 1 else "段"
    kind_pre = "" if level == 1 else "S"
    signals_by_key = {}

    def _add_sig(pos, code, zh_lbl, is_buy):
        b = items[pos]
        side = "buy" if is_buy else "sell"
        kind = f"{kind_pre}{code}"
        label = f"{lbl_pre}{zh_lbl}"
        key = (b["end_idx"], side, level)
        if key not in signals_by_key:
            signals_by_key[key] = {
                "idx": b["end_idx"],
                "px": b["end_px"],
                "kind": kind,
                "label": label,
                "side": side,
                "level": level,
                "_labels": [label],
            }
        elif label not in signals_by_key[key]["_labels"]:
            signals_by_key[key]["_labels"].append(label)
            signals_by_key[key]["_labels"].sort()
            signals_by_key[key]["label"] = "/".join(signals_by_key[key]["_labels"])

    for zs in zhongshus_raw:
        s_pos = zs["start_pos"]
        e_pos = zs["end_pos"]
        zg, zd = zs["zg"], zs["zd"]

        cand_exit = []
        if e_pos + 1 < nb:
            cand_exit.append(e_pos + 1)
        cand_exit.append(e_pos)

        # 三买 / 三卖
        for ex_i in cand_exit:
            ex = items[ex_i]
            if ex["dir"] == 1 and ex["end_px"] > zg and ex_i + 1 < nb:
                pb = items[ex_i + 1]
                if pb["dir"] == -1 and pb["end_px"] > zg:
                    _add_sig(ex_i + 1, "3B", "3买", True)
                    break
            if ex["dir"] == -1 and ex["end_px"] < zd and ex_i + 1 < nb:
                pb = items[ex_i + 1]
                if pb["dir"] == 1 and pb["end_px"] < zd:
                    _add_sig(ex_i + 1, "3S", "3卖", False)
                    break

        # 一买 / 二买（底背驰）
        dn_exits = [k for k in range(s_pos + 2, min(nb, e_pos + 2)) if items[k]["dir"] == -1 and items[k]["end_px"] < zd]
        if dn_exits:
            ex_i = min(dn_exits, key=lambda k: items[k]["end_px"])
            ex = items[ex_i]
            enter_cands = [items[k] for k in range(max(0, s_pos - 1), ex_i) if items[k]["dir"] == -1]
            ref = enter_cands[0] if enter_cands else None
            if ref is not None and ex["end_px"] < ref["end_px"]:
                area_div = ref["macd_area"] > 0 and ex["macd_area"] < ref["macd_area"] * 0.88
                dif_div = ex["peak_dif"] > ref["peak_dif"] and (
                    ref["macd_area"] <= 0 or ex["macd_area"] <= ref["macd_area"] * 1.05
                )
                if area_div or dif_div:
                    _add_sig(ex_i, "1B", "1买", True)
                    if ex_i + 2 < nb:
                        b2 = items[ex_i + 2]
                        if b2["dir"] == -1 and b2["end_px"] > ex["end_px"]:
                            _add_sig(ex_i + 2, "2B", "2买", True)

        # 一卖 / 二卖（顶背驰）
        up_exits = [k for k in range(s_pos + 2, min(nb, e_pos + 2)) if items[k]["dir"] == 1 and items[k]["end_px"] > zg]
        if up_exits:
            ex_i = max(up_exits, key=lambda k: items[k]["end_px"])
            ex = items[ex_i]
            enter_cands = [items[k] for k in range(max(0, s_pos - 1), ex_i) if items[k]["dir"] == 1]
            ref = enter_cands[0] if enter_cands else None
            if ref is not None and ex["end_px"] > ref["end_px"]:
                area_div = ref["macd_area"] > 0 and ex["macd_area"] < ref["macd_area"] * 0.88
                dif_div = ex["peak_dif"] < ref["peak_dif"] and (
                    ref["macd_area"] <= 0 or ex["macd_area"] <= ref["macd_area"] * 1.05
                )
                if area_div or dif_div:
                    _add_sig(ex_i, "1S", "1卖", False)
                    if ex_i + 2 < nb:
                        s2 = items[ex_i + 2]
                        if s2["dir"] == 1 and s2["end_px"] < ex["end_px"]:
                            _add_sig(ex_i + 2, "2S", "2卖", False)

    return zhongshus_raw, [
        {k: v for k, v in s.items() if not k.startswith("_")}
        for s in sorted(signals_by_key.values(), key=lambda x: x["idx"])
    ]


def _detect_chanlun(high, low, macd_hist, dif, offset):
    """完整递归缠论引擎：包含处理 -> 分型 -> 严格笔 -> 笔中枢 -> 特征序列线段 -> 走势中枢(高阶) -> 双级别1/2/3买卖点。"""
    empty_chan = {
        "bis": [],
        "segments": [],
        "zhongshus": [],
        "trend_zhongshus": [],
        "signals": [],
        "merged_count": len(high),
    }
    n = len(high)
    if n < 12:
        return empty_chan

    merged = _chan_merge_bars(high, low)
    m = len(merged)
    if m < 7:
        empty_chan["merged_count"] = m
        return empty_chan

    # 1. 识别顶分型 / 底分型
    fractals = []
    for k in range(1, m - 1):
        p, c, nx = merged[k - 1], merged[k], merged[k + 1]
        if c["h"] > p["h"] and c["h"] > nx["h"] and c["l"] > p["l"] and c["l"] > nx["l"]:
            fractals.append({"k": k, "type": "top", "h": c["h"], "l": c["l"], "px": c["h"], "orig": c["hi_idx"]})
        elif c["l"] < p["l"] and c["l"] < nx["l"] and c["h"] < p["h"] and c["h"] < nx["h"]:
            fractals.append({"k": k, "type": "bot", "h": c["h"], "l": c["l"], "px": c["l"], "orig": c["lo_idx"]})

    # 2. 严格笔：顶底交替、合并索引距 >= 4（含两端至少 5 根非包含 K 线）且高低不互相包含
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
        if fx["k"] - last["k"] < 4:
            continue
        if fx["type"] == "top":
            if fx["h"] <= last["h"] or fx["l"] <= last["l"]:
                continue
        else:
            if fx["l"] >= last["l"] or fx["h"] >= last["h"]:
                continue
        confirmed.append(fx)

    if len(confirmed) < 2:
        empty_chan["merged_count"] = m
        return empty_chan

    def _span_macd(s_i, e_i, direction):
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
        area, peak = _span_macd(a["orig"], b["orig"], direction)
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

    # 3. 笔中枢（level=1）与笔级 1/2/3 买卖点
    zs_bi_raw, sigs_bi = _chan_zhongshu_and_signals(bis_raw, level=1)

    # 4. 特征序列线段递归（segments）与更高阶走势中枢（level=2）及线段级 1/2/3 买卖点
    segs_confirmed, segs_all = _chan_detect_segments(bis_raw, _span_macd)
    zs_trend_raw, sigs_seg = _chan_zhongshu_and_signals(segs_confirmed, level=2)

    # 缠论中枢扩展/九笔升级：若暂未走出 3 段递归中枢，但存在相邻笔中枢 [DD, GG] 重叠或单中枢 >=9 笔，自动升级为高阶扩展中枢
    if not zs_trend_raw and zs_bi_raw:
        k_z = 0
        while k_z < len(zs_bi_raw):
            z1 = zs_bi_raw[k_z]
            if z1["upgraded"]:
                zs_trend_raw.append({
                    "start_idx": z1["start_idx"],
                    "end_idx": z1["end_idx"],
                    "zg": z1["zg"],
                    "zd": z1["zd"],
                    "gg": z1["gg"],
                    "dd": z1["dd"],
                    "count": z1["count"],
                    "level": 2,
                    "upgraded": True,
                    "expanded": False,
                })
                k_z += 1
            elif k_z + 1 < len(zs_bi_raw):
                z2 = zs_bi_raw[k_z + 1]
                ov_hi = min(z1["gg"], z2["gg"])
                ov_lo = max(z1["dd"], z2["dd"])
                if ov_hi > ov_lo:
                    zs_trend_raw.append({
                        "start_idx": z1["start_idx"],
                        "end_idx": z2["end_idx"],
                        "zg": round(max(z1["zg"], z2["zg"]), 2),
                        "zd": round(min(z1["zd"], z2["zd"]), 2),
                        "gg": round(max(z1["gg"], z2["gg"]), 2),
                        "dd": round(min(z1["dd"], z2["dd"]), 2),
                        "count": z1["count"] + z2["count"],
                        "level": 2,
                        "upgraded": False,
                        "expanded": True,
                    })
                    k_z += 2
                else:
                    k_z += 1
            else:
                k_z += 1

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

    segs_out = [
        {
            "start_idx": s["start_idx"],
            "end_idx": s["end_idx"],
            "start_px": s["start_px"],
            "end_px": s["end_px"],
            "dir": s["dir"],
            "bi_count": s["bi_count"],
            "forming": s["forming"],
        }
        for s in segs_all
    ]
    zs_out = [
        {
            "start_idx": z["start_idx"],
            "end_idx": z["end_idx"],
            "zg": z["zg"],
            "zd": z["zd"],
            "gg": z["gg"],
            "dd": z["dd"],
            "level": 1,
        }
        for z in zs_bi_raw
    ]
    tzs_out = [
        {
            "start_idx": z["start_idx"],
            "end_idx": z["end_idx"],
            "zg": z["zg"],
            "zd": z["zd"],
            "gg": z["gg"],
            "dd": z["dd"],
            "level": 2,
            "expanded": bool(z.get("expanded")),
            "upgraded": bool(z.get("upgraded")),
        }
        for z in zs_trend_raw
    ]
    sigs_all = sorted(sigs_bi + sigs_seg, key=lambda x: (x["idx"], x["level"]))
    return {
        "bis": bis_out,
        "segments": segs_out,
        "zhongshus": zs_out,
        "trend_zhongshus": tzs_out,
        "signals": sigs_all,
        "merged_count": m,
    }


def _analyze_volume(close, high, low, vol, vol_ma5, vol_ma10, obv, obv_ma30):
    """基于量比、涨跌量比、OBV 趋势与量价背离，输出当前周期的客观量能体检。"""
    n = len(close)
    empty = {
        "vol_ratio_5": None,
        "vol_ratio_20": None,
        "up_down_vol_ratio": None,
        "obv_trend": "flat",
        "divergence": None,
        "state_label": "量能数据不足",
    }
    if (n < 10 or vol is None or len(vol) != n
            or not np.isfinite(vol[-35:]).all() or (vol[-35:] < 0).any()):
        return empty
    v = vol
    if float(np.max(v[-10:])) <= 0:
        return empty

    # 1. 最新一根相对近 5 根（不含当日更客观，若不足则含当日）量比
    base5 = float(np.mean(v[max(0, n - 6) : n - 1])) if n >= 6 else float(np.mean(v[-5:]))
    if base5 <= 0 and vol_ma5 is not None and np.isfinite(vol_ma5[-1]) and vol_ma5[-1] > 0:
        base5 = float(vol_ma5[-1])
    vr5 = round(float(v[-1]) / base5, 2) if base5 > 0 else None

    w20 = min(n, 20)
    base20 = float(np.mean(v[n - w20 :]))
    recent3 = float(np.mean(v[max(0, n - 3) :]))
    vr20 = round(recent3 / base20, 2) if base20 > 0 else None

    # 2. 近 20 根涨日均量 / 跌日均量（衡量上涨放量、下跌缩量的筹码健康度）
    dc = np.diff(close[n - w20 :])
    dv = v[n - w20 + 1 :]
    up_v = dv[dc > 0]
    dn_v = dv[dc < 0]
    ud_ratio = None
    if up_v.size >= 2 and dn_v.size >= 2 and float(np.mean(dn_v)) > 0:
        ud_ratio = round(float(np.mean(up_v) / np.mean(dn_v)), 2)

    # 3. OBV 能量潮趋势
    obv_trend = "flat"
    if obv is not None and obv_ma30 is not None and len(obv) == n and len(obv_ma30) == n:
        o_now, om_now = float(obv[-1]), float(obv_ma30[-1])
        o_prev = float(obv[max(0, n - 6)])
        if np.isfinite(o_now) and np.isfinite(om_now):
            if o_now > om_now and o_now > o_prev:
                obv_trend = "up"
            elif o_now < om_now and o_now < o_prev:
                obv_trend = "down"

    # 4. 量价背离检测（近 20~35 根新高/新低与量能/OBV 对比）
    divergence = None
    w_div = min(n, 35)
    if w_div >= 18:
        c_win = close[n - w_div :]
        h_win = high[n - w_div :]
        l_win = low[n - w_div :]
        v_win = v[n - w_div :]
        mid = w_div // 2
        # 顶背离：后半段创更高价，但后半段均量明显低于前半段峰值均量(<0.78) 且 OBV 未同步创新高
        if float(np.max(h_win[mid:])) > float(np.max(h_win[:mid])) * 1.015 and float(c_win[-1]) >= float(np.percentile(c_win, 75)):
            v_early = float(np.mean(v_win[:mid]))
            v_late = float(np.mean(v_win[mid:]))
            obv_weak = True
            if obv is not None and len(obv) == n:
                ob_w = obv[n - w_div :]
                if np.isfinite(ob_w).all():
                    ob_early = float(np.max(ob_w[:mid]))
                    obv_weak = float(np.max(ob_w[mid:])) <= ob_early + 0.01 * abs(ob_early)
            if v_early > 0 and v_late < v_early * 0.78 and obv_weak:
                divergence = "bearish"
        # 底背离/地量企稳：后半段创更低价后收稳，且 OBV 抬高或量能显著萎缩至地量(<0.65)
        elif float(np.min(l_win[mid:])) < float(np.min(l_win[:mid])) * 0.985 and float(c_win[-1]) <= float(np.percentile(c_win, 35)):
            v_early = float(np.mean(v_win[:mid]))
            v_late = float(np.mean(v_win[mid:]))
            obv_up = False
            if obv is not None and len(obv) == n:
                ob_w = obv[n - w_div :]
                if np.isfinite(ob_w).all():
                    obv_up = float(ob_w[-1]) > float(np.min(ob_w[:mid]))
            if (v_early > 0 and v_late < v_early * 0.65) or obv_up:
                divergence = "bullish"

    # 5. 量能综合状态标签
    last_up = close[-1] >= close[-2] if n >= 2 else True
    if divergence == "bearish":
        state_label = "量价顶背离"
    elif vr5 is not None and vr5 >= 1.5 and last_up:
        state_label = "放量上攻"
    elif vr5 is not None and vr5 >= 1.5 and not last_up:
        state_label = "放量派发"
    elif ud_ratio is not None and ud_ratio >= 1.25:
        state_label = "涨放跌缩"
    elif vr20 is not None and vr20 <= 0.75 and (divergence == "bullish" or obv_trend != "down"):
        state_label = "缩量蓄势"
    elif ud_ratio is not None and ud_ratio <= 0.78:
        state_label = "跌放涨缩"
    elif vr20 is not None and vr20 <= 0.75:
        state_label = "缩量偏弱"
    else:
        state_label = "量能平稳"

    return {
        "vol_ratio_5": vr5,
        "vol_ratio_20": vr20,
        "up_down_vol_ratio": ud_ratio,
        "obv_trend": obv_trend,
        "divergence": divergence,
        "state_label": state_label,
    }


def _neckline_break(item, close, offset):
    """形态右侧端点之后，收盘首次越过颈线的位置；找不到时退回最近三根。"""
    n, neck = len(close), item.get("neckline") or {}
    fallback = max(0, n - 3)
    try:
        i1, p1, i2, p2 = neck["i1"] - offset, neck["p1"], neck["i2"] - offset, neck["p2"]
        start = max(p["idx"] for p in item["points"]) - offset + 1
    except (KeyError, TypeError, ValueError):
        return fallback
    slope = (p2 - p1) / (i2 - i1) if i2 != i1 else 0.0
    for i in range(max(0, start), n):
        level = p1 + slope * (i - i1)
        if close[i] > level if item.get("direction") == "up" else close[i] < level:
            return i
    return fallback


def _attach_breakout_volume(item, vol, vol_ma5, vol_ma10, offset, break_local_idx=None):
    """为已突破/破位的箱体、三角、旗形与经典形态附加「放量/平量/缩量」量能确认标签。"""
    if not item or vol is None or len(vol) < 8:
        return
    status = str(item.get("status") or "")
    if not any(k in status for k in ("突破", "破位", "达标")):
        return
    n = len(vol)
    if break_local_idx is None:
        end_i = item.get("end_idx")
        if end_i is not None:
            loc = max(0, min(n - 1, int(end_i) - offset))
            s_i = min(n - 1, loc)
            e_i = min(n, max(s_i + 1, min(n, loc + 4)))
        else:
            s_i, e_i = max(0, n - 4), n
    else:
        s_i = max(0, min(n - 1, int(break_local_idx)))
        e_i = min(n, s_i + 3)

    seg = vol[s_i:e_i]
    seg = seg[np.isfinite(seg) & (seg > 0)]
    if not seg.size:
        return
    brk_v = float(np.max(seg))
    # 基准均量取突破前 10 根均量，避免突破日天量拉高自身分母
    pre_s = max(0, s_i - 10)
    pre_e = max(pre_s + 1, s_i)
    pre_seg = vol[pre_s:pre_e]
    pre_seg = pre_seg[np.isfinite(pre_seg) & (pre_seg > 0)]
    base = float(np.mean(pre_seg)) if pre_seg.size >= 3 else 0.0
    if base <= 0:
        m5 = float(vol_ma5[s_i]) if vol_ma5 is not None and np.isfinite(vol_ma5[s_i]) else 0.0
        m10 = float(vol_ma10[s_i]) if vol_ma10 is not None and np.isfinite(vol_ma10[s_i]) else 0.0
        base = max(m5, m10)
    if base <= 0:
        return
    ratio = round(brk_v / base, 2)
    item["vol_ratio"] = ratio
    item["_vol_last"] = e_i - 1
    item["vol_confirm"] = "放量" if ratio >= 1.35 else ("缩量" if ratio <= 0.85 else "平量")


def diagnose_stock(analysis, fundamentals=None, profile=None, ticker=None, name="", interval="日线"):
    """技术结构 + 量能配合 + 基本面体检 三维度客观量化综合诊断（每条结论均附真实数字依据）。"""
    ana = analysis or {}
    tkr = ticker or {}
    close_px = tkr.get("close")

    tech_score = 50.0
    vol_score = 50.0
    tech_pts = []
    vol_pts = []
    fund_pts = []
    risks = []

    # ---------- 1. 技术结构维度 ----------
    ch = ana.get("channel")
    tr_lines = ana.get("trendlines") or []
    if ch:
        if ch["kind"] == "up":
            tech_score += 12
            tech_pts.append(f"运行于上升通道（下轨延伸 {ch['low_proj']:.2f} / 上轨 {ch['high_proj']:.2f}）")
        else:
            tech_score -= 12
            tech_pts.append(f"受压于下降通道（上轨压制 {ch['high_proj']:.2f}）")
    elif tr_lines:
        ln0 = tr_lines[0]
        if ln0["kind"] == "up":
            tech_score += 8 if not ln0.get("broken") else -4
            tech_pts.append(f"{'有效' if not ln0.get('broken') else '已破位'}上升趋势线（延伸位 {ln0['proj_px']:.2f}）")
        else:
            tech_score -= 8 if not ln0.get("broken") else -2
            tech_pts.append(f"{'压制中' if not ln0.get('broken') else '已突破'}下降趋势线（延伸位 {ln0['proj_px']:.2f}）")

    active_targets = []

    def _eval_struct(item, label_name):
        nonlocal tech_score, vol_score
        if not item:
            return
        st = str(item.get("status") or "")
        vc = item.get("vol_confirm")
        vr = item.get("vol_ratio")
        v_txt = f"（{vc}{vr:.2f}×）" if vc and vr is not None else ""
        if "向上突破" in st or "突破杯口" in st or "已突破颈线" in st:
            tech_score += 12 if not item.get("reached") else 6
            tgt_txt = f"，目标 {item['target']:.2f}" if item.get("target") and not item.get("reached") else ""
            tech_pts.append(f"{label_name}·{st}{v_txt}{tgt_txt}")
            if item.get("target") and not item.get("reached"):
                active_targets.append((float(item["target"]), f"{label_name}目标"))
            if vc == "放量":
                vol_score += 14
                vol_pts.append(f"{label_name}放量突破确认（突破量比 {vr:.2f}×）")
            elif vc == "缩量":
                vol_score -= 10
                vol_pts.append(f"{label_name}缩量突破（量比仅 {vr:.2f}×），需防假突破回踩")
                risks.append({"level": "warn", "text": f"{label_name}缩量突破（{vr:.2f}×），缺量能配合防回落"})
        elif "突破达标" in st or ("已达目标" in st and item.get("direction") == "up"):
            tech_score += 5
            tech_pts.append(f"{label_name}已完成量度目标（{item.get('target')}），短线注意获利回吐")
        elif "向下破位" in st or "已跌破颈线" in st:
            tech_score -= 12
            tgt_txt = f"，量度下看 {item['target']:.2f}" if item.get("target") and not item.get("reached") else ""
            tech_pts.append(f"{label_name}·{st}{v_txt}{tgt_txt}")
            if vc == "放量":
                vol_score -= 14
                vol_pts.append(f"{label_name}放量破位（量比 {vr:.2f}×），抛压较重")
                risks.append({"level": "high", "text": f"{label_name}放量破位（{vr:.2f}×），短线注意防守"})
        elif "破位达标" in st or ("已达目标" in st and item.get("direction") == "down"):
            tech_score -= 8
            tech_pts.append(f"{label_name}已跌破并达成量度跌幅目标（{item.get('target')}），注意下跌惯性与弱反压制")
            risks.append({"level": "warn", "text": f"{label_name}已破位达标（{item.get('target')}），趋势仍偏弱"})
        elif "整理" in st or "蓄势" in st or "震荡" in st:
            tech_pts.append(f"{label_name}·{st}，关注方向选择")

    bx = ana.get("box")
    if bx:
        _eval_struct(bx, f"箱体[{bx['bot']:.2f}-{bx['top']:.2f}]")
    fl = ana.get("flag")
    tr_pat = ana.get("triangle")
    if fl:
        _eval_struct(fl, fl["name"])
    elif tr_pat:
        _eval_struct(tr_pat, tr_pat["name"])
    fms = ana.get("formations") or []
    if fms:
        _eval_struct(fms[0], fms[0]["name"])
    elif ana.get("abc"):
        abc = ana["abc"]
        d_txt = "看涨" if abc["direction"] == "up" else "看跌"
        tech_score += 5 if abc["direction"] == "up" else -5
        tech_pts.append(f"{d_txt} ABC 波段（1:1 推演 {abc['target_100']:.2f}）")
        if abc["direction"] == "up" and not abc.get("reached"):
            active_targets.append((float(abc["target_100"]), "ABC 1:1目标"))

    # 缠论信号
    chan = ana.get("chan") or {}
    sigs = chan.get("signals") or []
    if sigs:
        ls = sigs[-1]
        is_l2 = ls.get("level") == 2
        delta = 13 if is_l2 else 9
        if ls["side"] == "buy":
            tech_score += delta
            tech_pts.append(f"缠论最近出现「{ls['label']}」@{ls['px']:.2f}" + ("（线段高阶）" if is_l2 else ""))
        else:
            tech_score -= delta
            tech_pts.append(f"缠论最近出现「{ls['label']}」@{ls['px']:.2f}" + ("（线段高阶）" if is_l2 else ""))
            risks.append({"level": "warn", "text": f"缠论最近触发「{ls['label']}」@{ls['px']:.2f}，留意节奏"})
    elif chan.get("trend_zhongshus"):
        tz = chan["trend_zhongshus"][-1]
        tech_pts.append(f"缠论高阶中枢区间 [{tz['zd']:.2f}-{tz['zg']:.2f}]")

    # 缺口与短线超买超卖
    gaps = ana.get("gaps") or []
    up_g = [g for g in gaps if g["kind"] == "up"]
    dn_g = [g for g in gaps if g["kind"] == "down"]
    if up_g:
        tech_score += 3
        tech_pts.append(f"下方存在 {len(up_g)} 处未补向上缺口（最近 {up_g[0]['bot']:.2f}-{up_g[0]['top']:.2f} 支撑）")
    if dn_g:
        tech_score -= 3
        tech_pts.append(f"上方存在 {len(dn_g)} 处未补向下缺口（最近 {dn_g[0]['bot']:.2f}-{dn_g[0]['top']:.2f} 压制）")

    rsi6 = tkr.get("rsi6")
    if rsi6 is not None and rsi6 >= 82:
        tech_score -= 4
        risks.append({"level": "warn", "text": f"短线 RSI(6)={rsi6:.1f} 处于超买区，谨防追高震荡"})
    elif rsi6 is not None and rsi6 <= 20:
        tech_score += 3
        tech_pts.append(f"短线 RSI(6)={rsi6:.1f} 进入超卖区间，存在反弹修复动能")

    # ---------- 2. 量能配合维度 ----------
    vinfo = ana.get("volume") or {}
    vr5 = vinfo.get("vol_ratio_5")
    vr20 = vinfo.get("vol_ratio_20")
    ud = vinfo.get("up_down_vol_ratio")
    obv_t = vinfo.get("obv_trend")
    div = vinfo.get("divergence")

    if ud is not None:
        if ud >= 1.25:
            vol_score += 12
            vol_pts.append(f"近 20 期涨日均量 / 跌日均量 = {ud:.2f}×，呈现「涨放跌缩」健康筹码结构")
        elif ud <= 0.78:
            vol_score -= 12
            vol_pts.append(f"近 20 期涨日均量 / 跌日均量 = {ud:.2f}×，呈现「跌放涨缩」偏弱量价")
        else:
            vol_pts.append(f"近 20 期涨跌量比 {ud:.2f}×，多空量能相对均衡")
    if vr5 is not None:
        if vr5 >= 1.5 and (tkr.get("pctChg") or 0) >= 0:
            vol_score += 8
            vol_pts.append(f"最新成交量较 5 日均量放大 {vr5:.2f}×，交投活跃")
        elif vr5 >= 1.8 and (tkr.get("pctChg") or 0) < -2.0:
            vol_score -= 12
            vol_pts.append(f"放量下跌（量比 {vr5:.2f}×），短线资金流出明显")
            risks.append({"level": "warn", "text": f"最新放量收跌（量比 {vr5:.2f}×），注意承接力度"})
        elif vr5 <= 0.65:
            vol_pts.append(f"最新成交量缩至 5 日均量 {vr5:.2f}×，惜售或观望情绪浓")
    if obv_t == "up":
        vol_score += 8
        vol_pts.append("OBV 能量潮位于 30 日均线上方且上行，资金净流入延续")
    elif obv_t == "down":
        vol_score -= 8
        vol_pts.append("OBV 能量潮弱于 30 日均线且下行，资金承接偏弱")
    if div == "bearish":
        vol_score -= 16
        vol_pts.append("检测到量价顶背离（股价走高但均量/OBV 未同步放大）")
        risks.append({"level": "high", "text": "量价顶背离信号：价格走高但量能衰减，防冲高回落"})
    elif div == "bullish":
        vol_score += 10
        vol_pts.append("检测到地量企稳 / OBV 底背离迹象，抛压逐步枯竭")

    turn_now = tkr.get("turn")
    if turn_now is None and fundamentals and fundamentals.get("valuation"):
        turn_now = fundamentals["valuation"].get("turn")
    if turn_now is not None and turn_now >= 22.0:
        vol_score -= 6
        risks.append({"level": "warn", "text": f"当日换手率高达 {turn_now:.1f}%，高位博弈剧烈注意分歧"})

    # ---------- 3. 基本面体检维度 ----------
    fund_score = None
    has_fund = bool(fundamentals and fundamentals.get("available"))
    val = (fundamentals or {}).get("valuation") or {}
    fin = (fundamentals or {}).get("financial") or {}
    inds = (profile or {}).get("industries") or []
    is_fin_sector = bool(
        fin.get("is_financial")
        or any(w in "".join(inds) for w in ("银行", "保险", "证券", "多元金融", "信托"))
    )

    if has_fund and (fin or val):
        f_sc = 55.0
        if name and "ST" in str(name).upper():
            f_sc -= 20
            risks.append({"level": "high", "text": "ST 风险警示标的，存在退市或合规风险"})

        if fin:
            rname = fin.get("report_name") or "最新财报"
            rev_yoy = fin.get("rev_yoy")
            prof_yi = fin.get("profit_yi")
            prof_yoy = fin.get("profit_yoy")
            ded_yoy = fin.get("deduct_yoy")
            roe = fin.get("roe")
            gm = fin.get("gross_margin")
            debt = fin.get("debt_ratio")
            ocf_ps = fin.get("ocf_per_share")
            ocf_ratio = fin.get("ocf_to_eps")
            loss_streak = int(fin.get("loss_streak") or 0)

            if prof_yi is not None and prof_yi < 0:
                f_sc -= 18
                fund_pts.append(f"{rname}归母净利润亏损 {prof_yi:.2f} 亿" + (f"（已连续 {loss_streak} 期亏损）" if loss_streak >= 2 else ""))
                risks.append({"level": "high", "text": f"{rname}归母净利润为负（{prof_yi:.2f}亿），基本面承压"})
                if loss_streak >= 2:
                    f_sc -= 8
            elif prof_yi is not None:
                p_yoy_txt = f"（同比 {prof_yoy:+.1f}%）" if prof_yoy is not None else ""
                r_yoy_txt = f"，营收同比 {rev_yoy:+.1f}%" if rev_yoy is not None else ""
                fund_pts.append(f"{rname}归母净利 {prof_yi:.2f} 亿{p_yoy_txt}{r_yoy_txt}")
                if prof_yoy is not None:
                    if prof_yoy >= 25:
                        f_sc += 14
                    elif prof_yoy >= 8:
                        f_sc += 8
                    elif prof_yoy <= -25:
                        f_sc -= 12
                        risks.append({"level": "warn", "text": f"{rname}净利润同比大幅下滑 {prof_yoy:.1f}%"})
                    elif prof_yoy < 0:
                        f_sc -= 4
                if rev_yoy is not None and rev_yoy >= 15 and (prof_yoy or 0) >= 15:
                    f_sc += 6
                if ded_yoy is not None and ded_yoy < -30 and (prof_yoy or 0) > 0:
                    risks.append({"level": "warn", "text": f"扣非净利同比 {ded_yoy:.1f}% 弱于表观净利，留意非经常损益"})

            if roe is not None:
                if roe >= 15:
                    f_sc += 12
                    fund_pts.append(f"加权 ROE {roe:.2f}%，资本回报率优秀")
                elif roe >= 8:
                    f_sc += 6
                    fund_pts.append(f"加权 ROE {roe:.2f}%，盈利能力稳健")
                elif roe < 0:
                    f_sc -= 8
                    fund_pts.append(f"加权 ROE {roe:.2f}%（负回报）")
                else:
                    fund_pts.append(f"加权 ROE {roe:.2f}%，盈利弹性一般")

            if gm is not None and not is_fin_sector:
                if gm >= 40:
                    f_sc += 6
                    fund_pts.append(f"销售毛利率 {gm:.1f}%，具备较强护城河/议价权")
                elif gm < 12:
                    f_sc -= 5
                    fund_pts.append(f"销售毛利率仅 {gm:.1f}%，行业竞争偏激烈")

            if ocf_ps is not None and not is_fin_sector:
                if ocf_ps < 0:
                    f_sc -= 10
                    fund_pts.append(f"每股经营现金流 {ocf_ps:.2f} 元（现金流为负）")
                    risks.append({"level": "warn", "text": f"经营现金流为负（{ocf_ps:.2f}元/股），关注回款质量"})
                elif ocf_ratio is not None and ocf_ratio >= 0.85:
                    f_sc += 7
                    fund_pts.append(f"经营现金流 / 净利比 {ocf_ratio:.2f}×，利润现金含金量高")

            if debt is not None and not is_fin_sector:
                if debt >= 75:
                    f_sc -= 12
                    fund_pts.append(f"资产负债率 {debt:.1f}%（偏高）")
                    risks.append({"level": "high", "text": f"资产负债率高达 {debt:.1f}%，财务杠杆风险偏高"})
                elif debt <= 45:
                    f_sc += 5
                    fund_pts.append(f"资产负债率 {debt:.1f}%，财务结构稳健")

        pe = val.get("pe_ttm") if val.get("pe_ttm") is not None else val.get("pe_dyn")
        pb = val.get("pb")
        tmv = val.get("total_mv")
        if pe is not None:
            if 0 < pe <= 25:
                f_sc += 8
                fund_pts.append(f"PE(TTM) {pe:.1f}×，估值处于相对合理偏低区间")
            elif 25 < pe <= 50:
                f_sc += 2
                fund_pts.append(f"PE(TTM) {pe:.1f}×，估值中性" + (f"（总市值 {tmv:.0f} 亿）" if tmv else ""))
            elif pe > 85:
                f_sc -= 10
                fund_pts.append(f"PE(TTM) {pe:.1f}×，估值偏高，依赖高成长兑现")
                risks.append({"level": "warn", "text": f"当前市盈率 {pe:.1f}× 偏高，对业绩波动较敏感"})
            elif pe < 0:
                f_sc -= 8
                fund_pts.append(f"PE(TTM) 为负（{pe:.1f}×，近四季整体亏损）")
        if pb is not None and pb < 1.0 and (fin.get("roe") or 0) > 4:
            f_sc += 4

        fund_score = int(round(max(5, min(98, f_sc))))

    tech_i = int(round(max(5, min(98, tech_score))))
    vol_i = int(round(max(5, min(98, vol_score))))
    if fund_score is not None:
        overall = int(round(tech_i * 0.40 + vol_i * 0.30 + fund_score * 0.30))
    else:
        overall = int(round(tech_i * 0.57 + vol_i * 0.43))

    # ---------- 4. 总评标签与关键参考价位 ----------
    if overall >= 72 and tech_i >= 62 and vol_i >= 58 and (fund_score is None or fund_score >= 60):
        verdict = {"label": "三维度共振偏多", "tone": "bull", "summary": "技术结构、量能配合与基本面整体形成正向共振，可重点跟踪顺势节奏。"}
    elif tech_i >= 62 and vol_i >= 58 and fund_score is not None and fund_score < 48:
        verdict = {"label": "技术强势·基本面偏弱", "tone": "warn", "summary": "短期量价与形态偏强，但财务基本面或估值存在明显短板，偏交易博弈需严格止损。"}
    elif tech_i >= 60 and vol_i < 48:
        verdict = {"label": "形态偏多·缺量确认", "tone": "warn", "summary": "技术面出现突破或企稳结构，但量能偏弱或背离，宜等放量确认或回踩观察。"}
    elif fund_score is not None and fund_score >= 68 and tech_i < 55:
        verdict = {"label": "质地稳健·等待技术拐点", "tone": "neutral", "summary": "基本面质地较好，但当前走势尚未形成明确多头突破，宜耐心等待放量企稳。"}
    elif overall <= 38 or (tech_i <= 40 and vol_i <= 42):
        verdict = {"label": "量价偏弱·防守为主", "tone": "bear", "summary": "技术结构与量能同步走弱，优先控制风险、关注下方关键支撑能否企稳。"}
    elif any(r["level"] == "high" for r in risks) and overall < 60:
        verdict = {"label": "存显性风险·谨慎观察", "tone": "warn", "summary": "检测到高危量价背离、破位或财务预警信号，建议先核查下方风险点再做决策。"}
    else:
        verdict = {"label": "中性震荡·观察方向", "tone": "neutral", "summary": "多空信号交织或处于区间整理期，建议紧盯上下沿关键价位的放量选择。"}

    # 关键支撑/阻力/目标位提取
    sr_list = ana.get("sr") or []
    sups = [x for x in sr_list if x["kind"] == "support"]
    ress = [x for x in sr_list if x["kind"] == "resistance"]
    ref_close = float(close_px) if close_px else None

    def _lv(px, src):
        if px is None or px <= 0:
            return None
        pct = round((px / ref_close - 1.0) * 100.0, 2) if (ref_close and ref_close > 0) else None
        return {"price": round(float(px), 2), "pct": pct, "source": src}

    key_sup = _lv(sups[0]["price"], "最近水平支撑") if sups else None
    if key_sup is None and bx:
        key_sup = _lv(bx["bot"], "箱体下沿")
    key_res = _lv(ress[0]["price"], "最近水平阻力") if ress else None
    key_tgt = None
    if active_targets:
        active_targets.sort(key=lambda x: x[0])
        key_tgt = _lv(active_targets[0][0], active_targets[0][1])

    # 高危预警(high)排在提示预警(warn)之前，确保最重要风险置顶
    risks.sort(key=lambda r: 0 if r.get("level") == "high" else 1)

    return {
        "interval": interval,
        "scores": {
            "overall": overall,
            "tech": tech_i,
            "volume": vol_i,
            "fundamental": fund_score,
        },
        "verdict": verdict,
        "levels": {
            "close": round(ref_close, 2) if ref_close else None,
            "support": key_sup,
            "resistance": key_res,
            "target": key_tgt,
        },
        "points": {
            "tech": tech_pts[:5] or ["当前周期走势相对平稳，暂未形成显著反转或突破结构"],
            "volume": vol_pts[:4] or ["当前成交量整体平稳，无明显异常放缩"],
            "fundamental": fund_pts[:5] if fund_score is not None else ["指数或暂未获取到财报估值数据，当前仅按技术+量能评估"],
        },
        "risks": risks[:5],
        "volume_state": vinfo.get("state_label") or "",
        "fundamentals": {
            "available": has_fund,
            "valuation": val if val else None,
            "financial": fin if fin else None,
        },
    }


def _detect_avwap(high, low, close, vol_arr, vma5_arr, offset, interval):
    """锚定成交量加权均价（Anchored VWAP）：基于前复权典型价 (H+L+C)/3 与成交量精确计算主力动态成本线。"""
    n = len(close)
    if n < 12 or vol_arr is None:
        return []
    vol = np.where(np.isfinite(vol_arr) & (vol_arr > 0), vol_arr, 0.0)
    if float(vol.sum()) <= 0:
        return []

    tp = (high + low + close) / 3.0
    last_close = float(close[-1])
    lb = min(n, 120)
    win_lo = n - lb
    max_anchor = n - 4
    if max_anchor <= win_lo:
        return []

    candidates = []
    # 1. 波段低点锚定（主力吸筹/底部持仓成本）
    low_slice = low[win_lo:]
    idx_low = win_lo + int(np.argmin(low_slice))
    if idx_low > max_anchor:
        idx_low = win_lo + int(np.argmin(low[win_lo:max_anchor + 1]))
    candidates.append(("low", "低点成本", idx_low))

    # 2. 波段高点锚定（高位套牢/筹码压制成本）
    high_slice = high[win_lo:]
    idx_high = win_lo + int(np.argmax(high_slice))
    if idx_high > max_anchor:
        idx_high = win_lo + int(np.argmax(high[win_lo:max_anchor + 1]))
    candidates.append(("high", "高点成本", idx_high))

    # 3. 近期放量起爆/大阳锚定（新进资金成本）
    brk_start = max(1, n - min(n, 60))
    pct_thr = 0.068 if interval == "日线" else 0.11
    idx_brk = None
    for i in range(max_anchor, brk_start - 1, -1):
        prev_c = float(close[i - 1])
        if prev_c <= 1e-6 or vol[i] <= 0:
            continue
        if (close[i] / prev_c - 1.0) < pct_thr:
            continue
        if vma5_arr is not None and np.isfinite(vma5_arr[i]) and vma5_arr[i] > 0 and vol[i] < 1.55 * vma5_arr[i]:
            continue
        idx_brk = i
        break
    if idx_brk is not None:
        candidates.append(("breakout", "起爆成本", idx_brk))

    chosen = []
    for kind, label, a in candidates:
        if a < 0 or a > max_anchor:
            continue
        if any(abs(a - prev_a) < 6 for _, _, prev_a in chosen):
            continue
        chosen.append((kind, label, a))

    out = []
    for kind, label, a in chosen:
        v_sl = vol[a:]
        cv = np.cumsum(v_sl)
        if float(cv[-1]) <= 0:
            continue
        ctpv = np.cumsum(tp[a:] * v_sl)
        safe_cv = np.where(cv > 0, cv, 1.0)
        vwap = np.where(cv > 0, ctpv / safe_cv, tp[a:])
        if not np.isfinite(vwap).all():
            continue
        cur_px = float(vwap[-1])
        dist = round((last_close / cur_px - 1.0) * 100.0, 2) if cur_px > 1e-6 else None
        pts = [[offset + a + k, round(float(vwap[k]), 2)] for k in range(len(vwap))]
        out.append({
            "kind": kind,
            "label": label,
            "anchor_idx": offset + a,
            "end_idx": offset + n - 1,
            "anchor_px": round(float(vwap[0]), 2),
            "current_px": round(cur_px, 2),
            "dist_pct": dist,
            "points": pts,
        })
    return out


def _detect_pillars(open_arr, high, low, close, vol_arr, vma5_arr, offset, interval, limit_pcts=None):
    """涨停柱 / 黄金柱攻防三线：精准提取实顶(收)、1/2中轴、实底(开)强弱分水岭。"""
    n = len(close)
    if n < 10 or open_arr is None or vol_arr is None:
        return []
    vol = np.where(np.isfinite(vol_arr) & (vol_arr > 0), vol_arr, 0.0)
    last_close = float(close[-1])
    start = max(1, n - 90)
    min_golden_pct = 3.0 if interval == "日线" else 5.0
    cands = []

    for i in range(n - 1, start - 1, -1):
        op = float(open_arr[i])
        cl = float(close[i])
        prev_c = float(close[i - 1])
        if not (np.isfinite(op) and op > 1e-6 and cl > op and prev_c > 1e-6):
            continue
        pct = (cl / prev_c - 1.0) * 100.0
        body_pct = (cl / op - 1.0) * 100.0
        if body_pct < 1.2:
            continue

        kind = None
        vr = float(vol[i] / vol[i - 1]) if vol[i - 1] > 0 else 0.0
        # 1. 黄金柱：倍量阳柱 + 后 3 根收盘守住实底且均价不破中轴 + 后 3 根缩量
        if (
            i <= n - 4
            and pct >= min_golden_pct
            and body_pct >= 1.8
            and vol[i] > 0
            and vr >= 1.85
            and (vma5_arr is None or not np.isfinite(vma5_arr[i]) or vma5_arr[i] <= 0 or vol[i] >= 1.35 * vma5_arr[i])
        ):
            nxt_c = close[i + 1:i + 4]
            nxt_v = vol[i + 1:i + 4]
            if (
                float(np.min(nxt_c)) >= op * 0.995
                and float(np.mean(nxt_c)) >= (op + cl) * 0.495
                and float(np.mean(nxt_v)) < vol[i] * 0.92
            ):
                kind = "golden"

        # 2. 实体涨停柱（仅日线，剔除无实体的一字板）
        if kind is None and interval == "日线" and pct >= (9.5 if limit_pcts is None else limit_pcts[i]):
            kind = "limit"

        if kind is None:
            continue

        mid = (op + cl) * 0.5
        broken = last_close < op * 0.99
        dist_pen = min(30.0, abs(mid - last_close) / max(last_close, 1e-6) * 100.0)
        score = (100.0 if not broken else 0.0) + (40.0 if kind == "golden" else 25.0) + (i / float(n)) * 22.0 - dist_pen
        cands.append((score, i, {
            "kind": kind,
            "label": "黄金柱" if kind == "golden" else "涨停柱",
            "idx": offset + i,
            "end_idx": offset + n - 1,
            "top": round(cl, 2),
            "mid": round(mid, 2),
            "bottom": round(op, 2),
            "pct": round(pct, 2),
            "vol_ratio": round(vr, 2) if vr > 0 else None,
            "broken": bool(broken),
        }))

    cands.sort(key=lambda x: x[0], reverse=True)
    picked = []
    for _, idx_i, item in cands:
        if any(abs(idx_i - p_idx) < 5 for p_idx, _ in picked):
            continue
        if any(abs(item["mid"] - p["mid"]) / max(abs(item["mid"]), 1e-6) < 0.015 for _, p in picked):
            continue
        picked.append((idx_i, item))
        if len(picked) >= 2:
            break
    picked.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in picked]


def _detect_smc(open_arr, high, low, close, atr_arr, offset):
    """SMC 聪明钱结构：因果确认 BOS/CHoCH 突破、未失效订单块(OB)与未回补失衡区(FVG)。"""
    empty_smc = {"structures": [], "order_blocks": [], "fvgs": []}
    n = len(close)
    if n < 20 or open_arr is None:
        return empty_smc

    lr = 4
    sh_pts, sl_pts = _swing_points(high, low, lr)
    sh_by_conf = {idx + lr: (idx, px) for idx, px in sh_pts if idx + lr < n}
    sl_by_conf = {idx + lr: (idx, px) for idx, px in sl_pts if idx + lr < n}

    last_sh = None
    last_sl = None
    sh_broken = False
    sl_broken = False
    trend = 0
    raw_structs = []
    raw_obs = []

    for i in range(n):
        if i in sh_by_conf:
            last_sh = sh_by_conf[i]
            sh_broken = False
        if i in sl_by_conf:
            last_sl = sl_by_conf[i]
            sl_broken = False

        if last_sh is not None and not sh_broken and close[i] > last_sh[1]:
            kind = "CHoCH" if trend == -1 else "BOS"
            sh_broken = True
            trend = 1
            raw_structs.append({
                "kind": kind,
                "dir": "bull",
                "start_idx": offset + last_sh[0],
                "end_idx": offset + i,
                "price": round(float(last_sh[1]), 2),
                "label": f"多{kind}",
                "_local_end": i,
            })
            # 找启动波段底部附近最后一根阴线作为多头需求订单块(OB)
            seg_lo = last_sh[0]
            t_idx = seg_lo + int(np.argmin(low[seg_lo:i + 1]))
            ob_k = None
            lo_search = max(0, t_idx - 3)
            hi_search = min(i - 1, t_idx + 3)
            for k in range(hi_search, lo_search - 1, -1):
                if close[k] < open_arr[k] and high[k] > low[k] and low[k] <= low[t_idx] + 1.2 * atr_arr[k]:
                    ob_k = k
                    break
            if ob_k is None and t_idx < i:
                ob_k = t_idx
            if ob_k is not None and high[ob_k] > low[ob_k]:
                raw_obs.append(("bull", ob_k, i, float(high[ob_k]), float(low[ob_k])))

        elif last_sl is not None and not sl_broken and close[i] < last_sl[1]:
            kind = "CHoCH" if trend == 1 else "BOS"
            sl_broken = True
            trend = -1
            raw_structs.append({
                "kind": kind,
                "dir": "bear",
                "start_idx": offset + last_sl[0],
                "end_idx": offset + i,
                "price": round(float(last_sl[1]), 2),
                "label": f"空{kind}",
                "_local_end": i,
            })
            # 找下跌波段顶部附近最后一根阳线作为空头供给订单块(OB)
            seg_hi = last_sl[0]
            p_idx = seg_hi + int(np.argmax(high[seg_hi:i + 1]))
            ob_k = None
            lo_search = max(0, p_idx - 3)
            hi_search = min(i - 1, p_idx + 3)
            for k in range(hi_search, lo_search - 1, -1):
                if close[k] > open_arr[k] and high[k] > low[k] and high[k] >= high[p_idx] - 1.2 * atr_arr[k]:
                    ob_k = k
                    break
            if ob_k is None and p_idx < i:
                ob_k = p_idx
            if ob_k is not None and high[ob_k] > low[ob_k]:
                raw_obs.append(("bear", ob_k, i, float(high[ob_k]), float(low[ob_k])))

    # O(N) 后缀极值，精准过滤已破位失效的 OB 与已完全回补的 FVG
    suf_min_c = np.minimum.accumulate(close[::-1])[::-1]
    suf_max_c = np.maximum.accumulate(close[::-1])[::-1]
    suf_min_l = np.minimum.accumulate(low[::-1])[::-1]
    suf_max_h = np.maximum.accumulate(high[::-1])[::-1]

    min_struct_local = max(0, n - 160)
    structures = []
    for st in raw_structs[-6:]:
        if st["_local_end"] >= min_struct_local:
            structures.append({k: v for k, v in st.items() if k != "_local_end"})
    structures = structures[-4:]

    min_ob_local = max(0, n - 180)
    bull_obs, bear_obs = [], []
    for d, k, brk_i, ob_h, ob_l in reversed(raw_obs):
        if k < min_ob_local:
            continue
        if brk_i + 1 < n:
            if d == "bull" and suf_min_c[brk_i + 1] < ob_l:
                continue
            if d == "bear" and suf_max_c[brk_i + 1] > ob_h:
                continue
        bucket = bull_obs if d == "bull" else bear_obs
        if len(bucket) >= 2:
            continue
        if any(not (ob_h < b["low"] or ob_l > b["high"]) for b in bucket):
            continue
        bucket.append({
            "dir": d,
            "idx": offset + k,
            "end_idx": offset + n - 1,
            "high": round(ob_h, 2),
            "low": round(ob_l, 2),
            "label": "需求OB" if d == "bull" else "供给OB",
        })

    # 3 根 K 线失衡缺口 (FVG) + 剩余未回补区间裁剪
    fvgs = []
    fvg_start = max(2, n - 95)
    for i in range(n - 1, fvg_start - 1, -1):
        atr_i = float(atr_arr[i])
        if low[i] > high[i - 2] and (low[i] - high[i - 2]) >= 0.25 * atr_i:
            bot = float(high[i - 2])
            top = float(low[i])
            if i + 1 < n:
                if suf_min_l[i + 1] <= bot:
                    continue
                top = min(top, float(suf_min_l[i + 1]))
            if top - bot >= 0.12 * atr_i:
                fvgs.append({
                    "dir": "bull",
                    "idx": offset + i - 1,
                    "end_idx": offset + n - 1,
                    "high": round(top, 2),
                    "low": round(bot, 2),
                })
        elif high[i] < low[i - 2] and (low[i - 2] - high[i]) >= 0.25 * atr_i:
            bot = float(high[i])
            top = float(low[i - 2])
            if i + 1 < n:
                if suf_max_h[i + 1] >= top:
                    continue
                bot = max(bot, float(suf_max_h[i + 1]))
            if top - bot >= 0.12 * atr_i:
                fvgs.append({
                    "dir": "bear",
                    "idx": offset + i - 1,
                    "end_idx": offset + n - 1,
                    "high": round(top, 2),
                    "low": round(bot, 2),
                })
        if len(fvgs) >= 3:
            break

    return {
        "structures": structures,
        "order_blocks": bull_obs + bear_obs,
        "fvgs": fvgs,
    }


def _detect_divergences(high, low, dif_arr, hist_arr, vol_arr, offset):
    """价格与 MACD (+ 量能共振) 顶/底背离拐点自动连线。"""
    n = len(high)
    if n < 30 or dif_arr is None or hist_arr is None or len(dif_arr) != n or len(hist_arr) != n:
        return []
    dif = np.asarray(dif_arr, dtype=np.float64)
    hist = np.asarray(hist_arr, dtype=np.float64)
    vol = np.where(np.isfinite(vol_arr) & (vol_arr > 0), vol_arr, 0.0) if vol_arr is not None else None

    sh, sl = _swing_points(high, low, 4)
    min_idx = max(0, n - 180)
    sh = [(i, p) for i, p in sh if i >= min_idx]
    sl = [(i, p) for i, p in sl if i >= min_idx]

    def _win_ext(arr, idx, is_max):
        slc = arr[max(0, idx - 2):min(n, idx + 3)]
        fin = slc[np.isfinite(slc)]
        if len(fin) == 0:
            return None
        return float(np.max(fin) if is_max else np.min(fin))

    def _vol_shrunk(i1, i2):
        if vol is None:
            return False
        v1 = float(np.mean(vol[max(0, i1 - 1):min(n, i1 + 2)]))
        v2 = float(np.mean(vol[max(0, i2 - 1):min(n, i2 + 2)]))
        return v1 > 0 and v2 > 0 and v2 < v1 * 0.85

    found = []
    # 顶背离：价格创新高，MACD DIF/柱状线未创新高且连线不穿刺中间高点
    for b_idx in range(len(sh) - 1, 0, -1):
        i2, p2 = sh[b_idx]
        d2 = _win_ext(dif, i2, True)
        h2 = _win_ext(hist, i2, True)
        if d2 is None or h2 is None:
            continue
        best_pair = None
        for a_idx in range(b_idx - 1, -1, -1):
            i1, p1 = sh[a_idx]
            gap = i2 - i1
            if gap < 8:
                continue
            if gap > 75:
                break
            if not (p2 > p1 * 1.005 if p1 > 0 else p2 > p1):
                continue
            d1 = _win_ext(dif, i1, True)
            h1 = _win_ext(hist, i1, True)
            if d1 is None or h1 is None or d1 <= 0:
                continue
            if not (d2 < d1 * 0.92 and (h1 <= 0 or h2 < h1 * 0.95)):
                continue
            # 检查中间 K 线是否大幅穿破顶背离连线
            if gap > 2:
                xs = np.arange(1, gap, dtype=np.float64) / float(gap)
                line_y = p1 + (p2 - p1) * xs
                if np.any(high[i1 + 1:i2] > line_y * 1.012):
                    continue
            vd = _vol_shrunk(i1, i2)
            best_pair = {
                "kind": "top",
                "idx1": offset + i1,
                "px1": round(float(p1), 2),
                "idx2": offset + i2,
                "px2": round(float(p2), 2),
                "dif1": round(d1, 3),
                "dif2": round(d2, 3),
                "vol_div": bool(vd),
                "label": "量价+MACD顶背离" if vd else "MACD顶背离",
            }
            break
        if best_pair is not None:
            found.append((i2, best_pair))

    # 底背离：价格创新低，MACD DIF/柱状线底部抬高且连线不穿刺中间低点
    for b_idx in range(len(sl) - 1, 0, -1):
        i2, p2 = sl[b_idx]
        d2 = _win_ext(dif, i2, False)
        h2 = _win_ext(hist, i2, False)
        if d2 is None or h2 is None:
            continue
        best_pair = None
        for a_idx in range(b_idx - 1, -1, -1):
            i1, p1 = sl[a_idx]
            gap = i2 - i1
            if gap < 8:
                continue
            if gap > 75:
                break
            if not (p2 < p1 * 0.995 if p1 > 0 else p2 < p1):
                continue
            d1 = _win_ext(dif, i1, False)
            h1 = _win_ext(hist, i1, False)
            if d1 is None or h1 is None or d1 >= 0:
                continue
            if not (d2 > d1 * 0.92 and (h1 >= 0 or h2 > h1 * 0.95)):
                continue
            if gap > 2:
                xs = np.arange(1, gap, dtype=np.float64) / float(gap)
                line_y = p1 + (p2 - p1) * xs
                if np.any(low[i1 + 1:i2] < line_y * 0.988):
                    continue
            vd = _vol_shrunk(i1, i2)
            best_pair = {
                "kind": "bottom",
                "idx1": offset + i1,
                "px1": round(float(p1), 2),
                "idx2": offset + i2,
                "px2": round(float(p2), 2),
                "dif1": round(d1, 3),
                "dif2": round(d2, 3),
                "vol_div": bool(vd),
                "label": "缩量+MACD底背离" if vd else "MACD底背离",
            }
            break
        if best_pair is not None:
            found.append((i2, best_pair))

    found.sort(key=lambda x: x[0], reverse=True)
    picked = []
    for i2, item in found:
        if any(p["kind"] == item["kind"] and abs(i2 - pi) < 6 for pi, p in picked):
            continue
        picked.append((i2, item))
        if len(picked) >= 3:
            break
    return [item for _, item in picked]


def _detect_volume_profile(open_arr, high, low, close, vol_arr, offset, n_bins=36):
    """36 档精确成交量分布（Volume Profile）：重叠区间按比例分摊，输出 POC 控制点与 70% 价值区 VAH/VAL。"""
    n = len(close)
    if n < 10 or vol_arr is None:
        return None
    lb = min(n, 120)
    s = n - lb
    o = open_arr[s:] if open_arr is not None else close[s:]
    h = high[s:]
    l = low[s:]
    c = close[s:]
    v = np.where(np.isfinite(vol_arr[s:]) & (vol_arr[s:] > 0), vol_arr[s:], 0.0)
    if float(v.sum()) <= 0:
        return None

    p_min = float(np.min(l))
    p_max = float(np.max(h))
    if not (np.isfinite(p_min) and np.isfinite(p_max) and p_max > p_min + 1e-6):
        return None

    step = (p_max - p_min) / float(n_bins)
    up_bins = np.zeros(n_bins, dtype=np.float64)
    dn_bins = np.zeros(n_bins, dtype=np.float64)

    for k in range(lb):
        vk = float(v[k])
        if vk <= 0:
            continue
        target = up_bins if c[k] >= o[k] else dn_bins
        lo_k = float(l[k])
        hi_k = float(h[k])
        span = hi_k - lo_k
        if span <= 1e-9:
            b = min(n_bins - 1, max(0, int((float(c[k]) - p_min) / step)))
            target[b] += vk
            continue
        b0 = min(n_bins - 1, max(0, int((lo_k - p_min) / step)))
        b1 = min(n_bins - 1, max(0, int((hi_k - p_min) / step)))
        if b0 == b1:
            target[b0] += vk
        else:
            inv_span = 1.0 / span
            for b in range(b0, b1 + 1):
                b_lo = p_min + b * step
                b_hi = b_lo + step
                ov = min(hi_k, b_hi) - max(lo_k, b_lo)
                if ov > 0:
                    target[b] += vk * (ov * inv_span)

    tot_bins = up_bins + dn_bins
    total_vol = float(tot_bins.sum())
    if total_vol <= 0:
        return None
    poc_idx = int(np.argmax(tot_bins))
    poc = p_min + (poc_idx + 0.5) * step

    # 标准 Market Profile 70% 价值区：由 POC 向两侧贪心扩张
    va_target = total_vol * 0.70
    lo_idx = poc_idx
    hi_idx = poc_idx
    acc = float(tot_bins[poc_idx])
    while acc < va_target and (lo_idx > 0 or hi_idx < n_bins - 1):
        up_v = float(tot_bins[hi_idx + 1]) if hi_idx + 1 < n_bins else -1.0
        dn_v = float(tot_bins[lo_idx - 1]) if lo_idx - 1 >= 0 else -1.0
        if up_v >= dn_v and hi_idx + 1 < n_bins:
            hi_idx += 1
            acc += up_v
        elif lo_idx > 0:
            lo_idx -= 1
            acc += dn_v
        else:
            break

    val = p_min + lo_idx * step
    vah = p_min + (hi_idx + 1) * step
    return {
        "start_idx": offset + s,
        "end_idx": offset + n - 1,
        "p_min": round(p_min, 2),
        "p_max": round(p_max, 2),
        "step": round(step, 4),
        "poc": round(poc, 2),
        "vah": round(vah, 2),
        "val": round(val, 2),
        "max_bin_vol": round(float(tot_bins[poc_idx]), 1),
        "total_vol": round(total_vol, 1),
        "bins": [
            [round(p_min + (b + 0.5) * step, 3), round(float(up_bins[b]), 1), round(float(dn_bins[b]), 1)]
            for b in range(n_bins)
        ],
    }


def analyze_kline(kdf, interval="日线", for_drawing=False, *, limit_pcts=None, last_bar_complete=True):
    """对 charts._resample_kline 输出的日/周/月 K 线执行全套自动画线与形态/缠论/量能分析。"""
    empty = {
        "sr": [],
        "trendlines": [],
        "channel": None,
        "box": None,
        "fib": None,
        "triangle": None,
        "flag": None,
        "gaps": [],
        "abc": None,
        "formations": [],
        "avwap": [],
        "pillars": [],
        "smc": {"structures": [], "order_blocks": [], "fvgs": []},
        "divergences": [],
        "vp": None,
        "chan": {"bis": [], "segments": [], "zhongshus": [], "trend_zhongshus": [], "signals": [], "merged_count": 0},
        "volume": {"vol_ratio_5": None, "vol_ratio_20": None, "up_down_vol_ratio": None, "obv_trend": "flat", "divergence": None, "state_label": ""},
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
    if not (np.isfinite(high).all() and np.isfinite(low).all() and np.isfinite(close).all()) or float(close[-1]) <= 0:
        return empty
    open_arr = sub["open"].to_numpy(dtype=np.float64) if "open" in sub.columns else close
    if not np.isfinite(open_arr).all():
        open_arr = np.where(np.isfinite(open_arr), open_arr, close)

    if "atr14" in sub.columns:
        atr_arr = sub["atr14"].to_numpy(dtype=np.float64)
    else:
        atr_arr = high - low
    fallback_atr = max(float(np.nanmedian(high - low)), float(close[-1]) * 0.015, 0.01)
    atr_arr = np.where(np.isfinite(atr_arr) & (atr_arr > 0), atr_arr, fallback_atr)
    atr_now = float(atr_arr[-1])

    vol_arr = sub["volume"].to_numpy(dtype=np.float64) if "volume" in sub.columns else None
    vma5_arr = sub["vol_ma5"].to_numpy(dtype=np.float64) if "vol_ma5" in sub.columns else None
    vma10_arr = sub["vol_ma10"].to_numpy(dtype=np.float64) if "vol_ma10" in sub.columns else None
    obv_arr = sub["obv"].to_numpy(dtype=np.float64) if "obv" in sub.columns else None
    obv_ma30_arr = sub["obv_ma30"].to_numpy(dtype=np.float64) if "obv_ma30" in sub.columns else None
    sub_dif = sub["dif"].to_numpy(dtype=np.float64) if "dif" in sub.columns else None
    sub_hist = sub["macd_hist"].to_numpy(dtype=np.float64) if "macd_hist" in sub.columns else None

    # 缠论递归支持更长回看窗口（最多 600 根），便于形成完整的线段与高阶走势中枢
    chan_start = max(0, n_all - 600)
    sub_c = kdf.iloc[chan_start:]
    c_high = sub_c["high"].to_numpy(dtype=np.float64)
    c_low = sub_c["low"].to_numpy(dtype=np.float64)
    if not (np.isfinite(c_high).all() and np.isfinite(c_low).all()):
        c_high, c_low, chan_start = high, low, win_start
        sub_c = sub
    c_hist = sub_c["macd_hist"].to_numpy(dtype=np.float64) if "macd_hist" in sub_c.columns else np.zeros(len(sub_c))
    c_dif = sub_c["dif"].to_numpy(dtype=np.float64) if "dif" in sub_c.columns else np.zeros(len(sub_c))

    sr = _detect_sr(high, low, close, atr_now, win_start, interval)
    trendlines, channel = _detect_trend_and_channel(high, low, close, atr_arr, atr_now, win_start, interval)
    box = _detect_box(high, low, close, atr_now, win_start, interval)
    fib, triangle, flag, abc, gaps, formations = None, None, None, None, [], []
    avwap, pillars, smc, divergences, vp = [], [], {"structures": [], "order_blocks": [], "fvgs": []}, [], None
    if not for_drawing:
        fib = _detect_fib(high, low, win_start)
        triangle, flag = _detect_triangle_wedge_flag(high, low, close, atr_arr, atr_now, win_start, interval)
        gaps = _detect_gaps(high, low, close, atr_arr, win_start)
        abc, formations = _detect_patterns_and_abc(high, low, close, atr_arr, win_start)
        avwap = _detect_avwap(high, low, close, vol_arr, vma5_arr, win_start, interval)
        pillars = _detect_pillars(open_arr, high, low, close, vol_arr, vma5_arr, win_start, interval,
                                  None if limit_pcts is None else limit_pcts[win_start:])
        smc = _detect_smc(open_arr, high, low, close, atr_arr, win_start)
        divergences = _detect_divergences(high, low, sub_dif, sub_hist, vol_arr, win_start)
        vp = _detect_volume_profile(open_arr, high, low, close, vol_arr, win_start)
    chan = _detect_chanlun(c_high, c_low, c_hist, c_dif, chan_start)
    # 盘中累计量不能与全天量比较：量能体检只用已收盘 K 线。
    full = slice(None) if last_bar_complete else slice(None, -1)
    volume_diag = _analyze_volume(*(a if a is None else a[full] for a in (
        close, high, low, vol_arr, vma5_arr, vma10_arr, obv_arr, obv_ma30_arr)))
    if not last_bar_complete:
        volume_diag["basis"] = "截至上一根已收盘 K 线"

    # 给已突破/破位的箱体、三角、旗形与经典形态直接打上「放量/缩量」量能确认标签
    _attach_breakout_volume(box, vol_arr, vma5_arr, vma10_arr, win_start)
    _attach_breakout_volume(triangle, vol_arr, vma5_arr, vma10_arr, win_start)
    _attach_breakout_volume(flag, vol_arr, vma5_arr, vma10_arr, win_start)
    for fm in formations:
        _attach_breakout_volume(fm, vol_arr, vma5_arr, vma10_arr, win_start, break_local_idx=_neckline_break(fm, close, win_start))
    if not last_bar_complete:
        # 突破发生在未收盘 K 线时，累计量不足以判定缩量；已达到放量标准的仍成立。
        for item in (box, triangle, flag, *formations):
            if item and item.get("vol_confirm") in ("缩量", "平量") and item.pop("_vol_last", 0) >= len(close) - 1:
                item.pop("vol_confirm")
                item.pop("vol_ratio", None)
    for item in (box, triangle, flag, *formations):
        if item:
            item.pop("_vol_last", None)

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
        vc_b = box.get("vol_confirm") if box.get("vol_confirm") in ("放量", "缩量") else ""
        summary.append(f"{vc_b}{box['status']}" + (f"(目标{box['target']:.2f})" if box.get("target") else ""))
    if flag:
        summary.append(f"{flag['name']}·{flag['status']}")
    elif triangle:
        summary.append(f"{triangle['name']}·{triangle['status']}")
    if formations:
        f0 = formations[0]
        summary.append(f"{f0['name']}·{f0['status']}(目标{f0['target']:.2f})")
    elif abc:
        summary.append(f"{'看涨' if abc['direction'] == 'up' else '看跌'}ABC(1:1={abc['target_100']:.2f})")
    if gaps:
        summary.append(f"{len(gaps)}个未补缺口")
    if avwap:
        summary.append(f"AVWAP{avwap[0]['label']}{avwap[0]['current_px']:.2f}")
    if pillars:
        summary.append(f"{pillars[0]['label']}[{pillars[0]['bottom']:.2f}-{pillars[0]['top']:.2f}]")
    if smc["structures"]:
        ls_smc = smc["structures"][-1]
        summary.append(f"SMC{ls_smc['label']}@{ls_smc['price']:.2f}")
    if divergences:
        summary.append(divergences[0]["label"])
    if vp:
        summary.append(f"POC {vp['poc']:.2f}")
    if chan["signals"]:
        ls = chan["signals"][-1]
        summary.append(f"缠论{ls['label']}@{ls['px']:.2f}")
    elif chan["trend_zhongshus"]:
        lt = chan["trend_zhongshus"][-1]
        summary.append(f"走势中枢[{lt['zd']:.2f}-{lt['zg']:.2f}]")
    elif chan["zhongshus"]:
        lz = chan["zhongshus"][-1]
        summary.append(f"笔中枢[{lz['zd']:.2f}-{lz['zg']:.2f}]")

    return {
        "sr": sr,
        "trendlines": trendlines,
        "channel": channel,
        "box": box,
        "fib": fib,
        "triangle": triangle,
        "flag": flag,
        "gaps": gaps,
        "abc": abc,
        "formations": formations,
        "avwap": avwap,
        "pillars": pillars,
        "smc": smc,
        "divergences": divergences,
        "vp": vp,
        "chan": chan,
        "volume": volume_diag,
        "summary": summary,
    }


def _np_ema_alpha(arr, alpha):
    n = len(arr)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    vals = arr.tolist()
    one_minus = 1.0 - alpha
    val = vals[0]
    out = [val] * n
    for i in range(1, n):
        val = alpha * vals[i] + one_minus * val
        out[i] = val
    return np.asarray(out, dtype=np.float64)


def _np_roll_mean(arr, window):
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < window:
        return out
    if np.isnan(arr).any():
        win = np.lib.stride_tricks.sliding_window_view(arr, window)
        out[window - 1:] = np.mean(win, axis=1)
        return out
    cs = np.empty(n + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(arr, out=cs[1:])
    out[window - 1:] = (cs[window:] - cs[:-window]) / float(window)
    return out


def analyze_kline_arrays(open_arr, high_arr, low_arr, close_arr, vol_arr, interval="日线"):
    """纯 NumPy 画线风控分析（免去 DataFrame/日期解析开销，结果与 analyze_kline(for_drawing=True) 一致）。"""
    o = np.asarray(open_arr, dtype=np.float64)
    h = np.asarray(high_arr, dtype=np.float64)
    l = np.asarray(low_arr, dtype=np.float64)
    c = np.asarray(close_arr, dtype=np.float64)
    v = np.asarray(vol_arr, dtype=np.float64)
    valid_ohlc = np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c)
    if not valid_ohlc.all():
        h, l, c, v = h[valid_ohlc], l[valid_ohlc], c[valid_ohlc], v[valid_ohlc]
    n = len(c)
    if n < 35 or float(c[-1]) <= 0:
        raise ValueError("画线所需有效行情不足")
    v = np.where(np.isfinite(v) & (v >= 0), v, np.nan)

    dif = _np_ema_alpha(c, 2.0 / 13.0) - _np_ema_alpha(c, 2.0 / 27.0)
    dea = _np_ema_alpha(dif, 2.0 / 10.0)
    macd_hist = (dif - dea) * 2.0

    prev_c = np.empty(n, dtype=np.float64)
    prev_c[0] = np.nan
    prev_c[1:] = c[:-1]
    tr = np.fmax.reduce([h - l, np.abs(h - prev_c), np.abs(l - prev_c)])
    atr_arr = _np_ema_alpha(tr, 1.0 / 14.0)
    atr_arr[:13] = np.nan
    fallback_atr = max(float(np.nanmedian(h - l)), float(c[-1]) * 0.015, 0.01)
    atr_arr = np.where(np.isfinite(atr_arr) & (atr_arr > 0), atr_arr, fallback_atr)
    atr_now = float(atr_arr[-1])

    vma5 = _np_roll_mean(v, 5)
    vma10 = _np_roll_mean(v, 10)
    dc = np.empty(n, dtype=np.float64)
    dc[0] = 0.0
    dc[1:] = c[1:] - c[:-1]
    signed_v = np.sign(dc) * v
    if np.isnan(signed_v).any():
        # Match pandas cumsum skipping NaN (leaving NaN at NaN positions)
        mask_nan = np.isnan(signed_v)
        obv = np.cumsum(np.where(mask_nan, 0.0, signed_v))
        obv[mask_nan] = np.nan
    else:
        obv = np.cumsum(signed_v)
    obv_ma30 = _np_roll_mean(obv, 30)

    sr = _detect_sr(h, l, c, atr_now, 0, interval)
    trendlines, channel = _detect_trend_and_channel(h, l, c, atr_arr, atr_now, 0, interval)
    box = _detect_box(h, l, c, atr_now, 0, interval)
    chan = _detect_chanlun(h, l, macd_hist, dif, 0)
    volume_diag = _analyze_volume(c, h, l, v, vma5, vma10, obv, obv_ma30)
    _attach_breakout_volume(box, v, vma5, vma10, 0)
    if box:
        box.pop("_vol_last", None)
    return {
        "sr": sr,
        "trendlines": trendlines,
        "channel": channel,
        "box": box,
        "chan": chan,
        "volume": volume_diag,
        "_n_bars": n,
    }
