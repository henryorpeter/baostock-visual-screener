// 独立 CYQ 筹码峰计算引擎与 K 线纵轴对齐渲染模块（支持日/周/月及十字光标历史回放）
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && typeof root === "object") {
    root.KrChipPeak = api;
    if (typeof root.document !== "undefined") {
      if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", api.bind);
      else api.bind();
    }
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const STORAGE_KEY = "kr_chip_peak_open";
  const DECAY_KEY = "kr_chip_peak_decay";

  const st = {
    open: false,
    decay: 1.0,
    rangeTab: "90",
    chart: null,
    candleSeries: null,
    klineData: null,
    cyqBars: null,
    cyqFloatShares: null,
    dailyCache: new Map(),
    dailyReqSeq: 0,
    loadingDaily: false,
    indexByTime: new Map(),
    targetIndex: -1,
    lastResult: null,
    drawRaf: 0,
    computeRaf: 0,
  };

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);
  const esc = (v) => String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

  function resolveTurnFrac(b, floatShares) {
    if (b.turn !== null && b.turn !== undefined && Number.isFinite(Number(b.turn)) && Number(b.turn) >= 0) {
      return { frac: Number(b.turn) / 100.0, verified: true };
    }
    if (b.local_turn !== null && b.local_turn !== undefined && Number.isFinite(Number(b.local_turn)) && Number(b.local_turn) >= 0) {
      return { frac: Number(b.local_turn) / 100.0, verified: true };
    }
    if (floatShares && Number.isFinite(Number(b.volume)) && Number(b.volume) > 0) {
      return { frac: Number(b.volume) / floatShares, verified: false };
    }
    return null;
  }

  /**
   * 经典 CYQ 换手衰减三角形分布模型（与同花顺/东方财富同源）。
   * 1) 绝不伪造换手率：优先真实 turn / local_turn，远期回退 volume/floatShares，均缺则拒绝计算；
   * 2) 按累计换手动态回溯（凑满 500% 即停，120~1200 根），低换手蓝筹不截断、高换手票更快；
   * 3) 周线/月线统一复用日线逐日递推筹码，确保同一收盘日三周期数值完全一致。
   */
  function computeCYQ(bars, targetIndex, opts = {}) {
    if (!Array.isArray(bars) || !bars.length) {
      return { available: false, reason: "暂无 K 线数据" };
    }
    const idx = Math.max(0, Math.min(bars.length - 1, Number.isInteger(targetIndex) ? targetIndex : bars.length - 1));
    const decay = Number.isFinite(opts.decay) && opts.decay > 0 ? opts.decay : 1.0;
    const floatShares = Number.isFinite(opts.floatShares) && opts.floatShares > 0 ? opts.floatShares : null;
    const bins = Math.max(40, Math.min(300, Math.round(opts.bins || 240)));
    const maxLookback = Math.max(30, Math.round(opts.windowMax || 1200));
    const minLookback = Math.min(maxLookback, Math.max(30, Math.round(opts.minWindow || 120)));
    const targetCumTurn = Number.isFinite(opts.targetCumTurn) && opts.targetCumTurn > 0 ? opts.targetCumTurn : 5.0;
    const floorIdx = Math.max(0, idx - maxLookback + 1);

    let startIdx = idx;
    let cumTurn = 0;
    for (let i = idx; i >= floorIdx; i--) {
      startIdx = i;
      const b = bars[i];
      if (!b) continue;
      const tr = resolveTurnFrac(b, floatShares);
      if (tr) cumTurn += Math.min(1.0, Math.max(0.0, tr.frac * decay));
      if (idx - i + 1 >= minLookback && cumTurn >= targetCumTurn) break;
    }

    let minP = Infinity;
    let maxP = -Infinity;
    for (let i = startIdx; i <= idx; i++) {
      const b = bars[i];
      if (!b) continue;
      const lo = Number(b.low);
      const hi = Number(b.high);
      if (Number.isFinite(lo) && lo > 0 && lo < minP) minP = lo;
      if (Number.isFinite(hi) && hi > 0 && hi > maxP) maxP = hi;
    }
    if (!Number.isFinite(minP) || !Number.isFinite(maxP) || maxP <= 0) {
      return { available: false, reason: "缺少有效价格区间" };
    }
    if (maxP <= minP) {
      const pad = Math.max(0.01, minP * 0.02);
      minP = Math.max(0.01, minP - pad);
      maxP = maxP + pad;
    }
    const step = (maxP - minP) / (bins - 1);
    const prices = new Float64Array(bins);
    for (let k = 0; k < bins; k++) prices[k] = minP + k * step;

    const chips = new Float64Array(bins);
    const barDist = new Float64Array(bins);
    let hasInit = false;
    let scale = 1.0;
    let verifiedCount = 0;
    let estimatedCount = 0;

    for (let i = startIdx; i <= idx; i++) {
      const b = bars[i];
      if (!b) continue;
      const op = Number(b.open);
      const hi = Number(b.high);
      const lo = Number(b.low);
      const cl = Number(b.close);
      if (!(Number.isFinite(op) && Number.isFinite(hi) && Number.isFinite(lo) && Number.isFinite(cl) && lo > 0 && hi >= lo)) {
        continue;
      }
      const tr = resolveTurnFrac(b, floatShares);
      if (!tr) continue;
      if (tr.verified) verifiedCount += 1;
      else estimatedCount += 1;
      const effTurn = Math.min(1.0, Math.max(0.0, tr.frac * decay));

      // 三角形分布重心：若成交额/成交量均价与当前复权价口径一致则用真实均价，否则回退 OHLC 均值
      let avg = (op + hi + lo + cl) / 4.0;
      const amt = Number(b.amount);
      const vol = Number(b.volume);
      if (Number.isFinite(amt) && amt > 0 && Number.isFinite(vol) && vol > 0) {
        const vwap = amt / vol;
        if (vwap >= lo * 0.985 && vwap <= hi * 1.015) {
          avg = Math.min(hi, Math.max(lo, vwap));
        }
      }

      const loIdx = Math.max(0, Math.min(bins - 1, Math.floor((lo - minP) / step)));
      const hiIdx = Math.max(loIdx, Math.min(bins - 1, Math.ceil((hi - minP) / step)));
      barDist.fill(0, loIdx, hiIdx + 1);

      let wSum = 0;
      if (hiIdx === loIdx) {
        barDist[loIdx] = 1.0;
        wSum = 1.0;
      } else {
        const leftSpan = Math.max(step * 0.5, avg - lo);
        const rightSpan = Math.max(step * 0.5, hi - avg);
        for (let k = loIdx; k <= hiIdx; k++) {
          const p = prices[k];
          const w = p <= avg
            ? Math.max(0, (p - lo) / leftSpan)
            : Math.max(0, (hi - p) / rightSpan);
          barDist[k] = w;
          wSum += w;
        }
        if (wSum <= 0) {
          const midIdx = Math.round((loIdx + hiIdx) * 0.5);
          barDist[midIdx] = 1.0;
          wSum = 1.0;
        }
      }
      if (wSum <= 0) continue;

      if (!hasInit) {
        const invW = 1.0 / wSum;
        for (let k = loIdx; k <= hiIdx; k++) chips[k] = barDist[k] * invW;
        scale = 1.0;
        hasInit = true;
      } else {
        const keep = 1.0 - effTurn;
        if (keep <= 1e-9) {
          chips.fill(0);
          scale = 1.0;
          const invW = 1.0 / wSum;
          for (let k = loIdx; k <= hiIdx; k++) chips[k] = barDist[k] * invW;
        } else {
          scale *= keep;
          if (scale < 1e-6) {
            for (let k = 0; k < bins; k++) chips[k] *= scale;
            scale = 1.0;
          }
          const addScale = effTurn / (wSum * scale);
          for (let k = loIdx; k <= hiIdx; k++) chips[k] += barDist[k] * addScale;
        }
      }
    }

    if (!hasInit || (verifiedCount === 0 && estimatedCount === 0)) {
      return { available: false, reason: "缺少换手率与流通股本数据（如指数或新入库标的），暂不计算筹码峰" };
    }

    let total = 0;
    for (let k = 0; k < bins; k++) total += chips[k];
    if (total <= 0) {
      return { available: false, reason: "有效筹码分布为空" };
    }

    const curBar = bars[idx];
    const close = Number.isFinite(opts.overrideClose) && opts.overrideClose > 0
      ? Number(opts.overrideClose)
      : Number(curBar.close);
    let meanCost = 0;
    let profitSum = 0;
    let maxVal = -1;
    let peakIdx = 0;

    for (let k = 0; k < bins; k++) {
      const v = chips[k] / total;
      chips[k] = v;
      meanCost += prices[k] * v;
      const pLo = k === 0 ? prices[0] : (prices[k - 1] + prices[k]) * 0.5;
      const pHi = k === bins - 1 ? prices[bins - 1] : (prices[k] + prices[k + 1]) * 0.5;
      if (pHi <= close) profitSum += v;
      else if (pLo < close && pHi > pLo) profitSum += v * ((close - pLo) / (pHi - pLo));
      if (v > maxVal) {
        maxVal = v;
        peakIdx = k;
      }
    }

    const quantile = (q) => {
      let acc = 0;
      for (let k = 0; k < bins; k++) {
        const next = acc + chips[k];
        if (next >= q) {
          const frac = chips[k] > 0 ? (q - acc) / chips[k] : 0;
          const pLow = k === 0 ? prices[0] : (prices[k - 1] + prices[k]) * 0.5;
          const pHigh = k === bins - 1 ? prices[bins - 1] : (prices[k] + prices[k + 1]) * 0.5;
          return pLow + frac * (pHigh - pLow);
        }
        acc = next;
      }
      return prices[bins - 1];
    };

    const p05 = quantile(0.05);
    const p95 = quantile(0.95);
    const p15 = quantile(0.15);
    const p85 = quantile(0.85);
    // 行业标准（同花顺/东方财富/通达信）：平均成本取 50% 中位成本 COST(50)
    const avgCost = quantile(0.50);
    const conc90 = (p95 + p05) > 0 ? ((p95 - p05) / (p95 + p05)) * 100.0 : 0;
    const conc70 = (p85 + p15) > 0 ? ((p85 - p15) / (p85 + p15)) * 100.0 : 0;

    let basis = "approx";
    let basisLabel = "股本估算";
    if (estimatedCount === 0) {
      basis = "exact";
      basisLabel = "真实换手";
    } else if (verifiedCount > 0) {
      basis = "mixed";
      basisLabel = "近期真实·远期估算";
    }

    return {
      available: true,
      date: curBar.time || "",
      close,
      prices,
      chips,
      step,
      maxChip: maxVal,
      minPrice: minP,
      maxPrice: maxP,
      profitRatio: Math.max(0, Math.min(100, profitSum * 100.0)),
      avgCost,
      meanCost,
      peakPrice: prices[peakIdx],
      range90: [p05, p95],
      conc90,
      range70: [p15, p85],
      conc70,
      basis,
      basisLabel,
      verifiedCount,
      estimatedCount,
      decay,
    };
  }

  function isNarrow() {
    return typeof window !== "undefined" && window.matchMedia?.("(max-width: 960px)").matches;
  }

  function syncToggleUI() {
    const btn = $("btnToggleChipPeak");
    const panel = $("chipPeakPanel");
    const hasKline = Boolean(st.klineData && Array.isArray(st.klineData.bars) && st.klineData.bars.length);
    if (btn) btn.classList.toggle("active", st.open);
    if (panel) panel.classList.toggle("hidden", !st.open || !hasKline);
  }

  function sampleChip(res, price) {
    if (!Number.isFinite(price) || price < res.minPrice || price > res.maxPrice) return 0;
    const f = (price - res.minPrice) / (res.step || 1);
    const i0 = Math.floor(f);
    const last = res.chips.length - 1;
    if (i0 < 0) return 0;
    if (i0 >= last) return res.chips[last];
    const t = f - i0;
    return res.chips[i0] * (1 - t) + res.chips[i0 + 1] * t;
  }

  function drawCanvas(res) {
    const wrap = $("chipCanvasWrap");
    const canvas = $("chipCanvas");
    if (!wrap || !canvas || !res || !res.available) return;

    const stacked = isNarrow();
    let targetH = 180;
    if (!stacked && st.chart) {
      try {
        const panes = st.chart.panes();
        if (panes && panes[0] && typeof panes[0].getHeight === "function") {
          const ph = panes[0].getHeight();
          if (ph >= 120) targetH = Math.round(ph);
        }
      } catch (_) {}
    }
    if (!stacked && wrap.style.height !== `${targetH}px`) {
      wrap.style.height = `${targetH}px`;
    }

    const w = Math.max(120, Math.round(wrap.clientWidth || 224));
    const h = Math.max(120, Math.round(wrap.clientHeight || targetH));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const isLight = document.documentElement.getAttribute("data-theme") === "light";
    const useAligned = !stacked
      && st.candleSeries
      && typeof st.candleSeries.priceToCoordinate === "function"
      && typeof st.candleSeries.coordinateToPrice === "function";
    const padTop = 26;
    const padBot = 8;
    const span = Math.max(1e-6, res.maxPrice - res.minPrice);

    const priceToY = (price) => {
      if (useAligned) {
        const cy = st.candleSeries.priceToCoordinate(price);
        return cy !== null && Number.isFinite(cy) ? cy : null;
      }
      return padTop + ((res.maxPrice - price) / span) * (h - padTop - padBot);
    };

    const yToPrice = (y) => {
      if (useAligned) {
        const p = st.candleSeries.coordinateToPrice(y);
        return p !== null && Number.isFinite(p) ? p : null;
      }
      return res.maxPrice - ((y - padTop) / Math.max(1, h - padTop - padBot)) * span;
    };

    // 同花顺风格：按屏幕纵轴每 2.5px 密排 1.5px 锐利实色横线（2 次合批 stroke，极速无锯齿）
    const yStart = 24;
    const yEnd = Math.max(yStart + 10, h - 6);
    const pitch = 2.5;
    const count = Math.floor((yEnd - yStart) / pitch) + 1;
    const ys = new Float32Array(count);
    const ps = new Float64Array(count);
    const vals = new Float32Array(count);
    let visMax = 0;

    for (let i = 0; i < count; i++) {
      const y = yStart + i * pitch;
      ys[i] = y;
      const p = yToPrice(y);
      ps[i] = p !== null ? p : NaN;
      if (p !== null) {
        const v = sampleChip(res, p);
        vals[i] = v;
        if (v > visMax) visMax = v;
      }
    }

    const normMax = Math.max(res.maxChip || 0, visMax, 1e-9);
    const maxBarW = Math.max(64, w - 8);

    const trapColor = isLight ? "#4b89dc" : "#4f9cf9";
    const profitColor = isLight ? "#e03e3e" : "#ef4444";
    const gridColor = isLight ? "rgba(15, 23, 42, 0.06)" : "rgba(148, 163, 184, 0.08)";
    const tickColor = isLight ? "rgba(15, 23, 42, 0.56)" : "rgba(148, 163, 184, 0.68)";
    const tickHalo = isLight ? "rgba(255, 255, 255, 0.90)" : "rgba(13, 17, 23, 0.85)";
    const avgColor = isLight ? "#d97706" : "#f59e0b";
    const closeColor = isLight ? "rgba(15, 23, 42, 0.28)" : "rgba(226, 232, 240, 0.30)";

    // 1) 极淡参考水平网格线（4 档）
    const tickCount = 4;
    const tickYs = [];
    ctx.save();
    ctx.strokeStyle = gridColor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let t = 0; t <= tickCount; t++) {
      const ty = Math.round(yStart + ((yEnd - yStart) * t) / tickCount) + 0.5;
      tickYs.push(ty);
      if (t > 0 && t < tickCount) {
        ctx.moveTo(0, ty);
        ctx.lineTo(w, ty);
      }
    }
    ctx.stroke();
    ctx.restore();

    // 2) 套牢盘（蓝）+ 获利盘（红）高密度实色细横线（各自 1 次 stroke 合批绘制）
    const drawBars = (isProfit, color) => {
      ctx.beginPath();
      for (let i = 0; i < count; i++) {
        const v = vals[i];
        if (v <= 0 || !Number.isFinite(ps[i])) continue;
        if (isProfit ? ps[i] > res.close : ps[i] <= res.close) continue;
        const bw = (v / normMax) * maxBarW;
        if (bw < 0.7) continue;
        const yDraw = Math.round(ys[i] * dpr) / dpr;
        ctx.moveTo(0, yDraw);
        ctx.lineTo(bw, yDraw);
      }
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.45;
      ctx.lineCap = "butt";
      ctx.stroke();
    };

    drawBars(false, trapColor);
    drawBars(true, profitColor);

    // 3) 现价参考细线
    const yClose = priceToY(res.close);
    if (yClose !== null && yClose > yStart && yClose < yEnd) {
      ctx.save();
      ctx.strokeStyle = closeColor;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, Math.round(yClose) + 0.5);
      ctx.lineTo(w, Math.round(yClose) + 0.5);
      ctx.stroke();
      ctx.restore();
    }

    // 4) 平均成本 COST(50) 黄色虚线
    const yAvg = priceToY(res.avgCost);
    if (yAvg !== null && yAvg > yStart && yAvg < yEnd) {
      ctx.save();
      ctx.strokeStyle = avgColor;
      ctx.lineWidth = 1.15;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(0, Math.round(yAvg) + 0.5);
      ctx.lineTo(w, Math.round(yAvg) + 0.5);
      ctx.stroke();
      ctx.restore();
    }

    // 5) 右侧克制价位刻度（无厚背景框，带极细描边防压线看不清）
    ctx.save();
    ctx.font = "500 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.lineWidth = 3;
    ctx.lineJoin = "round";
    ctx.strokeStyle = tickHalo;
    ctx.fillStyle = tickColor;
    for (let t = 0; t < tickYs.length; t++) {
      const ty = tickYs[t];
      const p = yToPrice(ty);
      if (p === null || !Number.isFinite(p) || p <= 0) continue;
      const txt = p.toFixed(2);
      const yText = t === 0 ? ty + 6 : t === tickYs.length - 1 ? ty - 5 : ty;
      ctx.strokeText(txt, w - 5, yText);
      ctx.fillText(txt, w - 5, yText);
    }
    ctx.restore();
  }

  function diagnoseCYQ(res) {
    if (!res || !res.available || !res.chips || !res.prices) return null;
    const { chips, prices, close, avgCost, peakPrice, profitRatio, range90, conc90 } = res;
    const n = chips.length;
    // 5 点滑动平滑找显著主/次筹码峰（防毛刺误判双峰）
    const sm = new Float64Array(n);
    let smMax = 0;
    for (let i = 0; i < n; i++) {
      let s = 0;
      let c = 0;
      for (let d = -2; d <= 2; d++) {
        const j = i + d;
        if (j >= 0 && j < n) {
          s += chips[j];
          c += 1;
        }
      }
      sm[i] = c > 0 ? s / c : 0;
      if (sm[i] > smMax) smMax = sm[i];
    }
    const candidates = [];
    const thresh = smMax * 0.35;
    for (let i = 1; i < n - 1; i++) {
      if (sm[i] >= thresh && sm[i] >= sm[i - 1] && sm[i] >= sm[i + 1]) {
        candidates.push({ price: prices[i], val: sm[i] });
      }
    }
    candidates.sort((a, b) => b.val - a.val);
    const minSep = Math.max(0.02, avgCost * 0.07);
    const peaks = [];
    for (const c of candidates) {
      if (peaks.every((p) => Math.abs(p.price - c.price) >= minSep)) {
        peaks.push(c);
        if (peaks.length >= 3) break;
      }
    }
    peaks.sort((a, b) => a.price - b.price);

    const isSinglePeak = peaks.length <= 1;
    const f2 = (v) => Number(v).toFixed(2);
    const r90Lo = f2(range90[0]);
    const r90Hi = f2(range90[1]);
    const avg = f2(avgCost);
    const peak = f2(peakPrice);

    if (profitRatio < 10 && close < range90[0]) {
      return {
        label: "满盘套牢·谨防接刀",
        tone: "bear",
        note: `跌破下沿 ${r90Lo}，上方 ${peak} 主峰套牢重，反抽易遇阻`,
      };
    }
    if (conc90 <= 10.5 && isSinglePeak && close >= range90[0] * 0.98 && close <= range90[1] * 1.03) {
      return {
        label: "单峰密集·蓄势待发",
        tone: "bull",
        note: `90%筹码高度集中(${conc90.toFixed(1)}%)，放量站稳 ${r90Hi} 上沿空间顺畅`,
      };
    }
    if (profitRatio >= 90 && close >= range90[1] * 0.99) {
      return {
        label: "上方无套牢·主升区间",
        tone: "bull",
        note: `套牢盘极轻，回踩看均价 ${avg} / 主峰 ${peak} 支撑`,
      };
    }
    if (profitRatio >= 60 && close >= avgCost && close >= peakPrice) {
      return {
        label: "站稳主峰·消化上沿",
        tone: "warn",
        note: `主峰 ${peak} / 均价 ${avg} 托底，上攻 ${r90Hi} 附近有套牢消化`,
      };
    }
    if (!isSinglePeak && profitRatio >= 25 && profitRatio <= 75) {
      const loP = f2(peaks[0].price);
      const hiP = f2(peaks[peaks.length - 1].price);
      return {
        label: "双峰夹心·区间震荡",
        tone: "neutral",
        note: `双峰(${loP} / ${hiP})夹击，箱体磨筹为主，看放量方向`,
      };
    }
    if (profitRatio < 50 && close < avgCost) {
      const resist = peakPrice > close * 1.005 ? `主峰 ${peak}` : `均价 ${avg}`;
      return {
        label: "主峰压制·弱势整理",
        tone: "bear",
        note: `现价低于均价 ${avg}，反弹至 ${resist} 附近易遇解套抛压`,
      };
    }
    return {
      label: "筹码发散·中性换手",
      tone: "neutral",
      note: `均价 ${avg}，90%成本 ${r90Lo}-${r90Hi}，关注主峰 ${peak} 得失`,
    };
  }

  function renderPanel(res) {
    const dateEl = $("chipDateLabel");
    const basisEl = $("chipBasisBadge");
    const statsEl = $("chipStatsBody");
    const canvasWrap = $("chipCanvasWrap");
    if (!statsEl) return;

    if (!res || !res.available) {
      if (canvasWrap) canvasWrap.classList.add("hidden");
      if (dateEl) dateEl.textContent = "--";
      if (basisEl) basisEl.classList.add("hidden");
      statsEl.innerHTML = `<div class="chip-empty">${esc(res?.reason || "暂无筹码分布数据")}</div>`;
      return;
    }

    if (canvasWrap) canvasWrap.classList.remove("hidden");
    if (dateEl) dateEl.textContent = res.date || "--";
    if (basisEl) {
      basisEl.classList.remove("hidden", "is-exact", "is-approx");
      basisEl.textContent = res.basisLabel;
      if (res.basis === "exact") basisEl.classList.add("is-exact");
      else if (res.basis === "approx") basisEl.classList.add("is-approx");
    }

    const profitCls = res.profitRatio >= 50 ? "up" : "down";
    const interval = st.klineData?.interval || "日线";
    const srcTag = interval === "日线" ? "日线" : `${interval}(日线递推)`;
    const basisHint = res.basis === "exact"
      ? `${srcTag} · ${res.verifiedCount} 交易日真实换手`
      : res.basis === "mixed"
        ? `${srcTag} · 近 ${res.verifiedCount} 日真实 / 远期 ${res.estimatedCount} 日股本估算`
        : `${srcTag} · 流通股本估算（${res.estimatedCount} 日）`;
    const is70 = st.rangeTab === "70";
    const activeRange = is70 ? res.range70 : res.range90;
    const activeConc = is70 ? res.conc70 : res.conc90;
    const diag = diagnoseCYQ(res);
    const diagHtml = diag
      ? `<div class="chip-diag is-${diag.tone}"><div class="chip-diag-head"><span class="chip-diag-dot"></span><span class="chip-diag-title">${esc(diag.label)}</span></div><div class="chip-diag-note">${esc(diag.note)}</div></div>`
      : "";

    statsEl.innerHTML = `
      <div class="chip-profit-block">
        <div class="chip-stat-row">
          <span class="chip-stat-label">收盘获利</span>
          <span class="chip-stat-val mono ${profitCls}">${res.profitRatio.toFixed(2)}%</span>
        </div>
        <div class="chip-profit-bar"><div class="chip-profit-fill" style="width:${res.profitRatio.toFixed(2)}%"></div></div>
      </div>
      <div class="chip-stat-row">
        <span class="chip-stat-label">平均成本</span>
        <span class="chip-stat-val mono gold">${res.avgCost.toFixed(2)}</span>
      </div>
      <div class="chip-stat-row">
        <span class="chip-stat-label">主筹码峰</span>
        <span class="chip-stat-val mono">${res.peakPrice.toFixed(2)}</span>
      </div>
      <div class="chip-range-tabs" role="tablist">
        <button type="button" class="chip-range-tab${!is70 ? " active" : ""}" data-chip-tab="90">90%筹码</button>
        <button type="button" class="chip-range-tab${is70 ? " active" : ""}" data-chip-tab="70">70%筹码</button>
      </div>
      <div class="chip-stat-row">
        <span class="chip-stat-label">价格区间</span>
        <span class="chip-stat-val mono">${activeRange[0].toFixed(2)}-${activeRange[1].toFixed(2)}</span>
      </div>
      <div class="chip-stat-row">
        <span class="chip-stat-label">集中度</span>
        <span class="chip-stat-val mono">${activeConc.toFixed(2)}%</span>
      </div>
      ${diagHtml}
      <div class="chip-decay-row">
        <span class="chip-stat-label" title="历史换手衰减系数 A：越大表示旧筹码衰减越快">衰减系数</span>
        <div class="chip-decay-seg" id="chipDecaySeg">
          ${[0.8, 1.0, 1.2].map((v) => `<button type="button" class="chip-decay-btn${Math.abs(st.decay - v) < 0.01 ? " active" : ""}" data-chip-decay="${v}">${v.toFixed(1)}</button>`).join("")}
        </div>
      </div>
      <div class="chip-footnote">${esc(basisHint)}</div>
    `;
    statsEl.querySelectorAll("[data-chip-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextTab = btn.dataset.chipTab === "70" ? "70" : "90";
        if (nextTab === st.rangeTab) return;
        st.rangeTab = nextTab;
        if (st.lastResult) renderPanel(st.lastResult);
      });
    });
    statsEl.querySelectorAll("[data-chip-decay]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = parseFloat(btn.dataset.chipDecay);
        if (!Number.isFinite(val)) return;
        st.decay = val;
        try { localStorage.setItem(DECAY_KEY, String(val)); } catch (_) {}
        recomputeAndDraw();
      });
    });

    scheduleCanvasDraw();
  }

  function scheduleCanvasDraw() {
    if (!st.open || !st.lastResult || !st.lastResult.available) return;
    cancelAnimationFrame(st.drawRaf);
    st.drawRaf = requestAnimationFrame(() => drawCanvas(st.lastResult));
  }

  function isIndexCode(code) {
    return /^(?:sh\.000|sz\.399)\d{3}$/.test(String(code || ""));
  }

  function findDailyIndex(dailyBars, targetDate) {
    if (!Array.isArray(dailyBars) || !dailyBars.length) return -1;
    if (!targetDate) return dailyBars.length - 1;
    if ((dailyBars[0]?.time || "") > targetDate) return -1;
    let lo = 0;
    let hi = dailyBars.length - 1;
    let ans = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const t = dailyBars[mid]?.time || "";
      if (t <= targetDate) {
        ans = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    return ans;
  }

  function cacheDaily(code, bars, floatShares) {
    if (!code || !Array.isArray(bars) || !bars.length) return;
    if (st.dailyCache.has(code)) st.dailyCache.delete(code);
    st.dailyCache.set(code, { bars, floatShares });
    if (st.dailyCache.size > 24) {
      const oldest = st.dailyCache.keys().next().value;
      if (oldest) st.dailyCache.delete(oldest);
    }
  }

  function ensureDailyAndDraw() {
    if (!st.open || !st.klineData) return;
    const code = st.klineData.code;
    if (isIndexCode(code)) {
      st.loadingDaily = false;
      st.lastResult = { available: false, reason: "大盘指数无个股流通股本，不计算筹码峰" };
      renderPanel(st.lastResult);
      return;
    }
    const interval = st.klineData.interval || "日线";
    if (interval === "日线") {
      st.cyqBars = st.klineData.bars;
      st.cyqFloatShares = st.klineData.float_shares;
      st.loadingDaily = false;
      recomputeAndDraw();
      return;
    }
    const viewBars = st.klineData.bars || [];
    const viewLastTime = viewBars.length ? (viewBars[viewBars.length - 1]?.time || "") : "";
    const cached = code ? st.dailyCache.get(code) : null;
    const cachedLastTime = cached?.bars?.length ? (cached.bars[cached.bars.length - 1]?.time || "") : "";
    if (cached && Array.isArray(cached.bars) && cached.bars.length && (!viewLastTime || cachedLastTime >= viewLastTime)) {
      st.cyqBars = cached.bars;
      st.cyqFloatShares = cached.floatShares;
      st.loadingDaily = false;
      recomputeAndDraw();
      return;
    }
    if (!code || typeof fetch !== "function") {
      st.cyqBars = st.klineData.bars;
      st.cyqFloatShares = st.klineData.float_shares;
      recomputeAndDraw();
      return;
    }
    st.loadingDaily = true;
    renderPanel({ available: false, reason: "正在同步日线换手以精确计算周/月筹码..." });
    const reqId = ++st.dailyReqSeq;
    fetch(`/api/kline/${encodeURIComponent(code)}?interval=${encodeURIComponent("日线")}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((dailyData) => {
        if (reqId !== st.dailyReqSeq || !st.klineData || st.klineData.code !== code) return;
        st.loadingDaily = false;
        if (dailyData && Array.isArray(dailyData.bars) && dailyData.bars.length) {
          cacheDaily(code, dailyData.bars, dailyData.float_shares);
          st.cyqBars = dailyData.bars;
          st.cyqFloatShares = dailyData.float_shares;
        } else {
          st.cyqBars = st.klineData.bars;
          st.cyqFloatShares = st.klineData.float_shares;
        }
        recomputeAndDraw();
        setTimeout(scheduleCanvasDraw, 90);
      })
      .catch(() => {
        if (reqId !== st.dailyReqSeq || !st.klineData || st.klineData.code !== code) return;
        st.loadingDaily = false;
        st.cyqBars = st.klineData.bars;
        st.cyqFloatShares = st.klineData.float_shares;
        recomputeAndDraw();
      });
  }

  function recomputeAndDraw() {
    if (!st.open || !st.klineData || !Array.isArray(st.klineData.bars) || !st.klineData.bars.length) return;
    if (st.loadingDaily) return;
    if (isIndexCode(st.klineData.code)) {
      st.lastResult = { available: false, reason: "大盘指数无个股流通股本，不计算筹码峰" };
      renderPanel(st.lastResult);
      return;
    }
    const viewBars = st.klineData.bars;
    const viewIdx = st.targetIndex >= 0 && st.targetIndex < viewBars.length ? st.targetIndex : viewBars.length - 1;
    const viewBar = viewBars[viewIdx];
    const sourceBars = Array.isArray(st.cyqBars) && st.cyqBars.length ? st.cyqBars : viewBars;
    const sourceIdx = sourceBars === viewBars ? viewIdx : findDailyIndex(sourceBars, viewBar?.time);
    if (sourceIdx < 0) {
      st.lastResult = { available: false, reason: `${viewBar?.time || "该日期"} 早于当前日线范围，暂不计算筹码峰` };
      renderPanel(st.lastResult);
      return;
    }
    st.lastResult = computeCYQ(sourceBars, sourceIdx, {
      decay: st.decay,
      floatShares: st.cyqFloatShares ?? st.klineData.float_shares,
      bins: 240,
      windowMax: 1200,
      minWindow: 120,
      targetCumTurn: 5.0,
      overrideClose: viewBar ? Number(viewBar.close) : undefined,
    });
    if (st.lastResult && st.lastResult.available && viewBar?.time) {
      st.lastResult.date = viewBar.time;
    }
    renderPanel(st.lastResult);
  }

  function attach(chart, candleSeries, klineData) {
    st.chart = chart;
    st.candleSeries = candleSeries;
    st.klineData = klineData;
    st.cyqBars = null;
    st.cyqFloatShares = null;
    st.loadingDaily = false;
    st.dailyReqSeq += 1;
    st.indexByTime.clear();
    const bars = (klineData && Array.isArray(klineData.bars)) ? klineData.bars : [];
    bars.forEach((b, i) => { if (b && b.time) st.indexByTime.set(b.time, i); });
    if (klineData?.code && (klineData.interval || "日线") === "日线" && bars.length) {
      cacheDaily(klineData.code, bars, klineData.float_shares);
    }
    st.targetIndex = bars.length - 1;
    syncToggleUI();
    if (st.open && bars.length) {
      ensureDailyAndDraw();
      // 首次挂载等 LightweightCharts 完成价格轴首帧布局后再对齐一次
      setTimeout(scheduleCanvasDraw, 90);
    }
  }

  function detach() {
    cancelAnimationFrame(st.drawRaf);
    cancelAnimationFrame(st.computeRaf);
    st.dailyReqSeq += 1;
    st.loadingDaily = false;
    st.chart = null;
    st.candleSeries = null;
    st.klineData = null;
    st.cyqBars = null;
    st.cyqFloatShares = null;
    st.lastResult = null;
    st.indexByTime.clear();
    const panel = $("chipPeakPanel");
    if (panel) panel.classList.add("hidden");
  }

  function onCrosshair(time) {
    if (!st.open || !st.klineData || !st.klineData.bars?.length || st.loadingDaily) return;
    const nextIdx = time && st.indexByTime.has(time) ? st.indexByTime.get(time) : (st.klineData.bars.length - 1);
    if (nextIdx === st.targetIndex && st.lastResult) return;
    st.targetIndex = nextIdx;
    cancelAnimationFrame(st.computeRaf);
    st.computeRaf = requestAnimationFrame(() => recomputeAndDraw());
  }

  function onRangeChange() {
    if (!st.open || !st.lastResult?.available) return;
    scheduleCanvasDraw();
  }

  function toggle(forceState) {
    const next = typeof forceState === "boolean" ? forceState : !st.open;
    st.open = next;
    try { localStorage.setItem(STORAGE_KEY, next ? "1" : "0"); } catch (_) {}
    syncToggleUI();
    if (next && st.klineData?.bars?.length) {
      ensureDailyAndDraw();
      setTimeout(scheduleCanvasDraw, 120);
    }
    // 通知图表和其他元素刷新布局
    setTimeout(() => window.dispatchEvent(new Event("resize")), 40);
  }

  let bound = false;
  function bind() {
    if (bound || typeof document === "undefined") return;
    bound = true;
    try {
      st.open = localStorage.getItem(STORAGE_KEY) === "1";
      const d = parseFloat(localStorage.getItem(DECAY_KEY) || "1.0");
      if ([0.8, 1.0, 1.2].includes(d)) st.decay = d;
    } catch (_) {}
    $("btnToggleChipPeak")?.addEventListener("click", () => toggle());
    window.addEventListener("resize", () => {
      if (st.open && st.lastResult?.available) scheduleCanvasDraw();
    });
    syncToggleUI();
  }

  return {
    computeCYQ,
    diagnoseCYQ,
    findDailyIndex,
    isIndexCode,
    bind,
    attach,
    detach,
    onCrosshair,
    onRangeChange,
    toggle,
    redraw: scheduleCanvasDraw,
  };
});
