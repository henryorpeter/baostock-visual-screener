"""KLineRadar 独立资金子交易台引擎：支持「打板专用仓 (board)」与「爱坤战法独立仓 (tail)」，资金与主模拟盘完全隔离。"""

import json
import logging
import re
import threading
import time

import db
import engine
import paper_trader as pt
import resident
import sync

VALID_DESKS = ("board", "tail", "leader")

DEFAULT_DESK_CONFIGS = {
    "board": {
        "enabled": False,
        "initial_cash": 50000.0,
        "max_positions": 2,
        "max_pos_pct": 45.0,
        "min_rush_score": 70,
        "max_dist_limit_pct": 2.0,
        "min_amount_yi": 1.5,
        "require_sector_assist": False,
        "prewarn_enabled": True,
        "prewarn_dist_pct": 4.0,
        "prewarn_min_score": 65,
        "buy_start_time": "09:35",
        "buy_end_time": "14:30",
        "stop_loss_pct": 5.0,
        "profit_activate_pct": 3.0,
        "profit_drawdown_pct": 2.0,
        "exit_time": "14:45",
        "skip_one_word": True,
        "exclude_st": True,
        "exclude_gem_star": False,
        "commission_rate": 0.00025,
        "stamp_duty_rate": 0.0005,
        "slippage_bps": 10.0,
    },
    "tail": {
        "enabled": False,
        "initial_cash": 50000.0,
        "max_positions": 2,
        "max_pos_pct": 45.0,
        "strategies": list(pt.DEFAULT_STRATEGIES),
        "min_score": 55,
        "min_amount_yi": 1.0,
        "use_drawing_filter": True,
        "buy_start_time": "14:45",
        "buy_end_time": "14:55",
        "stop_loss_pct": 5.0,
        "profit_activate_pct": 2.0,
        "profit_drawdown_pct": 1.0,
        "exit_time": "14:50",
        "exclude_st": True,
        "exclude_gem_star": False,
        "commission_rate": 0.00025,
        "stamp_duty_rate": 0.0005,
        "slippage_bps": 5.0,
    },
    "leader": {
        "enabled": False,
        "initial_cash": 50000.0,
        "max_positions": 3,
        "max_pos_pct": 33.0,
        "buy_start_time": "09:40",
        "buy_end_time": "14:45",
        "stop_loss_pct": 5.0,
        "profit_activate_pct": 8.0,
        "profit_drawdown_pct": 3.0,
        "max_hold_days": 5,
        "ma5_exit_enabled": True,
        "min_buy_pct": -3.0,
        "max_buy_pct": 7.5,
        "use_core_leaders": True,
        "use_capacity_leaders": True,
        "use_trend_midcaps": True,
        "only_mainline_trend": False,
        "pause_on_ice_phase": True,
        "trend_only_on_divergence": True,
        "require_vwap_above": True,
        "exclude_st": True,
        "exclude_gem_star": False,
        "commission_rate": 0.00025,
        "stamp_duty_rate": 0.0005,
        "slippage_bps": 5.0,
    },
}

_DESK_LABEL = {"board": "打板专用仓", "tail": "爱坤战法独立仓", "leader": "龙头主线独立仓"}
_TIME_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


def _now_cn():
    return sync._quote_now()


def _finite(v):
    return pt._finite(v)


def _normalize_time(val, default, lo, hi):
    s = str(val or "").strip()
    if not _TIME_RE.fullmatch(s):
        return default
    return s if lo <= s <= hi else default


def _normalize_config(desk_id, raw):
    base = DEFAULT_DESK_CONFIGS[desk_id]
    cfg = dict(base)
    if isinstance(cfg.get("strategies"), list):
        cfg["strategies"] = list(cfg["strategies"])
    if not isinstance(raw, dict):
        return cfg
    for bk in (
        "enabled", "skip_one_word", "exclude_st", "exclude_gem_star",
        "use_drawing_filter", "require_sector_assist", "prewarn_enabled",
        "ma5_exit_enabled", "use_core_leaders", "use_capacity_leaders",
        "use_trend_midcaps", "only_mainline_trend", "pause_on_ice_phase",
        "trend_only_on_divergence", "require_vwap_above",
    ):
        if bk in cfg and isinstance(raw.get(bk), bool):
            cfg[bk] = raw[bk]
    cfg["initial_cash"] = pt._clamp_float(raw.get("initial_cash"), cfg["initial_cash"], 10000.0, 1e8)
    cfg["max_positions"] = pt._clamp_int(raw.get("max_positions"), cfg["max_positions"], 1, 10)
    cfg["max_pos_pct"] = pt._clamp_float(raw.get("max_pos_pct"), cfg["max_pos_pct"], 10.0, 100.0)
    cfg["stop_loss_pct"] = pt._clamp_float(raw.get("stop_loss_pct"), cfg["stop_loss_pct"], 1.0, 20.0)
    cfg["profit_activate_pct"] = pt._clamp_float(raw.get("profit_activate_pct"), cfg["profit_activate_pct"], 0.1, 30.0)
    cfg["profit_drawdown_pct"] = pt._clamp_float(raw.get("profit_drawdown_pct"), cfg["profit_drawdown_pct"], 0.1, 15.0)
    cfg["commission_rate"] = pt._clamp_float(raw.get("commission_rate"), cfg["commission_rate"], 0.0, 0.005)
    cfg["stamp_duty_rate"] = pt._clamp_float(raw.get("stamp_duty_rate"), cfg["stamp_duty_rate"], 0.0, 0.005)
    cfg["slippage_bps"] = pt._clamp_float(raw.get("slippage_bps"), cfg["slippage_bps"], 0.0, 100.0)
    if desk_id == "board":
        cfg["min_rush_score"] = pt._clamp_int(raw.get("min_rush_score"), cfg["min_rush_score"], 1, 99)
        cfg["max_dist_limit_pct"] = pt._clamp_float(raw.get("max_dist_limit_pct"), cfg["max_dist_limit_pct"], 0.0, 10.0)
        cfg["min_amount_yi"] = pt._clamp_float(raw.get("min_amount_yi"), cfg["min_amount_yi"], 0.0, 200.0)
        cfg["prewarn_dist_pct"] = pt._clamp_float(raw.get("prewarn_dist_pct"), cfg["prewarn_dist_pct"], 0.5, 8.0)
        cfg["prewarn_min_score"] = pt._clamp_int(raw.get("prewarn_min_score"), cfg["prewarn_min_score"], 1, 99)
        cfg["buy_start_time"] = _normalize_time(raw.get("buy_start_time"), cfg["buy_start_time"], "09:30", "14:50")
        cfg["buy_end_time"] = _normalize_time(raw.get("buy_end_time"), cfg["buy_end_time"], "09:35", "14:55")
        cfg["exit_time"] = _normalize_time(raw.get("exit_time"), cfg["exit_time"], "09:35", "14:56")
    elif desk_id == "leader":
        cfg["max_hold_days"] = pt._clamp_int(raw.get("max_hold_days"), cfg["max_hold_days"], 1, 30)
        cfg["min_buy_pct"] = pt._clamp_float(raw.get("min_buy_pct"), cfg["min_buy_pct"], -9.5, 5.0)
        cfg["max_buy_pct"] = pt._clamp_float(raw.get("max_buy_pct"), cfg["max_buy_pct"], 1.0, 19.0)
        if cfg["min_buy_pct"] >= cfg["max_buy_pct"]:
            cfg["min_buy_pct"], cfg["max_buy_pct"] = base["min_buy_pct"], base["max_buy_pct"]
        cfg["buy_start_time"] = _normalize_time(raw.get("buy_start_time"), cfg["buy_start_time"], "09:30", "14:50")
        cfg["buy_end_time"] = _normalize_time(raw.get("buy_end_time"), cfg["buy_end_time"], "09:35", "14:55")
    else:
        cfg["min_score"] = pt._clamp_int(raw.get("min_score"), cfg["min_score"], 0, 300)
        cfg["min_amount_yi"] = pt._clamp_float(raw.get("min_amount_yi"), cfg["min_amount_yi"], 0.0, 200.0)
        cfg["buy_start_time"] = _normalize_time(raw.get("buy_start_time"), cfg["buy_start_time"], "14:30", "14:55")
        cfg["buy_end_time"] = _normalize_time(raw.get("buy_end_time"), cfg["buy_end_time"], "14:31", "14:56")
        cfg["exit_time"] = _normalize_time(raw.get("exit_time"), cfg["exit_time"], "09:30", "14:56")
        if isinstance(raw.get("strategies"), list):
            valid = list(dict.fromkeys(s for s in raw["strategies"] if isinstance(s, str) and s in engine.STRATEGIES))
            if valid:
                cfg["strategies"] = valid
    if cfg["buy_start_time"] >= cfg["buy_end_time"]:
        cfg["buy_start_time"], cfg["buy_end_time"] = base["buy_start_time"], base["buy_end_time"]
    return cfg


def get_config(desk_id):
    raw = db._setting_get(f"desk_config_{desk_id}", "")
    if not raw:
        return _normalize_config(desk_id, {})
    try:
        return _normalize_config(desk_id, json.loads(raw))
    except Exception:
        return _normalize_config(desk_id, {})


def any_enabled():
    return any(get_config(d).get("enabled") for d in VALID_DESKS)


def save_config(desk_id, patch):
    cur = get_config(desk_id)
    if isinstance(patch, dict):
        cur.update(patch)
    cfg = _normalize_config(desk_id, cur)
    db._setting_set(f"desk_config_{desk_id}", json.dumps(cfg, ensure_ascii=False))
    with db.connect(timeout=15) as conn:
        has_activity = (
            conn.execute("SELECT 1 FROM desk_positions WHERE desk_id=? LIMIT 1", (desk_id,)).fetchone()
            or conn.execute("SELECT 1 FROM desk_trades WHERE desk_id=? LIMIT 1", (desk_id,)).fetchone()
        )
        if not has_activity:
            acct = db.desk_account_get(desk_id, cfg["initial_cash"], connection=conn)
            if abs(acct["initial_cash"] - cfg["initial_cash"]) > 1e-6:
                now_str = _now_cn().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    "UPDATE desk_account SET initial_cash=?, cash=?, updated_at=? WHERE desk_id=?",
                    (cfg["initial_cash"], cfg["initial_cash"], now_str, desk_id),
                )
    return cfg


def is_one_word_board(quote):
    """识别开盘一字板（最低价=最高价=涨停价）或已封死无卖盘（ask_vol==0）。"""
    if not isinstance(quote, dict):
        return False
    lu = quote.get("limit_up")
    lo, hi, px = quote.get("low"), quote.get("high"), quote.get("price")
    if _finite(lu) and _finite(lo) and _finite(hi) and float(lu) > 0:
        if abs(float(lo) - float(lu)) <= 0.011 and abs(float(hi) - float(lu)) <= 0.011:
            return True
    ask_vol = quote.get("ask_vol")
    if _finite(lu) and _finite(px) and abs(float(px) - float(lu)) <= 0.011 and _finite(ask_vol) and float(ask_vol) <= 0:
        return True
    return False


def _is_gem_star(code):
    return str(code or "").startswith(("sz.300", "sz.301", "sh.688", "sh.689"))


def _size_desk_buy(code, price, cfg, cash, remaining, limit_up, limit_down, *, best_ask=None):
    denied = {"allowed": False, "reason": "", "shares": 0}
    err = pt._board_entry_error(price, limit_up, limit_down)
    if err:
        return dict(denied, reason=err)
    equity = cash + sum(p["shares"] * px for p, px in remaining)
    if not _finite(equity) or equity <= 0 or not _finite(cash) or cash <= 0:
        return dict(denied, reason="当前独立账户可用资金不足")
    # 按盘口实时价格浮动买入：优先用有效卖一价，否则用实时现价，加滑点且封顶不超涨停价（板上未封死时亦可买）
    base_px = float(price)
    if (_finite(best_ask) and float(best_ask) > 0
            and float(limit_down) - 1e-6 <= float(best_ask) <= float(limit_up) + 1e-6):
        base_px = float(best_ask)
    entry = min(pt._slippage_price(base_px, cfg["slippage_bps"]), float(limit_up))
    budget = min(cash, equity * float(cfg["max_pos_pct"]) / 100.0)
    minimum = 200 if str(code).startswith(("sh.688", "sh.689")) else 100
    shares = min(int(budget // (entry * 100)) * 100, 100000)
    while shares >= minimum:
        amt = round(shares * entry, 2)
        fee = pt.calc_buy_fee(amt, cfg)
        if amt + fee <= budget + 1e-6:
            stop = round(entry * (1.0 - float(cfg["stop_loss_pct"]) / 100.0), 2)
            return {
                "allowed": True, "reason": "", "entry_price": entry, "shares": shares,
                "amount": amt, "fee": fee, "stop_loss": stop,
            }
        shares -= 100
    return dict(denied, reason=f"单票预算（¥{budget:,.2f}）不足以买入 {minimum} 股")


def _classify_exit_reason(reason):
    r = str(reason or "")
    if "冲高回落" in r or "止盈" in r:
        return "冲高回落止盈"
    if "MA5" in r or "5日线" in r or "破位" in r:
        return "跌破MA5退出"
    if "止损" in r:
        return "兜底止损"
    if "轮动" in r or "持仓满" in r:
        return "持股到期轮动"
    if "尾盘" in r or "到点" in r or "未连板" in r:
        return "尾盘/到点退出"
    if "手动" in r:
        return "手动卖出"
    return "其他退出"


def _ma5_map(codes, before_day):
    """纯本地 SQLite 查询各股截至前一日的 5 日均线，用于龙头主线仓 MA5 破位趋势保护。"""
    clean = list(dict.fromkeys(c for c in codes if c))
    if not clean:
        return {}
    out = {}
    try:
        with db.connect(timeout=15) as conn:
            ph = ",".join("?" * len(clean))
            rows = conn.execute(
                f"SELECT code, close FROM ("
                f"  SELECT code, close, ROW_NUMBER() OVER (PARTITION BY code ORDER BY date DESC) AS rn "
                f"  FROM daily WHERE code IN ({ph}) AND date < ? AND volume > 0"
                f") WHERE rn <= 5",
                (*clean, str(before_day)),
            ).fetchall()
        grouped = {}
        for c, cl in rows:
            if _finite(cl) and float(cl) > 0:
                grouped.setdefault(c, []).append(float(cl))
        for c, vals in grouped.items():
            if len(vals) >= 5:
                out[c] = round(sum(vals[:5]) / 5.0, 2)
    except Exception:
        pass
    return out


def _finish_trade_buckets(bucket_map, key_field, extra_keys=()):
    rows = []
    for b in sorted(bucket_map.values(), key=lambda x: (-x["pnl"], -x["trades"], str(x[key_field]))):
        s_avg_w = (b["win_pnl"] / b["wins"]) if b["wins"] else 0.0
        s_avg_l = (b["loss_pnl"] / b["losses"]) if b["losses"] else 0.0
        s_pf = round(s_avg_w / s_avg_l, 2) if b["wins"] and s_avg_l > 0 else None
        row = {
            key_field: b[key_field],
            "trades": b["trades"],
            "wins": b["wins"],
            "win_rate": round(100.0 * b["wins"] / b["trades"], 1),
            "avg_pnl_pct": round(b["pct_sum"] / b["trades"], 2),
            "avg_win": round(s_avg_w, 2),
            "avg_loss": round(s_avg_l, 2),
            "profit_factor": s_pf,
            "pnl": round(b["pnl"], 2),
        }
        for ek in extra_keys:
            row[ek] = b.get(ek, "")
        rows.append(row)
    return rows


def _desk_trade_metrics(trades, equity=None, initial_cash=0.0):
    sells = [t for t in trades if t.get("action") == "SELL" and t.get("pnl") is not None]
    buys = [t for t in trades if t.get("action") == "BUY"]
    wins = [t for t in sells if float(t["pnl"]) > 0]
    losses = [t for t in sells if float(t["pnl"]) < 0]
    flat_cnt = len(sells) - len(wins) - len(losses)
    win_rate = round(100.0 * len(wins) / len(sells), 1) if sells else None
    avg_win = round(sum(float(t["pnl"]) for t in wins) / len(wins), 2) if wins else 0.0
    avg_loss = round(abs(sum(float(t["pnl"]) for t in losses) / len(losses)), 2) if losses else 0.0
    pf = round(avg_win / avg_loss, 2) if wins and avg_loss > 0 else None
    realized = round(sum(float(t["pnl"]) for t in sells), 2)
    fees = round(sum(float(t.get("fee") or 0.0) for t in trades), 2)
    turnover = round(sum(float(t.get("amount") or 0.0) for t in trades), 2)
    avg_pnl_pct = round(sum(float(t.get("pnl_pct") or 0.0) for t in sells) / len(sells), 2) if sells else None
    expectancy = round(realized / len(sells), 2) if sells else None
    fee_to_init = round(100.0 * fees / float(initial_cash), 2) if initial_cash and float(initial_cash) > 0 else 0.0

    # 最大回撤（按交易日升序计算）
    max_dd = 0.0
    peak = float(initial_cash) if initial_cash and float(initial_cash) > 0 else 0.0
    for row in sorted(equity or [], key=lambda x: str(x.get("day") or "")):
        eq = float(row["total_equity"]) if row.get("total_equity") is not None else peak
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)
    max_dd = round(max_dd, 2)

    # 按时间升序计算连胜/连亏，并同步做四维归因拆解
    ordered_sells = sorted(
        sells,
        key=lambda t: (str(t.get("trade_date") or ""), str(t.get("trade_time") or ""), int(t.get("id") or 0)),
    )
    max_w_streak = cur_w = 0
    max_l_streak = cur_l = 0
    by_exit = {}
    by_strat = {}
    by_stock = {}
    by_day = {}
    for t in ordered_sells:
        pv = float(t["pnl"])
        pct_v = float(t.get("pnl_pct") or 0.0)
        if pv > 0:
            cur_w += 1
            cur_l = 0
            max_w_streak = max(max_w_streak, cur_w)
        elif pv < 0:
            cur_l += 1
            cur_w = 0
            max_l_streak = max(max_l_streak, cur_l)
        else:
            cur_w = cur_l = 0

        ek = _classify_exit_reason(t.get("reason"))
        sk = str(t.get("strategy") or "未标注策略")
        ck = str(t.get("code") or "")
        dk = str(t.get("trade_date") or "")
        for bmap, kf, kv, extra in (
            (by_exit, "exit_type", ek, {}),
            (by_strat, "strategy", sk, {}),
            (by_stock, "code", ck, {"name": str(t.get("name") or ck)}),
        ):
            b = bmap.setdefault(kv, {
                kf: kv, "trades": 0, "wins": 0, "losses": 0,
                "win_pnl": 0.0, "loss_pnl": 0.0, "pnl": 0.0, "pct_sum": 0.0, **extra,
            })
            b["trades"] += 1
            b["pnl"] += pv
            b["pct_sum"] += pct_v
            if pv > 0:
                b["wins"] += 1
                b["win_pnl"] += pv
            elif pv < 0:
                b["losses"] += 1
                b["loss_pnl"] += abs(pv)
        dbucket = by_day.setdefault(dk, {"date": dk, "trades": 0, "wins": 0, "pnl": 0.0})
        dbucket["trades"] += 1
        dbucket["pnl"] += pv
        if pv > 0:
            dbucket["wins"] += 1

    day_rows = [
        {
            "date": d["date"],
            "trades": d["trades"],
            "wins": d["wins"],
            "win_rate": round(100.0 * d["wins"] / d["trades"], 1),
            "pnl": round(d["pnl"], 2),
        }
        for d in sorted(by_day.values(), key=lambda x: x["date"])[-30:]
    ]

    def _brief_trade(t):
        return {
            "code": str(t.get("code") or ""),
            "name": str(t.get("name") or ""),
            "trade_date": str(t.get("trade_date") or ""),
            "pnl": round(float(t["pnl"]), 2),
            "pnl_pct": round(float(t.get("pnl_pct") or 0.0), 2),
            "reason": str(t.get("reason") or ""),
        }

    best_t = _brief_trade(max(sells, key=lambda x: float(x["pnl"]))) if sells else None
    worst_t = _brief_trade(min(sells, key=lambda x: float(x["pnl"]))) if sells else None

    return {
        "realized_pnl": realized,
        "total_fees": fees,
        "closed_trades": len(sells),
        "total_trades": len(trades),
        "win_rate": win_rate,
        "profit_factor": pf,
        "max_drawdown_pct": max_dd,
        "analysis": {
            "total_trades": len(trades),
            "buy_count": len(buys),
            "closed_trades": len(sells),
            "wins": len(wins),
            "losses": len(losses),
            "flat": flat_cnt,
            "win_rate": win_rate,
            "profit_factor": pf,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "avg_pnl_pct": avg_pnl_pct,
            "expectancy": expectancy,
            "realized_pnl": realized,
            "total_fees": fees,
            "total_turnover": turnover,
            "fee_to_init_pct": fee_to_init,
            "max_drawdown_pct": max_dd,
            "max_win_streak": max_w_streak,
            "max_loss_streak": max_l_streak,
            "best_trade": best_t,
            "worst_trade": worst_t,
            "by_exit": _finish_trade_buckets(by_exit, "exit_type"),
            "by_strategy": _finish_trade_buckets(by_strat, "strategy"),
            "by_stock": _finish_trade_buckets(by_stock, "code", extra_keys=("name",)),
            "by_day": day_rows,
        },
    }


def _estimate_cond_order(code, price, limit_up, cfg, equity, cash):
    """估算手动券商条件单参数：涨停价、触发价（涨停前1~2档）、按独立仓位折算的建议股数与金额。"""
    if not _finite(price) or float(price) <= 0:
        return None, None, 0, 0.0
    px = float(price)
    lu = round(float(limit_up), 2) if (_finite(limit_up) and float(limit_up) > 0) else None
    if lu is None:
        return None, None, 0, 0.0
    tick_buf = 0.05 if lu >= 50.0 else 0.02
    trigger_px = round(min(lu, max(px, lu - tick_buf)), 2)
    eq = float(equity) if _finite(equity) and float(equity) > 0 else float(cfg.get("initial_cash") or 50000.0)
    ca = float(cash) if _finite(cash) and float(cash) >= 0 else eq
    budget = min(ca, eq * float(cfg.get("max_pos_pct") or 45.0) / 100.0)
    minimum = 200 if str(code).startswith(("sh.688", "sh.689")) else 100
    shares = min(int(budget // (lu * 100)) * 100, 100000)
    if shares < minimum:
        shares = 0
    return lu, trigger_px, shares, round(shares * lu, 2)


def _format_desk_notify(code, name, lines, pcfg):
    """复用主模拟盘卡片格式：飞书带 `6位代码` 自动生成一键唤起同花顺按钮，PushPlus 生成点击复制按钮。"""
    stock_block = pt._notify_stock(name, code, pcfg)
    if pt._notify_html(pcfg):
        body_html = "".join(f'<p style="margin:6px 0;line-height:1.55">{pt.escape(str(ln))}</p>' for ln in lines if ln)
        return pt._notify_wrap(stock_block + body_html)
    md_lines = "\n".join(f"- {pt._notify_text(ln, pcfg)}" for ln in lines if ln)
    return f"{stock_block}\n\n{md_lines}"


class IndependentDeskTrader:
    def __init__(self, desk_id):
        assert desk_id in VALID_DESKS
        self.desk_id = desk_id
        self.label = _DESK_LABEL[desk_id]
        self._lock = threading.Lock()
        self._bg_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._last_run_at = ""
        self._last_run_msg = f"就绪（{self.label}）"
        self._cached_tail_candidates = []
        self._cached_leader_candidates = []
        self._last_leader_sentiment = {}
        self._prewarn_sent = {}  # code -> trade_date（同股同日仅推一次提前预警，防刷屏）
        self._last_tail_scan_at = 0.0
        self._last_leader_scan_at = 0.0
        self._last_eq_persist_at = 0.0

    def ensure_background(self):
        with self._bg_lock:
            cfg = get_config(self.desk_id)
            if cfg.get("enabled"):
                if self.desk_id == "board":
                    try:
                        radar = sync.get_radar_singleton()
                        if not getattr(radar, "_enabled", False):
                            radar.configure(enabled=True, scope="all")
                    except Exception as exc:
                        logging.warning("启动联动开启异动雷达失败：%s", exc)
                if self._thread is None or not self._thread.is_alive():
                    self._stop.clear()
                    self._thread = threading.Thread(target=self._loop, name=f"desk-{self.desk_id}", daemon=True)
                    self._thread.start()

    def wake(self):
        self.ensure_background()
        self._wake.set()

    def configure(self, patch):
        with self._lock:
            enabling = isinstance(patch, dict) and patch.get("enabled") is True
            disabling = isinstance(patch, dict) and patch.get("enabled") is False
            if enabling:
                resident.set_enabled(True)
            cfg = save_config(self.desk_id, patch)
            if self.desk_id == "leader" and isinstance(patch, dict) and any(
                k in patch for k in ("use_core_leaders", "use_capacity_leaders", "use_trend_midcaps", "only_mainline_trend", "exclude_st", "exclude_gem_star")
            ):
                self._cached_leader_candidates = []
                self._last_leader_scan_at = 0.0
            if self.desk_id == "board" and cfg.get("enabled"):
                try:
                    sync.get_radar_singleton().configure(enabled=True, scope="all")
                except Exception as exc:
                    logging.warning("联动开启异动雷达失败：%s", exc)
            if disabling and not any_enabled():
                pcfg = pt.get_config()
                if not pcfg.get("enabled") and not pcfg.get("tail_nextday_enabled"):
                    resident.set_enabled(False)
            return cfg

    def reset_account(self, initial_cash=None):
        with self._lock:
            cap = get_config(self.desk_id)["initial_cash"] if initial_cash is None else initial_cash
            cap = save_config(self.desk_id, {"initial_cash": cap})["initial_cash"]
            db.desk_account_reset(self.desk_id, cap)
            self._last_run_msg = f"{self.label}已重置（独立本金 ¥{cap:,.2f}）"

    def _latest_prices_for(self, codes, live=True):
        return pt.get_manager()._latest_prices_for(list(codes), live=live)

    def _dispatch_notify(self, title, body, *, code="", name="", lines=None):
        try:
            pcfg = pt.get_config()
            if pcfg.get("notify_enabled") and pcfg.get("notify_token"):
                content = _format_desk_notify(code, name, lines or [body], pcfg) if code else body
                pt.get_manager()._dispatch_notify_async(title, content, pcfg)
        except Exception:
            pass

    def _board_candidates(self, cfg, *, acct=None, remaining=None):
        try:
            snap = sync.get_radar_singleton().snapshot()
        except Exception:
            return []
        alerts = snap.get("alerts") or []
        latest_q = snap.get("latest_quotes") or {}
        limit_up_codes = set(snap.get("limit_up_codes") or [])
        min_amt = float(cfg.get("min_amount_yi") or 0.0)
        pre_on = bool(cfg.get("prewarn_enabled", True))
        pre_dist = float(cfg.get("prewarn_dist_pct") or 4.0)
        pre_score = int(cfg.get("prewarn_min_score") or 65)
        max_dist = float(cfg["max_dist_limit_pct"])
        min_score = int(cfg["min_rush_score"])

        cash_val = acct["cash"] if isinstance(acct, dict) else float(cfg.get("initial_cash") or 50000.0)
        mv_val = sum(p["shares"] * px for p, px in (remaining or []))
        eq_val = cash_val + mv_val

        by_code = {}
        for a in alerts:
            if a.get("live_stream"):
                continue
            tag = a.get("tag")
            if tag not in ("冲板扫货", "急速拉升"):
                continue
            code = str(a.get("code") or "")
            if not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
                continue
            name = str(a.get("name") or code)
            if cfg.get("exclude_st", True) and ("ST" in name.upper() or "退" in name):
                continue
            if cfg.get("exclude_gem_star", False) and _is_gem_star(code):
                continue
            score = a.get("rush_score")
            dist = a.get("dist_limit")
            if not _finite(score) or not _finite(dist):
                continue
            lq = latest_q.get(code) or {}
            amt_raw = lq.get("amount_yi") if _finite(lq.get("amount_yi")) else a.get("amount_yi")
            amt_yi = round(float(amt_raw), 2) if _finite(amt_raw) else None
            if amt_yi is not None and min_amt > 0 and amt_yi < min_amt:
                continue

            px = lq.get("price") if _finite(lq.get("price")) else a.get("price")
            pct = lq.get("pctChg") if _finite(lq.get("pctChg")) else a.get("pctChg")
            lu_raw = a.get("limit_up")
            score_f, dist_f = float(score), float(dist)
            if _finite(lu_raw) and float(lu_raw) > 0 and _finite(px) and float(px) > 0:
                # 按当前实时价格重算距涨停空间，避免用过期告警误判
                dist_f = max(0.0, (float(lu_raw) / float(px) - 1.0) * 100.0)
            elif not _finite(lu_raw) and _finite(px) and float(px) > 0:
                lu_raw = round(float(px) * (1.0 + dist_f / 100.0), 2)

            if score_f >= min_score and dist_f <= max_dist:
                stage = "strike"
            elif pre_on and score_f >= pre_score and max_dist < dist_f <= pre_dist:
                stage = "prewarn"
            else:
                continue

            lu_px, trig_px, sug_shares, est_amt = _estimate_cond_order(code, px, lu_raw, cfg, eq_val, cash_val)
            re_seal = bool(a.get("re_seal"))

            prev = by_code.get(code)
            rank_cur = (1 if stage == "strike" else 0, score_f, str(a.get("quote_asof") or ""))
            rank_prev = (1 if prev["stage"] == "strike" else 0, float(prev["score"]), str(prev.get("quote_asof") or "")) if prev else None
            if prev is None or rank_cur > rank_prev:
                by_code[code] = {
                    "code": code,
                    "name": name,
                    "tag": tag,
                    "stage": stage,
                    "score": round(score_f, 1),
                    "dist_limit": round(dist_f, 2),
                    "price": px,
                    "pctChg": pct,
                    "amount_yi": amt_yi,
                    "re_seal": re_seal,
                    "limit_up": lu_px,
                    "trigger_price": trig_px,
                    "suggested_shares": sug_shares,
                    "est_amount": est_amt,
                    "abr": a.get("abr"),
                    "sector": "",
                    "sector_limit_ups": 0,
                    "summary": "",
                    "time": a.get("time") or "",
                    "quote_asof": a.get("quote_asof") or "",
                }

        if not by_code:
            return []

        # 本地匹配同行业当日已封板数量（零网络请求），辅助识别主线板块助攻与孤狼拉升
        try:
            ind_map = db.stock_profile_industries_map(list(by_code.keys()) + list(limit_up_codes))
        except Exception:
            ind_map = {}
        lu_by_sector = {}
        for luc in limit_up_codes:
            for sec in (ind_map.get(luc) or [])[:2]:
                lu_by_sector.setdefault(sec, set()).add(luc)

        req_assist = bool(cfg.get("require_sector_assist", False))
        out = []
        for item in by_code.values():
            inds = ind_map.get(item["code"]) or []
            sector = inds[0] if inds else ""
            assist_cnt = 0
            if inds:
                assist_peers = set()
                for sec in inds[:2]:
                    assist_peers |= (lu_by_sector.get(sec, set()) - {item["code"]})
                assist_cnt = len(assist_peers)
            item["sector"] = sector
            item["sector_limit_ups"] = assist_cnt
            if req_assist and assist_cnt < 1:
                continue
            parts = [f"距涨停 {item['dist_limit']:.1f}%"]
            if item["amount_yi"] is not None:
                parts.append(f"额 {item['amount_yi']:.2f}亿")
            if item["abr"] is not None:
                parts.append(f"主买 {item['abr']}%")
            if assist_cnt > 0:
                parts.append(f"板块助攻×{assist_cnt}" + (f"({sector})" if sector else ""))
            elif sector:
                parts.append(f"{sector}·独狼")
            if item["re_seal"]:
                parts.append("炸板回封")
            item["summary"] = " · ".join(parts)
            out.append(item)

        out.sort(key=lambda x: (0 if x["stage"] == "strike" else 1, 0 if x["re_seal"] else 1, -x["score"], x["dist_limit"], x["code"]))
        return out[:24]

    def _tail_candidates(self, cfg, *, refresh=False):
        if not refresh and self._cached_tail_candidates:
            return list(self._cached_tail_candidates)
        sel_cfg = {
            **pt.DEFAULT_CONFIG,
            "strategies": list(cfg.get("strategies") or pt.DEFAULT_STRATEGIES),
            "min_score": int(cfg.get("min_score", 55)),
            "min_amount_yi": float(cfg.get("min_amount_yi", 1.0)),
            "use_drawing_filter": bool(cfg.get("use_drawing_filter", True)),
            "exclude_st": bool(cfg.get("exclude_st", True)),
            "exclude_gem_star": bool(cfg.get("exclude_gem_star", False)),
            "stop_loss_pct": float(cfg.get("stop_loss_pct", 5.0)),
        }
        try:
            res = pt.select_good_stocks(cfg=sel_cfg, live=True, top_n=12)
        except Exception:
            return list(self._cached_tail_candidates)
        items = []
        for it in (res.get("items") or []):
            if float(it.get("score") or 0) < float(cfg.get("min_score", 55)):
                continue
            items.append({
                "code": it["code"],
                "name": it["name"],
                "tag": it.get("strategy_main") or "尾盘精选",
                "score": round(float(it.get("score") or 0), 1),
                "price": it.get("price"),
                "pctChg": it.get("pctChg"),
                "summary": it.get("draw_note") or it.get("reason") or "",
                "time": str(it.get("quote_ts") or "")[-6:],
                "quote_asof": str(it.get("quote_ts") or ""),
            })
        self._cached_tail_candidates = items
        return list(items)

    def _leader_candidates(self, cfg, *, refresh=False):
        """直连「主线龙头」实盘核验结果，汇总核心龙头 / 容量中军 / 趋势大票中军三类候选。"""
        if not refresh and self._cached_leader_candidates:
            return list(self._cached_leader_candidates)
        try:
            data = sync.fetch_market_leaders(days=5, force=refresh) or {}
        except Exception:
            return list(self._cached_leader_candidates)
        sent = data.get("sentiment") if isinstance(data.get("sentiment"), dict) else {}
        self._last_leader_sentiment = dict(sent)
        phase = str(sent.get("phase") or "样本待核验")
        use_core = bool(cfg.get("use_core_leaders", True))
        use_cap = bool(cfg.get("use_capacity_leaders", True))
        use_trend = bool(cfg.get("use_trend_midcaps", True))
        only_main = bool(cfg.get("only_mainline_trend", False))
        ex_st = bool(cfg.get("exclude_st", True))
        ex_gs = bool(cfg.get("exclude_gem_star", False))
        items_by_code = {str(r.get("code") or ""): r for r in (data.get("items") or []) if r.get("code")}

        by_code = {}

        def _put(item):
            code = str(item.get("code") or "")
            if not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
                return
            name = str(item.get("name") or code)
            if ex_st and ("ST" in name.upper() or "退" in name):
                return
            if ex_gs and _is_gem_star(code):
                return
            row = items_by_code.get(code)
            if row:
                if not _finite(item.get("price")) and _finite(row.get("live_price")):
                    item["price"] = round(float(row["live_price"]), 2)
                if not _finite(item.get("pctChg")) and _finite(row.get("live_pct")):
                    item["pctChg"] = round(float(row["live_pct"]), 2)
                if item.get("amt_yi") is None and _finite(row.get("amt_yi")):
                    item["amt_yi"] = round(float(row["amt_yi"]), 2)
            prev = by_code.get(code)
            if prev is None or float(item["score"]) > float(prev["score"]):
                by_code[code] = item

        # 1. 核心龙头（空间龙 / 换手龙 / 主线题材领涨）
        if use_core:
            for grp in (data.get("role_groups") or []):
                gkey = grp.get("key")
                if gkey not in ("height", "exchange"):
                    continue
                gtitle = "空间龙" if gkey == "height" else "换手龙"
                for c in (grp.get("candidates") or []):
                    lbc = int(c.get("current_lbc") or c.get("lbc") or 0)
                    sc = round(min(99.0, 88.0 + min(10.0, lbc * 2.0) + (2.0 if gkey == "height" else 0.0)), 1)
                    sec = str(c.get("theme") or c.get("sector") or "")
                    amt = c.get("amt_yi")
                    turn = c.get("turn")
                    parts = [f"{lbc}连板" if lbc >= 2 else "龙头观察"]
                    if sec:
                        parts.append(sec)
                    if _finite(amt):
                        parts.append(f"额 {float(amt):.2f}亿")
                    if _finite(turn):
                        parts.append(f"换手 {float(turn):.1f}%")
                    _put({
                        "code": c.get("code"), "name": c.get("name") or c.get("code"),
                        "tag": gtitle, "bucket": "core", "score": sc,
                        "price": c.get("live_price") if _finite(c.get("live_price")) else c.get("price"),
                        "pctChg": c.get("live_pct") if _finite(c.get("live_pct")) else c.get("pctChg"),
                        "lbc": lbc, "amt_yi": round(float(amt), 2) if _finite(amt) else None,
                        "sector": sec, "mainline_match": sec, "phase": phase,
                        "summary": " · ".join(parts),
                        "quote_asof": str(c.get("quote_asof") or ""),
                    })
            for tl in (data.get("theme_leaders") or []):
                lbc = int(tl.get("current_lbc") or 0)
                if lbc < 2:
                    continue
                sec = str(tl.get("theme") or tl.get("sector") or "")
                sc = round(min(96.0, 86.0 + min(8.0, lbc * 2.0)), 1)
                _put({
                    "code": tl.get("code"), "name": tl.get("name") or tl.get("code"),
                    "tag": "题材领涨", "bucket": "core", "score": sc,
                    "price": tl.get("price"), "pctChg": tl.get("pctChg"),
                    "lbc": lbc, "amt_yi": None, "sector": sec, "mainline_match": sec, "phase": phase,
                    "summary": f"{lbc}连板 · {sec} · 同题材封板{tl.get('same_theme_sealed') or '--'}只",
                    "quote_asof": str(tl.get("quote_asof") or ""),
                })

        # 2. 容量中军（涨停中军龙 / 主线大成交核心）
        if use_cap:
            for grp in (data.get("role_groups") or []):
                if grp.get("key") != "capacity":
                    continue
                for c in (grp.get("candidates") or []):
                    amt = float(c.get("amt_yi") or 0.0)
                    sc = round(min(95.0, 82.0 + min(10.0, amt / 5.0)), 1)
                    sec = str(c.get("theme") or c.get("sector") or "")
                    _put({
                        "code": c.get("code"), "name": c.get("name") or c.get("code"),
                        "tag": "容量中军", "bucket": "capacity", "score": sc,
                        "price": c.get("live_price") if _finite(c.get("live_price")) else c.get("price"),
                        "pctChg": c.get("live_pct") if _finite(c.get("live_pct")) else c.get("pctChg"),
                        "lbc": int(c.get("current_lbc") or 0),
                        "amt_yi": round(amt, 2) if amt > 0 else None,
                        "sector": sec, "mainline_match": sec, "phase": phase,
                        "summary": f"容量核心 · {sec or '主线'} · 额 {amt:.1f}亿",
                        "quote_asof": str(c.get("quote_asof") or ""),
                    })

        # 3. 趋势大票中军（未封板压舱石：市值≥100亿、成交≥20亿、涨幅≥3%、站稳MA5）
        if use_trend:
            for m in (data.get("trend_midcaps") or []):
                mm = str(m.get("mainline_match") or "")
                if only_main and not mm:
                    continue
                amt = float(m.get("amt_yi") or 0.0)
                cap = float(m.get("cap_yi") or 0.0)
                turn = m.get("turn")
                sc = round(min(95.0, (85.0 if mm else 76.0) + min(8.0, amt / 10.0)), 1)
                sec = str(m.get("sector") or "")
                parts = [f"主线共振·{mm}" if mm else (sec or "全市场趋势")]
                if amt > 0:
                    parts.append(f"额 {amt:.1f}亿")
                if cap > 0:
                    parts.append(f"市值 {cap:.0f}亿")
                if _finite(turn):
                    parts.append(f"换手 {float(turn):.1f}%")
                _put({
                    "code": m.get("code"), "name": m.get("name") or m.get("code"),
                    "tag": "主线趋势中军" if mm else "趋势大票中军",
                    "bucket": "trend", "score": sc,
                    "price": m.get("price"), "pctChg": m.get("pctChg"),
                    "lbc": 0, "amt_yi": round(amt, 2) if amt > 0 else None,
                    "cap_yi": round(cap, 1) if cap > 0 else None,
                    "sector": sec, "mainline_match": mm, "phase": phase,
                    "summary": " · ".join(parts),
                    "quote_asof": str(m.get("quote_asof") or ""),
                })

        out = list(by_code.values())
        out.sort(key=lambda x: (-x["score"], 0 if x["mainline_match"] else 1, -(x.get("amt_yi") or 0.0), x["code"]))
        self._cached_leader_candidates = out[:20]
        return list(self._cached_leader_candidates)

    def refresh_candidates(self):
        cfg = get_config(self.desk_id)
        if self.desk_id == "board":
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"])
            positions = db.desk_positions_load(self.desk_id)
            return self._board_candidates(cfg, acct=acct, remaining=[(p, p["cost_price"]) for p in positions])
        if self.desk_id == "leader":
            return self._leader_candidates(cfg, refresh=True)
        return self._tail_candidates(cfg, refresh=True)

    def _buy_one(self, code, name, score, strategy, reason, cfg, acct, remaining, quotes):
        now_dt = _now_cn()
        q = quotes.get(code)
        err = pt._execution_quote_error(q, now_dt)
        if err:
            return False, err, None
        qname = str(q.get("name") or name or code)
        if cfg.get("exclude_st", True) and (q.get("is_st") is not False or "ST" in qname.upper() or "退" in qname):
            return False, "当前设置排除 ST / 退市整理标的", None
        if cfg.get("exclude_gem_star", False) and _is_gem_star(code):
            return False, "当前设置排除创业板/科创板", None
        if self.desk_id == "board" and cfg.get("skip_one_word", True) and is_one_word_board(q):
            return False, "开盘一字板或卖盘为 0 封死，实盘难以排入，已跳过", None
        if self.desk_id in ("tail", "leader") and pt.is_limit_up(
            code, qname, q.get("pctChg"), price=q.get("price"),
            limit_up_px=q.get("limit_up"), trade_date=q.get("date"),
            no_price_limit=q.get("no_price_limit"), prev_close=q.get("prev_close"),
        ):
            return False, "标的已封死涨停，实盘难以买入，已跳过", None
        if self.desk_id == "leader":
            pct_now = q.get("pctChg")
            if _finite(pct_now):
                if float(pct_now) < float(cfg["min_buy_pct"]) or float(pct_now) > float(cfg["max_buy_pct"]):
                    return False, f"当日涨跌 {float(pct_now):+.2f}% 不在安全承接区间（{cfg['min_buy_pct']:g}% ~ {cfg['max_buy_pct']:g}%）", None
            if cfg.get("require_vwap_above", True):
                amt_q, vol_q = q.get("amount"), q.get("volume")
                if _finite(amt_q) and _finite(vol_q) and float(amt_q) > 0 and float(vol_q) > 0:
                    vwap = float(amt_q) / float(vol_q)
                    ld_q, lu_q = q.get("limit_down"), q.get("limit_up")
                    if (_finite(ld_q) and _finite(lu_q) and float(ld_q) <= vwap <= float(lu_q)
                            and float(q["price"]) < vwap * 0.998):
                        return False, f"现价 {float(q['price']):.2f} 低于分时均价 {vwap:.2f}，等待承接站稳", None
        with db.connect(timeout=15) as conn:
            if conn.execute(
                "SELECT 1 FROM desk_trades WHERE desk_id=? AND code=? AND trade_date=? AND action='SELL' LIMIT 1",
                (self.desk_id, code, q["date"]),
            ).fetchone():
                return False, "该股今日在当前独立账户已卖出，次日再评估", None
        sized = _size_desk_buy(
            code, q["price"], cfg, acct["cash"], remaining, q.get("limit_up"), q.get("limit_down"),
            best_ask=q.get("best_ask"),
        )
        if not sized["allowed"]:
            return False, sized["reason"], None
        exec_px, shares, amt, fee = sized["entry_price"], sized["shares"], sized["amount"], sized["fee"]
        new_cash = round(acct["cash"] - amt - fee, 2)
        pos = {
            "code": code, "name": qname, "shares": shares, "cost_price": exec_px,
            "buy_fee": fee, "buy_date": q["date"], "buy_strategy": strategy, "buy_reason": reason,
            "stop_loss": sized["stop_loss"], "high_water": exec_px, "score": score,
        }
        trade = {
            "trade_date": q["date"], "trade_time": now_dt.strftime("%H:%M:%S"),
            "code": code, "name": qname, "price": exec_px, "shares": shares,
            "amount": amt, "fee": fee, "strategy": strategy, "reason": reason,
        }
        db.desk_execute_buy(self.desk_id, pos, trade, new_cash)
        acct["cash"] = new_cash
        remaining.append((pos, q["price"]))
        return True, f"买入 {qname} {shares}股 @ {exec_px:.2f}（{reason}）", pos

    def manual_buy(self, code, name="", score=None, strategy="", reason=""):
        with self._lock:
            cfg = get_config(self.desk_id)
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"])
            positions = db.desk_positions_load(self.desk_id)
            if len(positions) >= int(cfg["max_positions"]):
                return False, f"{self.label}已达最大持仓上限（{cfg['max_positions']} 只）"
            if any(p["code"] == code for p in positions):
                return False, f"{self.label}已持有 {code}"
            all_codes = [p["code"] for p in positions] + [code]
            quotes = self._latest_prices_for(all_codes, live=True)
            remaining = [(p, (quotes.get(p["code"]) or {}).get("price") or p["cost_price"]) for p in positions]
            strat = strategy or (
                "冲板扫货" if self.desk_id == "board"
                else ("龙头主线" if self.desk_id == "leader" else "爱坤战法")
            )
            rsn = reason or (f"手动模拟{self.label}买入")
            ok, msg, pos = self._buy_one(code, name, score, strat, rsn, cfg, acct, remaining, quotes)
            if ok:
                self._record_equity(acct, remaining, quotes)
                self._dispatch_notify(
                    f"【KLineRadar · {self.label}】买入 {pos['name']}",
                    msg,
                    code=pos["code"],
                    name=pos["name"],
                    lines=[
                        f"买入价：{pos['cost_price']:.2f} 元 × {pos['shares']} 股（约 ¥{pos['shares'] * pos['cost_price']:,.0f}）",
                        f"止损参考：{pos['stop_loss']:.2f} 元 · 依据：{rsn}",
                    ],
                )
            return ok, msg

    def manual_sell(self, code, reason="手动一键卖出"):
        with self._lock:
            cfg = get_config(self.desk_id)
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"])
            positions = db.desk_positions_load(self.desk_id)
            pos = next((p for p in positions if p["code"] == code), None)
            if not pos:
                return False, f"{self.label}未持有 {code}"
            quotes = self._latest_prices_for([p["code"] for p in positions], live=True)
            q = quotes.get(code)
            now_dt = _now_cn()
            err = pt._execution_quote_error(q, now_dt)
            if err:
                return False, err
            if pos["buy_date"] >= q["date"]:
                return False, f"T+1 限制：{pos['name']} 为今日买入，下一交易日方可卖出"
            if pt.is_limit_down(code, pos["name"], q["pctChg"], price=q["price"],
                                limit_down_px=q.get("limit_down"), trade_date=q.get("date"),
                                no_price_limit=q.get("no_price_limit")):
                return False, f"{pos['name']} 跌停封死，无法卖出"
            exec_px = max(pt._slippage_price(q["price"], -float(cfg["slippage_bps"])), q["limit_down"])
            amt = round(pos["shares"] * exec_px, 2)
            fee = pt.calc_sell_fee(amt, cfg)
            cost_total = round(pos["shares"] * pos["cost_price"] + pos["buy_fee"], 2)
            pnl = round(amt - fee - cost_total, 2)
            pnl_pct = round((pnl / cost_total) * 100.0, 2) if cost_total > 0 else 0.0
            new_cash = round(acct["cash"] + amt - fee, 2)
            trade = {
                "trade_date": q["date"], "trade_time": now_dt.strftime("%H:%M:%S"),
                "code": code, "name": pos["name"], "price": exec_px, "shares": pos["shares"],
                "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                "strategy": pos.get("buy_strategy") or self.label, "reason": reason,
            }
            db.desk_execute_sell(self.desk_id, code, trade, new_cash)
            acct["cash"] = new_cash
            remaining = [(p, (quotes.get(p["code"]) or {}).get("price") or p["cost_price"]) for p in positions if p["code"] != code]
            self._record_equity(acct, remaining, quotes)
            msg = f"卖出 {pos['name']} {pos['shares']}股 @ {exec_px:.2f}（净盈亏 {pnl:+.2f}元 / {pnl_pct:+.2f}%）"
            self._dispatch_notify(
                f"【KLineRadar · {self.label}】卖出 {pos['name']}",
                msg,
                code=code,
                name=pos["name"],
                lines=[
                    f"卖出价：{exec_px:.2f} 元 × {pos['shares']} 股",
                    f"净盈亏：{pnl:+.2f} 元（{pnl_pct:+.2f}%）· 原因：{reason}",
                ],
            )
            return True, msg

    def _record_equity(self, acct, remaining, quotes):
        now_dt = _now_cn()
        today_s = now_dt.date().isoformat()
        mv = 0.0
        for p, px in remaining:
            q = quotes.get(p["code"])
            use_px = q["price"] if (q and _finite(q.get("price")) and q["price"] > 0) else px
            mv += p["shares"] * use_px
        tot = round(acct["cash"] + mv, 2)
        ret = round((tot / acct["initial_cash"] - 1.0) * 100.0, 2) if acct["initial_cash"] > 0 else 0.0
        db.desk_equity_upsert(self.desk_id, today_s, acct["cash"], mv, tot, ret, len(remaining))

    def run_cycle(self, manual=False):
        with self._lock:
            cfg = get_config(self.desk_id)
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"])
            positions = db.desk_positions_load(self.desk_id)
            now_dt = _now_cn()
            hm = now_dt.strftime("%H:%M")
            actions = []
            sess_err = pt._paper_session_error(now_dt)
            if sess_err:
                self._last_run_at = now_dt.strftime("%H:%M:%S")
                self._last_run_msg = sess_err
                return {"actions": [sess_err], "message": sess_err, "updated_at": self._last_run_at}

            in_buy_win = manual or (cfg["buy_start_time"] <= hm < cfg["buy_end_time"])
            now_mono = time.monotonic()
            if self.desk_id == "board":
                candidates = self._board_candidates(cfg, acct=acct, remaining=[(p, p["cost_price"]) for p in positions])
            elif self.desk_id == "leader":
                if in_buy_win and (manual or now_mono - self._last_leader_scan_at >= 60.0):
                    self._last_leader_scan_at = now_mono
                    candidates = self._leader_candidates(cfg, refresh=manual)
                else:
                    candidates = list(self._cached_leader_candidates) if in_buy_win else []
            elif in_buy_win and (manual or now_mono - self._last_tail_scan_at >= 60.0):
                self._last_tail_scan_at = now_mono
                candidates = self._tail_candidates(cfg, refresh=True)
            else:
                candidates = list(self._cached_tail_candidates) if in_buy_win else []
            strike_cands = [c for c in candidates if c.get("stage", "strike") == "strike"]
            prewarn_cands = [c for c in candidates if c.get("stage") == "prewarn"]
            if self.desk_id == "leader" and in_buy_win:
                phase = str((self._last_leader_sentiment or {}).get("phase") or "")
                if cfg.get("pause_on_ice_phase", True) and phase == "冰点防御":
                    if strike_cands:
                        actions.append("市场情绪处于「冰点防御」，龙头主线仓暂停新开仓防核按钮")
                    strike_cands = []
                elif cfg.get("trend_only_on_divergence", True) and phase == "分歧加剧":
                    before_n = len(strike_cands)
                    strike_cands = [c for c in strike_cands if c.get("bucket") == "trend"]
                    if before_n and not strike_cands:
                        actions.append("市场情绪「分歧加剧」，已跳过非趋势中军标的")
            all_codes = list({p["code"] for p in positions} | {c["code"] for c in strike_cands})
            quotes = self._latest_prices_for(all_codes, live=True) if all_codes else {}
            ma5_by_code = _ma5_map([p["code"] for p in positions], now_dt.date().isoformat()) if (self.desk_id == "leader" and positions and cfg.get("ma5_exit_enabled", True)) else {}

            # 1. 次日持仓退出检查
            remaining = []
            hw_updates = []
            for p in positions:
                q = quotes.get(p["code"])
                cur_px = q["price"] if q and _finite(q.get("price")) and q["price"] > 0 else p["cost_price"]
                err = pt._execution_quote_error(q, now_dt)
                if err:
                    remaining.append((p, cur_px))
                    actions.append(f"跳过{p['name']}：{err}")
                    continue
                if p["buy_date"] >= q["date"]:
                    remaining.append((p, cur_px))
                    continue
                # 仅从 T+1 可卖日起更新冲高高点，避免买入当日涨停/拉高导致次日开盘误触发回撤止盈
                new_hw = max(p["high_water"], cur_px)
                if new_hw > p["high_water"]:
                    hw_updates.append((new_hw, p["code"]))
                    p["high_water"] = new_hw
                at_lu = pt.is_limit_up(
                    p["code"], p["name"], q["pctChg"], price=cur_px,
                    limit_up_px=q.get("limit_up"), trade_date=q.get("date"),
                    no_price_limit=q.get("no_price_limit"), prev_close=q.get("prev_close"),
                )
                if self.desk_id in ("board", "leader") and at_lu:
                    remaining.append((p, cur_px))
                    actions.append(f"连板格局 {p['name']}（涨停继续持有）")
                    continue
                sell_reason = ""
                if p["stop_loss"] and cur_px <= p["stop_loss"]:
                    sell_reason = f"触发止损位 {p['stop_loss']:.2f}"
                else:
                    act_px = pt._pct_price(p["cost_price"], cfg["profit_activate_pct"])
                    trail_px = pt._pct_price(p["high_water"], -cfg["profit_drawdown_pct"])
                    if p["high_water"] >= act_px and cur_px <= trail_px:
                        sell_reason = f"冲高回落止盈（高点 {p['high_water']:.2f} 回撤 {cfg['profit_drawdown_pct']:g}%）"
                    elif self.desk_id == "leader":
                        ma5 = ma5_by_code.get(p["code"])
                        held_days = pt._count_trade_days_between(p["buy_date"], q["date"], current_session=True)
                        if cfg.get("ma5_exit_enabled", True) and ma5 and hm >= "14:30" and cur_px < ma5 * 0.995:
                            sell_reason = f"尾盘确认跌破5日线(MA5 {ma5:.2f})离场"
                        elif int(cfg.get("max_hold_days") or 0) > 0 and held_days >= int(cfg["max_hold_days"]):
                            sell_reason = f"持仓满 {cfg['max_hold_days']} 个交易日轮动离场"
                    elif hm >= cfg["exit_time"] and not (self.desk_id == "board" and at_lu):
                        sell_reason = (
                            f"次日未连板 · {cfg['exit_time']} 尾盘兑现"
                            if self.desk_id == "board"
                            else f"次日到点退出（{cfg['exit_time']}）"
                        )
                if sell_reason and pt.is_limit_down(
                    p["code"], p["name"], q["pctChg"], price=cur_px,
                    limit_down_px=q.get("limit_down"), trade_date=q.get("date"),
                    no_price_limit=q.get("no_price_limit"),
                ):
                    sell_reason = ""
                    actions.append(f"{p['name']} 跌停封死卖不出，顺延次日")
                if sell_reason:
                    exec_px = max(pt._slippage_price(cur_px, -float(cfg["slippage_bps"])), q["limit_down"])
                    amt = round(p["shares"] * exec_px, 2)
                    fee = pt.calc_sell_fee(amt, cfg)
                    cost_total = round(p["shares"] * p["cost_price"] + p["buy_fee"], 2)
                    pnl = round(amt - fee - cost_total, 2)
                    pnl_pct = round((pnl / cost_total) * 100.0, 2) if cost_total > 0 else 0.0
                    new_cash = round(acct["cash"] + amt - fee, 2)
                    trade = {
                        "trade_date": q["date"], "trade_time": now_dt.strftime("%H:%M:%S"),
                        "code": p["code"], "name": p["name"], "price": exec_px, "shares": p["shares"],
                        "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                        "strategy": p.get("buy_strategy") or self.label, "reason": sell_reason,
                    }
                    db.desk_execute_sell(self.desk_id, p["code"], trade, new_cash)
                    acct["cash"] = new_cash
                    msg_s = f"卖出 {p['name']} @ {exec_px:.2f}（{sell_reason}，{pnl:+.2f}元）"
                    actions.append(msg_s)
                    self._dispatch_notify(
                        f"【KLineRadar · {self.label}】卖出 {p['name']}",
                        msg_s,
                        code=p["code"],
                        name=p["name"],
                        lines=[
                            f"卖出价：{exec_px:.2f} 元 × {p['shares']} 股",
                            f"净盈亏：{pnl:+.2f} 元（{pnl_pct:+.2f}%）· 原因：{sell_reason}",
                        ],
                    )
                else:
                    remaining.append((p, cur_px))
            if hw_updates:
                db.desk_update_high_waters(self.desk_id, hw_updates)

            # 2. 提前冲板预警推送（距板 2%~4% 推券商条件单参考卡片，不虚拟成交，同股同日仅推一次）
            today_s = now_dt.date().isoformat()
            held = {p["code"] for p, _ in remaining}
            if self.desk_id == "board" and in_buy_win and cfg.get("prewarn_enabled", True) and prewarn_cands:
                # 清理昨日预警去重表
                self._prewarn_sent = {k: v for k, v in self._prewarn_sent.items() if v == today_s}
                for cand in prewarn_cands:
                    code_c = cand["code"]
                    if code_c in held or self._prewarn_sent.get(code_c) == today_s:
                        continue
                    self._prewarn_sent[code_c] = today_s
                    digits = code_c.split(".")[-1]
                    lu_px, trig_px, sug_shares, est_amt = _estimate_cond_order(
                        code_c, cand.get("price"), cand.get("limit_up"), cfg,
                        acct["cash"] + sum(p["shares"] * px for p, px in remaining), acct["cash"],
                    )
                    cond_line = (
                        f"建议浮动委托：现价 ≥ {trig_px:.2f} 元随盘口浮动买入 {sug_shares} 股（封顶涨停价 {lu_px:.2f} 元，约 ¥{est_amt:,.0f}）"
                        if (lu_px and trig_px and sug_shares > 0)
                        else (f"参考涨停上限：{lu_px:.2f} 元（当前可用资金不足一手，仅作盯盘参考）" if lu_px else "请核对实时盘口浮动挂单")
                    )
                    assist_txt = (
                        f"板块助攻 ×{cand['sector_limit_ups']}（{cand['sector'] or '同行业'}）"
                        if cand.get("sector_limit_ups", 0) > 0
                        else f"独狼无板块助攻（{cand.get('sector') or '行业未核验'}）· 谨慎筛选"
                    )
                    amt_txt = f"{cand['amount_yi']:.2f} 亿" if cand.get("amount_yi") is not None else "--"
                    reseal_txt = " · 【炸板回封】" if cand.get("re_seal") else ""
                    self._dispatch_notify(
                        f"【打板提前预警 · 备条件单】{cand['name']} {digits}（冲板{cand['score']:g}分）",
                        cond_line,
                        code=code_c,
                        name=cand["name"],
                        lines=[
                            f"现价 {cand.get('price', 0):.2f} 元（{cand.get('pctChg', 0):+.2f}%）· 距涨停 {cand['dist_limit']:.1f}% · 冲板指数 {cand['score']:g}/99{reseal_txt}",
                            cond_line,
                            f"质量核验：日成交额 {amt_txt} · {assist_txt}",
                            "操作纪律：挂条件单等摸板自动触发，未封板不成交，严禁现价追高！",
                        ],
                    )
                    actions.append(f"提前预警 {cand['name']}（距板{cand['dist_limit']:.1f}%，已推条件单卡片）")

            # 3. 买入窗口内扫描建仓（仅对 strike 扫板区执行模拟建仓）
            slots_free = max(0, int(cfg["max_positions"]) - len(remaining))
            if slots_free > 0 and in_buy_win:
                for cand in strike_cands:
                    if slots_free <= 0:
                        break
                    if cand["code"] in held:
                        continue
                    assist_note = f" · 助攻×{cand['sector_limit_ups']}" if cand.get("sector_limit_ups", 0) > 0 else ""
                    reseal_note = " · 回封" if cand.get("re_seal") else ""
                    q_live = quotes.get(cand["code"]) or {}
                    live_dist = cand.get("dist_limit", 0.0)
                    if self.desk_id == "board" and _finite(q_live.get("limit_up")) and _finite(q_live.get("price")) and float(q_live["price"]) > 0:
                        live_dist = max(0.0, (float(q_live["limit_up"]) / float(q_live["price"]) - 1.0) * 100.0)
                        if live_dist > float(cfg["max_dist_limit_pct"]):
                            actions.append(f"跳过{cand['name']}：实时回落至距涨停 {live_dist:.1f}%，已超出扫板区间")
                            continue
                    board_pos_txt = "板上实时买入" if live_dist <= 0.05 else f"浮动买入·距涨停{live_dist:.1f}%"
                    reason = (
                        f"{cand['tag']}{reseal_note} · 冲板指数{cand['score']:g} · {board_pos_txt}{assist_note}"
                        if self.desk_id == "board"
                        else (
                            f"{cand['tag']} · {cand.get('summary') or '主线龙头信号'}"
                            if self.desk_id == "leader"
                            else f"爱坤尾盘 · {cand['tag']} · 评分{cand['score']:g}"
                        )
                    )
                    ok, msg, pos = self._buy_one(
                        cand["code"], cand["name"], cand["score"], cand["tag"], reason, cfg, acct, remaining, quotes
                    )
                    if ok:
                        held.add(cand["code"])
                        slots_free -= 1
                        actions.append(msg)
                        self._dispatch_notify(
                            f"【KLineRadar · {self.label}】买入 {pos['name']}",
                            msg,
                            code=pos["code"],
                            name=pos["name"],
                            lines=[
                                f"买入价：{pos['cost_price']:.2f} 元 × {pos['shares']} 股（约 ¥{pos['shares'] * pos['cost_price']:,.0f}）",
                                f"止损参考：{pos['stop_loss']:.2f} 元 · 依据：{reason}",
                            ],
                        )
                    else:
                        actions.append(f"跳过{cand['name']}：{msg}")

            traded = any(a.startswith(("买入 ", "卖出 ")) for a in actions)
            if manual or traded or (time.monotonic() - self._last_eq_persist_at >= 60.0):
                self._record_equity(acct, remaining, quotes)
                self._last_eq_persist_at = time.monotonic()
            done_at = _now_cn().strftime("%H:%M:%S")
            done_msg = "；".join(actions) if actions else f"{self.label}巡检完成，当前无新触发信号"
            self._last_run_at, self._last_run_msg = done_at, done_msg
            return {"actions": actions, "message": done_msg, "updated_at": done_at}

    def _loop(self):
        while not self._stop.is_set():
            interval = 30.0
            t_start = time.monotonic()
            try:
                cfg = get_config(self.desk_id)
                if cfg.get("enabled"):
                    now_dt = _now_cn()
                    if not pt._paper_session_error(now_dt):
                        has_pos = bool(db.desk_positions_load(self.desk_id))
                        interval = 2.0 if has_pos else (5.0 if self.desk_id == "board" else 15.0)
                        self.run_cycle(manual=False)
            except Exception as exc:
                self._last_run_msg = f"{self.label}巡检异常：{exc}"
                logging.exception("%s 自动巡检失败", self.label)
            wait_sec = max(0.2, interval - (time.monotonic() - t_start))
            self._wake.wait(timeout=wait_sec)
            self._wake.clear()

    def get_state(self, with_live_quotes=True):
        cfg = get_config(self.desk_id)
        with db.connect(timeout=15) as conn:
            conn.execute("BEGIN")
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"], connection=conn)
            positions = db.desk_positions_load(self.desk_id, connection=conn)
            all_trades = db.desk_trades_load(self.desk_id, limit=None, connection=conn)
            equity = db.desk_equity_load(self.desk_id, limit=180, connection=conn)
        trades = all_trades[:200]
        codes = [p["code"] for p in positions]
        quotes = self._latest_prices_for(codes, live=with_live_quotes) if codes else {}
        now_dt = _now_cn()
        today_s = now_dt.date().isoformat()
        mv_total = 0.0
        unreal_total = 0.0
        enriched = []
        for p in positions:
            q = quotes.get(p["code"])
            cur_px = q["price"] if (q and _finite(q.get("price")) and q["price"] > 0) else p["cost_price"]
            mv = round(p["shares"] * cur_px, 2)
            cost_val = round(p["shares"] * p["cost_price"] + p["buy_fee"], 2)
            upnl = round(mv - cost_val, 2)
            upct = round((upnl / cost_val) * 100.0, 2) if cost_val > 0 else 0.0
            mv_total += mv
            unreal_total += upnl
            at_lu = bool(q and pt.is_limit_up(
                p["code"], p["name"], q.get("pctChg"), price=cur_px,
                limit_up_px=q.get("limit_up"), trade_date=q.get("date"),
                no_price_limit=q.get("no_price_limit"), prev_close=q.get("prev_close"),
            ))
            enriched.append({
                **p,
                "current_price": round(cur_px, 2),
                "day_pct": round(float(q["pctChg"]), 2) if q and _finite(q.get("pctChg")) else None,
                "market_value": mv,
                "unrealized_pnl": upnl,
                "unrealized_pct": upct,
                "sellable": p["buy_date"] < today_s,
                "at_limit_up": at_lu,
            })
        tot_eq = round(acct["cash"] + mv_total, 2)
        ret_pct = round((tot_eq / acct["initial_cash"] - 1.0) * 100.0, 2) if acct["initial_cash"] > 0 else 0.0
        pos_pct = round((mv_total / tot_eq) * 100.0, 1) if tot_eq > 0 else 0.0
        tm = _desk_trade_metrics(all_trades, equity=equity, initial_cash=acct["initial_cash"])
        analysis = tm.pop("analysis")
        if self.desk_id == "board":
            cands = self._board_candidates(cfg, acct=acct, remaining=[(p, p["current_price"]) for p in enriched])
        elif self.desk_id == "leader":
            cands = self._leader_candidates(cfg, refresh=False) if (with_live_quotes and not self._cached_leader_candidates) else list(self._cached_leader_candidates)
        else:
            cands = list(self._cached_tail_candidates)
        return {
            "desk_id": self.desk_id,
            "label": self.label,
            "config": cfg,
            "all_strategies": list(engine.STRATEGIES) if self.desk_id == "tail" else [],
            "sentiment": dict(self._last_leader_sentiment) if self.desk_id == "leader" else None,
            "metrics": {
                "initial_cash": round(acct["initial_cash"], 2),
                "cash": round(acct["cash"], 2),
                "market_value": round(mv_total, 2),
                "total_equity": tot_eq,
                "total_return_pct": ret_pct,
                "unrealized_pnl": round(unreal_total, 2),
                "position_pct": pos_pct,
                "positions_count": len(enriched),
                **tm,
            },
            "analysis": analysis,
            "positions": enriched,
            "trades": trades,
            "equity": equity,
            "candidates": cands,
            "runtime": {
                "running": bool(cfg.get("enabled") and self._thread and self._thread.is_alive()),
                "service": resident.status(background=True),
                "last_run_at": self._last_run_at,
                "last_run_msg": self._last_run_msg,
                "radar_enabled": bool(getattr(sync.get_radar_singleton(), "_enabled", False)),
            },
        }


_DESK_MANAGERS = {}
_DESK_MGR_LOCK = threading.Lock()


def get_manager(desk_id="board"):
    if desk_id not in VALID_DESKS:
        raise ValueError(f"不支持的子交易台：{desk_id}")
    if desk_id not in _DESK_MANAGERS:
        with _DESK_MGR_LOCK:
            if desk_id not in _DESK_MANAGERS:
                _DESK_MANAGERS[desk_id] = IndependentDeskTrader(desk_id)
    return _DESK_MANAGERS[desk_id]
