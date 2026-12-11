"""Keep the scalar fast path bit-for-bit equivalent at strategy boundaries."""
import inspect
import math
from pathlib import Path
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine


# Freeze the previous recurrence; pandas ewm changes rounding and cannot replace it.
_reference_scope = dict(vars(engine))
exec(inspect.getsource(engine._fast_indicators_np).replace("        rsv = float(rsv)\n", ""), _reference_scope)
reference_indicators = _reference_scope["_fast_indicators_np"]


@pytest.mark.parametrize("n", [160, 300, 1000])
@pytest.mark.parametrize("kind", ["random", "flat", "missing"])
def test_kdj_scalar_fast_path_preserves_all_features_and_strategies(n, kind):
    rng = np.random.default_rng(n)
    close = 12 * np.exp(np.cumsum(rng.normal(0, .012, n))) if kind != "flat" else np.full(n, 12.)
    open_ = close * (1 + rng.uniform(-.005, .005, n))
    high = np.maximum(open_, close) * 1.01
    low = np.minimum(open_, close) * .99
    volume = rng.uniform(1e6, 1e7, n)
    amount = volume * close
    pct = np.r_[0., np.diff(close) / close[:-1] * 100.]
    if kind == "missing":
        close = close.copy()
        close[[0, n // 2, n - 20]] = np.nan
        high[n // 3] = low[n // 4] = np.nan
    args = open_, high, low, close, volume, amount, pct
    for trim in (False, True):
        expected = reference_indicators(*args, trim=trim)
        actual = engine._fast_indicators_np(*args, trim=trim)
        assert (expected is None) == (actual is None)
        if expected is None:
            continue
        for before, after in zip(expected, actual):
            np.testing.assert_array_equal(before, after)
        assert engine._eval_strategies_np(expected, engine.STRATEGIES) == engine._eval_strategies_np(actual, engine.STRATEGIES)


def test_kdj_python_float_preserves_every_recurrence_step_with_gaps():
    rsv = np.random.default_rng(42).uniform(0, 100, 10000)
    rsv[::51] = np.nan
    slow_k = slow_d = fast_k = fast_d = 50.
    for value in rsv:
        if math.isfinite(value):
            slow_k = (2. * slow_k + value) / 3.
            slow_d = (2. * slow_d + slow_k) / 3.
            scalar = float(value)
            fast_k = (2. * fast_k + scalar) / 3.
            fast_d = (2. * fast_d + fast_k) / 3.
            assert slow_k == fast_k and slow_d == fast_d
