"""Radar scheduling, bounded I/O and data integrity; no real service or account writes."""
from concurrent.futures import Future
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import sync
import db


CODE = "sh.600001"
START = datetime(2026, 12, 11, 10, 5, tzinfo=sync._CHINA_TZ)


def quote(now=START):
    return {"date": now.date().isoformat(), "quote_ts": now.strftime("%Y%m%d%H%M%S"),
            "name": "测试股", "close": 10., "prev_close": 10., "pctChg": 0.,
            "amount": 1e7, "volume": 1e6, "outer_vol": 600000., "inner_vol": 400000.}


@pytest.mark.parametrize("raw", [None, 20261211100500, "", "202612111005", "２０２６１２１１１００５００",
                                 "00001211100500", "20260230100500", "20261311100500",
                                 "20261211240500", "20261211106000", "20261211100560", "20261211100501"])
def test_fast_quote_timestamp_parser_keeps_calendar_format_and_future_guards(raw):
    assert sync._quote_stamp(raw, now=START) is None
    assert sync._quote_stamp("20261211100500", now=START) == START


class StopLoop(BaseException):
    pass


def loop_environment(monkeypatch, rounds):
    ticks, waits, submissions = [1000.], [], []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return START + timedelta(seconds=ticks[0] - 1000.)

    def pause(timeout):
        waits.append(timeout)
        ticks[0] += timeout
        if len(waits) == rounds:
            raise StopLoop()

    def submit(*args):
        submissions.append(args)
        return Future()  # An indefinitely slow event source must never block snapshots.

    radar = sync.IntradayRadar()
    radar._enabled, radar._scope = True, "all"
    radar._wake = SimpleNamespace(clear=lambda: None, wait=pause, set=lambda: None)
    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(sync.time, "monotonic", lambda: ticks[0])
    monkeypatch.setattr(sync, "_LIVE_POOL", SimpleNamespace(submit=submit))
    monkeypatch.setattr(radar, "_resolve_targets", lambda: [CODE])
    return radar, Clock, ticks, waits, submissions


def test_slow_event_source_never_blocks_or_accumulates_snapshot_rounds(monkeypatch):
    radar, clock, ticks, waits, submissions = loop_environment(monkeypatch, 4)

    def fetch(codes, **kw):
        assert kw["timeout"] == 2 and kw["attempts"] == 1 and kw["max_pending"] == 6
        ticks[0] += .2
        # The quote arrives after the round started; validate against receipt time.
        data = {CODE: quote(clock.now())}
        kw["on_batch"](data)
        return data

    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", fetch)
    with pytest.raises(StopLoop):
        radar._loop()
    state = radar.snapshot()
    assert state["rounds"] == 4 and state["fresh_count"] == 1
    assert len(radar._history[CODE]) == 4 and len(submissions) == 1
    assert waits == pytest.approx([.8] * 4)
    assert state["scan_seconds"] == .2 and state["interval_sec"] == 1
    assert "目标1秒" in state["status_text"] and not state["error"]


def test_failed_rounds_back_off_and_recover_without_overlapping(monkeypatch):
    radar, clock, ticks, waits, _ = loop_environment(monkeypatch, 4)
    calls = []

    def fetch(codes, **kw):
        calls.append(1)
        ticks[0] += .1
        data = {CODE: quote(clock.now())} if len(calls) == 4 else {}
        if data:
            kw["on_batch"](data)
        return data

    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", fetch)
    with pytest.raises(StopLoop):
        radar._loop()
    assert waits == pytest.approx([1.9, 3.9, 7.9, .9])
    assert radar.snapshot()["interval_sec"] == 1 and not radar.snapshot()["error"]


def test_stale_partial_coverage_is_reported_and_slowed_down(monkeypatch):
    radar, clock, _, waits, _ = loop_environment(monkeypatch, 1)
    codes = [f"sh.{600001 + i}" for i in range(10)]
    monkeypatch.setattr(radar, "_resolve_targets", lambda: codes)

    def fetch(codes, **kw):
        data = {code: quote(clock.now() - timedelta(seconds=100) if i >= 5 else clock.now())
                for i, code in enumerate(codes)}
        kw["on_batch"](data)
        return data

    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", fetch)
    with pytest.raises(StopLoop):
        radar._loop()
    state = radar.snapshot()
    assert state["received_count"] == 10 and state["fresh_count"] == 5
    assert len(radar._history) == 5 and waits == [2]
    assert "部分覆盖" in state["status_text"] and "5/10" in state["error"]


def test_stopped_or_reconfigured_radar_cannot_accept_inflight_results(monkeypatch):
    radar = sync.IntradayRadar()
    radar._enabled = True
    generation = radar._generation
    radar.configure(enabled=False)
    assert radar._process_snapshots({CODE: quote()}, 1000., START, generation=generation) == []
    assert not radar._history and not radar._alerts
    radar.configure(enabled=True)
    assert radar._process_snapshots({CODE: quote()}, 1001., START, generation=generation) == []
    assert not radar._history


def test_event_stream_reuses_verified_round_quotes_without_another_network_request(monkeypatch):
    radar = sync.IntradayRadar()
    radar._enabled, radar._scope = True, "all"
    now = START + timedelta(seconds=2)
    packet = quote(now)
    packet.update(close=10.3, pctChg=3.)
    row = {"date": START.date().isoformat(), "tm": 100500, "c": "600001", "m": 1,
           "n": "测试股", "t": 8201, "i": "0.03,10.3,0.001"}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: pytest.fail("reuse this round's quotes"))
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: None)
    monkeypatch.setattr(db, "radar_log_update", lambda *a: None)
    assert radar._ingest_live_changes([row], 1000., now, set(), quotes={CODE: packet}, generation=0) == 1
    assert radar._ingest_live_changes([row], 1001., now, set(), quotes={CODE: packet}, generation=0) == 0
    radar.configure(enabled=False)
    assert radar._ingest_live_changes([row], 1002., now, set(), quotes={CODE: packet}, generation=0) == 0
    assert len(radar._alerts) == 1


def test_one_second_samples_preserve_the_complete_three_minute_window():
    radar = sync.IntradayRadar()
    radar._scope = "all"
    for second in range(221):
        now = START + timedelta(seconds=second)
        assert radar._process_snapshots({CODE: quote(now)}, 1000. + second, now) == []
    history = radar._history[CODE]
    assert 190 <= history[-1][0] - history[0][0] <= 201
    assert 190 < len(history) <= 240


@pytest.mark.parametrize("failed_batch", [False, True])
def test_batch_results_are_processed_early_with_bounded_pending_requests(monkeypatch, failed_batch):
    fields = [""] * 50
    for index, value in {1: "测试股", 3: "10", 4: "10", 5: "10", 6: "100", 7: "60", 8: "40",
                         30: "20261211100500", 32: "0", 33: "10", 34: "10", 37: "1", 38: "1"}.items():
        fields[index] = value
    processed, completed, sizes = [], [], []

    def get(url, **kw):
        symbol = url.split("q=")[1].split(",")[0]
        if failed_batch and symbol == "sh600301":
            raise RuntimeError("one failed batch")
        row = fields.copy()
        row[2] = symbol[2:]
        return SimpleNamespace(raise_for_status=lambda: None, text=f'v_{symbol}="' + "~".join(row) + '";')

    def submit(fn, batch):
        future = Future()
        future.work = lambda: fn(batch)
        return future

    def complete(pending, **kw):
        sizes.append(len(pending))
        future = next(iter(pending))
        try:
            future.set_result(future.work())
        except Exception as exc:
            future.set_exception(exc)
        completed.append(1)
        return {future}, pending - {future}

    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=get))
    monkeypatch.setattr(sync, "_IO_POOL", SimpleNamespace(submit=submit))
    monkeypatch.setattr(sync, "wait", complete)
    result = sync._fetch_tencent_snapshots([f"sh.{600001 + i}" for i in range(605)], max_pending=2,
        attempts=1, on_batch=lambda batch: processed.append((len(completed), batch)))
    assert max(sizes) == 2 and len(completed) == 3
    assert processed[0][0] < 3, "completed batches must not wait for the slowest batch"
    assert len(result) == len(processed) == (2 if failed_batch else 3)


def test_radar_tracks_exchange_minutes_and_ignores_receipt_jitter(monkeypatch):
    saved = []
    monkeypatch.setattr(db, "radar_log_update", saved.extend)
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: None)
    radar = sync.IntradayRadar()
    morning = START.replace(hour=11, minute=28)
    for i, pct in enumerate((0., 1., 3.)):
        stamp = morning + timedelta(seconds=i * 20)
        snap = dict(quote(stamp), close=10. + pct / 10, pctChg=pct, amount=1e7 * (1 + i),
                    outer_vol=600000 + 1000000 * i, volume=1e6 * (1 + i), limit_up=11.)
        alerts = radar._process_snapshots({CODE: snap}, 100. + i, morning + timedelta(seconds=50))
    alert, = alerts
    assert alert["time"] == "11:28:40"
    afternoon = morning.replace(hour=13, minute=3, second=40)
    radar._process_snapshots({CODE: quote(afternoon - timedelta(seconds=1))}, 5800., afternoon)
    assert not saved
    radar._process_snapshots({CODE: quote(afternoon)}, 5801., afternoon)
    assert saved == [(alert["uid"], "p5", 10.)]


def test_cached_http_date_cannot_move_clock_and_calibration_expires(monkeypatch):
    monkeypatch.setattr(sync, "_CLOCK_SKEW_SEC", 0.)
    monkeypatch.setattr(sync, "_CLOCK_SKEW_UNTIL", 0.)
    now = datetime.now(sync._CHINA_TZ)
    sync._update_clock_skew(sync.email.utils.format_datetime(now - timedelta(days=1)))
    assert sync._CLOCK_SKEW_SEC == 0.
    sync._update_clock_skew(sync.email.utils.format_datetime(now + timedelta(seconds=5)))
    assert sync._quote_now() > now + timedelta(seconds=3)
    monkeypatch.setattr(sync, "_CLOCK_SKEW_UNTIL", 0.)
    assert sync._quote_now() < now + timedelta(seconds=2)


def test_em_quote_metadata_allows_small_feeder_lead_but_rejects_future(monkeypatch):
    monkeypatch.setattr(sync, "_CLOCK_SKEW_SEC", 0.)
    monkeypatch.setattr(sync, "_CLOCK_SKEW_UNTIL", 0.)
    now = datetime.now(sync._CHINA_TZ)
    lead_dt = now + timedelta(seconds=2)
    lead = sync._em_quote_metadata({"f124": int(lead_dt.timestamp())})
    assert lead["trade_date"] == lead_dt.date().isoformat()
    far_future = sync._em_quote_metadata({"f124": int((now + timedelta(seconds=30)).timestamp())})
    assert far_future == {"trade_date": "", "quote_asof": "", "quote_status": "unavailable"}
