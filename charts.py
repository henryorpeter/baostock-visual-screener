"""K 线多周期重采样、全套 14 项技术指标计算与行情数值格式化工具。"""
import numpy as np
import pandas as pd


MAIN_OVERLAYS = ("MA", "EMA", "BOLL", "BBI", "SAR", "KC", "九转")
SUB_INDICATORS = ("VOL", "MACD", "KDJ", "RSI", "WR", "CCI", "OBV", "ATR")
MINUTE_INTERVALS = ("1分", "5分", "15分", "30分", "60分", "120分")


def _sar_series(high, low, step=0.02, max_af=0.20):
    """标准 Wilder 抛物线转向指标 (Parabolic SAR)。"""
    h = high.to_numpy(dtype=np.float64)
    l = low.to_numpy(dtype=np.float64)
    n = len(h)
    if n < 2:
        return np.full(n, np.nan)
    sar = np.full(n, np.nan, dtype=np.float64)
    bull = h[1] >= h[0]
    af = step
    ep = h[0] if bull else l[0]
    sar[0] = l[0] if bull else h[0]
    for i in range(1, n):
        prev_sar = sar[i - 1]
        cur = prev_sar + af * (ep - prev_sar)
        if bull:
            cur = min(cur, l[i - 1], l[i - 2] if i >= 2 else l[i - 1])
            if l[i] < cur:
                bull = False
                cur = ep
                ep = l[i]
                af = step
            else:
                if h[i] > ep:
                    ep = h[i]
                    af = min(max_af, af + step)
        else:
            cur = max(cur, h[i - 1], h[i - 2] if i >= 2 else h[i - 1])
            if h[i] > cur:
                bull = True
                cur = ep
                ep = h[i]
                af = step
            else:
                if l[i] < ep:
                    ep = l[i]
                    af = min(max_af, af + step)
        sar[i] = cur
    return sar


def _kdj_series(high, low, close, n=9):
    """标准 A 股 / 交易所递推 KDJ (9, 3, 3)。"""
    low_n = low.rolling(n).min()
    high_n = high.rolling(n).max()
    rsv = (close - low_n) / (high_n - low_n).replace(0, float("nan")) * 100.0
    rsv = rsv.mask((high_n == low_n) & high_n.notna(), 50.0)
    k_vals, d_vals, j_vals = [], [], []
    k, d_v = 50.0, 50.0
    for val in rsv:
        if pd.isna(val):
            k_vals.append(float("nan"))
            d_vals.append(float("nan"))
            j_vals.append(float("nan"))
        else:
            k = (2.0 / 3.0) * k + (1.0 / 3.0) * float(val)
            d_v = (2.0 / 3.0) * d_v + (1.0 / 3.0) * k
            j = 3.0 * k - 2.0 * d_v
            k_vals.append(k)
            d_vals.append(d_v)
            j_vals.append(j)
    return k_vals, d_vals, j_vals


def _rsi_series(close, window):
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_g = gain.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()
    avg_l = loss.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()
    rs = avg_g / avg_l.replace(0, float("nan"))
    rsi = 100.0 - 100.0 / (1.0 + rs)
    rsi = rsi.where(~((avg_l == 0) & (avg_g > 0)), 100.0)
    rsi = rsi.where(~((avg_l == 0) & (avg_g == 0)), 50.0)
    return rsi


def _resample_kline(frame, interval, already_resampled=False, for_drawing=False):
    d = frame.copy()
    if not pd.api.types.is_datetime64_any_dtype(d["date"]):
        d["date"] = pd.to_datetime(d["date"])
    if not d["date"].is_monotonic_increasing:
        d = d.sort_values("date")
    d = d.dropna(subset=["open", "high", "low", "close"])
    volume = pd.to_numeric(d.volume, errors="coerce")
    d["volume"] = volume.where(np.isfinite(volume) & (volume >= 0))
    if already_resampled:
        period = None
    elif interval == "周线":
        period = d.date.dt.to_period("W-FRI")
    elif interval == "月线":
        period = d.date.dt.to_period("M")
    elif interval == "年K":
        period = d.date.dt.to_period("Y")
    else:
        period = None
    if period is not None:
        # 缺一日量则周期总量未知；不能用其余日期的部分成交量代替全周或全月。
        incomplete = d.volume.isna().groupby(period, sort=True).any().to_numpy()
        d = d.groupby(period, sort=True).agg(
            date=("date", "last"), open=("open", "first"), high=("high", "max"),
            low=("low", "min"), close=("close", "last"), volume=("volume", "sum"),
        ).reset_index(drop=True)
        d.loc[incomplete, "volume"] = np.nan
    if for_drawing:
        # Only these causal indicators are consumed by support/channel/Chan and volume analysis.
        close, volume = d.close, d.volume
        dif = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
        dea = dif.ewm(span=9, adjust=False).mean()
        prev = close.shift().to_numpy()
        high, low = d.high.to_numpy(), d.low.to_numpy()
        tr = pd.Series(np.fmax.reduce([high - low, np.abs(high - prev), np.abs(low - prev)]), index=d.index)
        obv = (np.sign(close.diff().fillna(0.0)) * volume).cumsum()
        return pd.DataFrame({
            **dict(d.items()), "dif": dif, "dea": dea, "macd_hist": (dif - dea) * 2,
            "atr14": tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean(),
            "vol_ma5": volume.rolling(5).mean(), "vol_ma10": volume.rolling(10).mean(),
            "obv": obv, "obv_ma30": obv.rolling(30).mean(),
        })
    # 主图均线 MA / EMA / BOLL / BBI / SAR / KC
    for window in (3, 5, 6, 10, 12, 20, 24, 30):
        d[f"ma{window}"] = d.close.rolling(window).mean()
    for span in (12, 20, 26, 60):
        d[f"ema{span}"] = d.close.ewm(span=span, adjust=False).mean()
    boll_mid = d["ma20"]
    boll_std = d.close.rolling(20).std(ddof=0)
    d["boll_mid"] = boll_mid
    d["boll_up"] = boll_mid + 2.0 * boll_std
    d["boll_dn"] = boll_mid - 2.0 * boll_std
    d["bbi"] = (d["ma3"] + d["ma6"] + d["ma12"] + d["ma24"]) / 4.0
    d["sar"] = _sar_series(d.high, d.low)
    prev_c = d.close.shift(1)
    tr = pd.concat([(d.high - d.low), (d.high - prev_c).abs(), (d.low - prev_c).abs()], axis=1).max(axis=1)
    d["atr10"] = tr.ewm(alpha=1.0 / 10.0, min_periods=10, adjust=False).mean()
    d["atr14"] = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    d["kc_mid"] = d["ema20"]
    d["kc_up"] = d["ema20"] + 2.0 * d["atr10"]
    d["kc_dn"] = d["ema20"] - 2.0 * d["atr10"]
    # 成交量均量 & OBV
    d["vol_ma5"] = d.volume.rolling(5).mean()
    d["vol_ma10"] = d.volume.rolling(10).mean()
    d["obv"] = (np.sign(d.close.diff().fillna(0.0)) * d.volume).cumsum()
    d["obv_ma30"] = d["obv"].rolling(30).mean()
    # MACD (12, 26, 9)
    d["dif"] = d["ema12"] - d["ema26"]
    d["dea"] = d["dif"].ewm(span=9, adjust=False).mean()
    d["macd_hist"] = (d["dif"] - d["dea"]) * 2
    # KDJ (9, 3, 3)
    d["kdj_k"], d["kdj_d"], d["kdj_j"] = _kdj_series(d.high, d.low, d.close, n=9)
    # RSI (6, 12, 24)
    for w in (6, 12, 24):
        d[f"rsi{w}"] = _rsi_series(d.close, w)
    # WR (10, 6) 威廉指标（0~100 刻度，A股看盘惯例）
    for w in (10, 6):
        hh = d.high.rolling(w).max()
        ll = d.low.rolling(w).min()
        d[f"wr{w}"] = 100.0 * (hh - d.close) / (hh - ll).replace(0, float("nan"))
    # CCI (14) 顺势指标（向量化滑动平均绝对偏差，避免 ~800 次 Python lambda 回调）
    tp = (d.high + d.low + d.close) / 3.0
    tp_ma = tp.rolling(14).mean()
    tp_vals = tp.to_numpy(dtype=float)
    tp_md_arr = np.full(len(tp_vals), np.nan, dtype=float)
    if len(tp_vals) >= 14:
        win = np.lib.stride_tricks.sliding_window_view(tp_vals, 14)
        tp_md_arr[13:] = np.mean(np.abs(win - np.mean(win, axis=1, keepdims=True)), axis=1)
    tp_md = pd.Series(tp_md_arr, index=d.index)
    d["cci"] = (tp - tp_ma) / (0.015 * tp_md.replace(0, float("nan")))
    dt_s = pd.to_datetime(d.date)
    if interval in MINUTE_INTERVALS:
        # 北京墙钟转 Unix 秒（供 LightweightCharts 分钟 K 线直接按北京时间渲染刻度）
        d["time"] = ((dt_s - pd.Timestamp("1970-01-01")) // pd.Timedelta("1s")).astype(np.int64)
        d["time_label"] = dt_s.dt.strftime("%Y-%m-%d %H:%M")
    else:
        d["time"] = dt_s.dt.strftime("%Y-%m-%d")
    return d


def _fmt_amount(amount):
    if pd.isna(amount) or amount <= 0:
        return "—"
    if amount >= 1e12:
        return f"{amount / 1e12:.2f} 万亿"
    if amount >= 1e8:
        return f"{amount / 1e8:.2f} 亿"
    if amount >= 1e4:
        return f"{amount / 1e4:.0f} 万"
    return f"{amount:,.0f}"


def _fmt_volume(volume):
    if pd.isna(volume) or volume <= 0:
        return "—"
    if volume >= 1e6:
        return f"{volume / 1e6:.2f} M"
    if volume >= 1e4:
        return f"{volume / 1e4:.1f} 万"
    return f"{volume:,.0f}"
