"""Radar scheduling, bounded I/O and data integrity; no real service or account writes."""
from concurrent.futures import Future
from datetime import datetime, timedelta
import json
import sqlite3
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


@pytest.mark.parametrize("late_event", [False, True])
def test_event_is_published_before_last_batch_without_extra_fetch(monkeypatch, late_event):
    radar, clock, ticks, _, submissions = loop_environment(monkeypatch, 1)
    future = Future()
    row = {"date": START.date().isoformat(), "tm": 100500, "c": "600001", "m": 1,
           "n": "测试股", "t": 8201, "i": "0.03,10.3,0.001"}

    def submit(fn):
        submissions.append(1)
        if not late_event:
            future.set_result([row])
        return future

    def fetch(codes, **kw):
        ticks[0] += .1
        packet = dict(quote(clock.now()), close=10.3, pctChg=3.)
        kw["on_batch"]({CODE: packet})
        if late_event:
            assert not radar._alerts
            future.set_result([row])
            kw["on_batch"]({"sh.600002": quote(clock.now())})
        assert len(radar._alerts) == 1, "a later slow batch must not delay a verified event"
        ticks[0] += 1.5
        return {CODE: packet}

    monkeypatch.setattr(sync, "_LIVE_POOL", SimpleNamespace(submit=submit))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", fetch)
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: None)
    with pytest.raises(StopLoop):
        radar._loop()
    assert len(submissions) == 1 and len(radar._alerts) == 1
    assert radar._alerts[0]["evidence"]["quote_asof"] == "2026-12-11 10:05:00"


def test_all_market_priority_preserves_universe_and_refreshes_from_cache(monkeypatch):
    radar = sync.IntradayRadar()
    radar._scope, radar._focus_codes = "all", ["sh.600003", "sh.999999"]
    radar._alerts.append({"code": "sh.600004"})
    codes = [f"sh.{600001 + i}" for i in range(8)]
    watchlist = [(codes[1], "自选")]
    monkeypatch.setattr(db, "watchlist_load", lambda: watchlist)
    monkeypatch.setattr(db, "cache_universe_load", lambda: [(c, "测试") for c in codes] + [("invalid", "无效")])
    assert radar._resolve_targets() == [codes[1], codes[2], codes[3], codes[0], *codes[4:]]
    watchlist[:] = [(codes[-1], "新自选")]
    monkeypatch.setattr(db, "cache_universe_load", lambda: pytest.fail("reuse cached universe"))
    actual = radar._resolve_targets()
    assert actual[:3] == [codes[-1], codes[2], codes[3]]
    assert set(actual) == set(codes) and len(actual) == len(codes)


def test_buying_without_ignition_creates_no_samples_or_trackers(monkeypatch):
    radar = sync.IntradayRadar()
    radar._scope = "all"
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: pytest.fail("no extra sample writes"))
    monkeypatch.setattr(db, "radar_log_update", lambda *a: pytest.fail("no extra sample tracking"))
    for elapsed in range(0, 151, 5):
        stamp = START + timedelta(seconds=elapsed)
        price = 10. + max(0, elapsed - 120) / 30 * .01
        amount = 50e6 + elapsed * 1e5 + max(0, elapsed - 120) * 4e5
        shares = (amount - 50e6) / price
        packet = dict(quote(stamp), close=price, high=price, pctChg=(price / 10 - 1) * 100,
                      amount=amount, volume=amount / 9.99,
                      outer_vol=3e6 + shares * .8, inner_vol=2e6 + shares * .2,
                      bid_vol=2000, ask_vol=1000, limit_up=11.)
        assert radar._process_snapshots({CODE: packet}, 1000. + elapsed, stamp) == []
    assert not radar._alerts and not radar._tracking and not radar._track_by_code
    assert not radar._cooldown and not radar._day_hits


def test_counter_rollback_rebuilds_window_instead_of_fabricating_flow():
    radar = sync.IntradayRadar()
    for i in range(3):
        stamp = START + timedelta(seconds=i * 10)
        packet = dict(quote(stamp), amount=1e7 + i * 10000, outer_vol=6e5 + i * 1000,
                      inner_vol=4e5 + i * 500)
        radar._process_snapshots({CODE: packet}, 1000. + i * 10, stamp)
    stamp += timedelta(seconds=5)
    packet.update(quote_ts=stamp.strftime("%Y%m%d%H%M%S"), outer_vol=1.)
    assert radar._process_snapshots({CODE: packet}, 1025., stamp) == []
    assert len(radar._history[CODE]) == 1 and not radar._alerts


@pytest.mark.parametrize("prices,expected", [((10.6, 10.65, 10.75), False), ((9.2, 9.25, 9.34), True)])
def test_rapid_rise_uses_window_price_return_not_day_percentage_points(monkeypatch, prices, expected):
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: None)
    radar = sync.IntradayRadar()
    for i, price in enumerate(prices):
        stamp = START + timedelta(seconds=i * 20)
        amount = 5e7 + i * 1e7
        packet = dict(quote(stamp), close=price, pctChg=round((price / 10 - 1) * 100, 2),
                      amount=amount, volume=amount / 9., outer_vol=3e6 + i * 8e5, inner_vol=2e6 + i * 2e5)
        alerts = radar._process_snapshots({CODE: packet}, 1000. + i * 20, stamp)
    assert bool(alerts) == expected
    if expected:
        alert, = alerts
        assert alert["tag"] == "急速拉升"
        assert alert["d_pct"] == round((prices[-1] / prices[0] - 1) * 100, 2)
        assert alert["window_sec"] == 40 and alert["detail"].startswith("40秒+1.52%")
        assert alert["evidence"]["base_price"] == prices[0]
        assert alert["evidence"]["base_asof"] == "2026-12-11 10:05:00"


@pytest.mark.parametrize("seconds,prices", [((0, 5, 65), (10., 10.2, 10.2)), ((0, 20, 190), (10., 10.3, 10.3))])
def test_rapid_rise_never_borrows_older_prices_outside_its_window(monkeypatch, seconds, prices):
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: None)
    radar = sync.IntradayRadar()
    for i, (second, price) in enumerate(zip(seconds, prices)):
        stamp = START + timedelta(seconds=second)
        amount = 5e7 + i * 1e7
        packet = dict(quote(stamp), close=price, pctChg=round((price / 10 - 1) * 100, 2),
                      amount=amount, volume=amount / 9.9, outer_vol=3e6 + i * 8e5, inner_vol=2e6 + i * 2e5)
        alerts = radar._process_snapshots({CODE: packet}, 1000. + second, stamp)
    assert all(a["tag"] != "急速拉升" for a in alerts)
    assert sync._radar_win_label(63) == "1分3秒"


def test_radar_delta_keeps_trigger_evidence_and_updates_current_quote_without_io(monkeypatch):
    monkeypatch.setattr(db, "radar_log_insert", lambda *a: None)
    monkeypatch.setattr(db, "radar_log_update", lambda *a: None)
    radar = sync.IntradayRadar()
    for i, price in enumerate((10., 10.1, 10.2, 10.21)):
        stamp = START + timedelta(seconds=i * 20)
        amount = 5e7 + i * 1e7
        packet = dict(quote(stamp), close=price, pctChg=round((price / 10 - 1) * 100, 2),
                      amount=amount, volume=amount / 9.9, outer_vol=3e6 + i * 8e5, inner_vol=2e6 + i * 2e5)
        radar._process_snapshots({CODE: packet}, 1000. + i * 20, stamp)
    trigger, = radar._alerts
    monkeypatch.setattr(sync, "_quote_now", lambda: stamp)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: pytest.fail("status must reuse memory"))
    data = radar.snapshot(since=trigger["id"])
    assert data["alerts"] == [] and data["incremental"]
    latest = data["latest_quotes"][CODE]
    assert latest["price"] == 10.21 and latest["pctChg"] == 2.1
    assert latest["quote_asof"] == "2026-12-11 10:06:00" and latest["quote_status"] == "live"
    assert trigger["price"] == 10.2 and trigger["time"] == "10:05:40"
    monkeypatch.setattr(sync, "_quote_now", lambda: stamp + timedelta(seconds=91))
    assert radar.snapshot(since=trigger["id"])["latest_quotes"][CODE]["quote_status"] == "stale"


def test_feishu_webhook_validation_signing_and_rapid_rise_to_rush_trigger(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "feishu.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._init_cache()

    valid_hook = "https://open.feishu.cn/open-apis/bot/v2/hook/abc1234567890"
    assert sync._validate_feishu_webhook(valid_hook)
    assert sync._validate_feishu_webhook("https://open.larksuite.com/open-apis/bot/v2/hook/abc1234567890")
    for bad in (
        "http://open.feishu.cn/open-apis/bot/v2/hook/abc1234567890",
        "https://evil.example/open-apis/bot/v2/hook/abc1234567890",
        "https://user@open.feishu.cn/open-apis/bot/v2/hook/abc1234567890",
        "https://open.feishu.cn:8443/open-apis/bot/v2/hook/abc1234567890",
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc1234567890?x=1",
        "https://open.feishu.cn/other/abc1234567890",
    ):
        assert not sync._validate_feishu_webhook(bad), bad

    sent = []
    class FakeResp:
        def raise_for_status(self): pass
        def json(self): return {"code": 0}
    class FakeSess:
        def post(self, url, json, timeout, allow_redirects):
            sent.append((url, json, allow_redirects))
            return FakeResp()
    monkeypatch.setattr(sync, "_http_session", lambda: FakeSess())
    assert sync._stock_10jqka_url("sh.600519") == "https://m.10jqka.com.cn/stockpage/17_600519/?back_source=hyperlink&share_hxapp=isc"
    assert sync._stock_10jqka_url("sz.002361") == "https://m.10jqka.com.cn/stockpage/33_002361/?back_source=hyperlink&share_hxapp=isc"
    assert sync._stock_10jqka_url("bj.830799") == "https://m.10jqka.com.cn/stockpage/151_830799/?back_source=hyperlink&share_hxapp=isc"
    ok, _ = sync.send_feishu_webhook("测试", "内容", {"webhook": valid_hook, "secret": "sec123"}, action_url=sync._stock_10jqka_url("sz.002361"))
    assert ok and len(sent) == 1 and sent[0][2] is False
    assert sent[0][1]["sign"] == sync._feishu_sign("sec123", sent[0][1]["timestamp"])
    actions = sent[0][1]["card"]["elements"][1]["actions"]
    assert actions[0]["type"] == "primary" and actions[0]["multi_url"]["android_url"] == "amihexin://" and actions[0]["multi_url"]["ios_url"] == "amihexin://"
    assert actions[1]["url"] == "https://m.10jqka.com.cn/stockpage/33_002361/?back_source=hyperlink&share_hxapp=isc"

    # Radar snapshot must never expose raw webhook/secret.
    db.save_radar_feishu_config(enabled=True, webhook=valid_hook, secret="sec123", min_score=60)
    radar = sync.IntradayRadar()
    fs_snap = radar.snapshot()["feishu"]
    assert fs_snap == {"enabled": True, "has_webhook": True, "has_secret": True, "min_score": 60}

    # Test error redacts webhook URL.
    class BadSess:
        def post(self, url, **kw):
            raise RuntimeError(f"boom {url}")
    monkeypatch.setattr(sync, "_http_session", lambda: BadSess())
    ok_err, msg_err = sync.send_feishu_webhook("测试", "内容", {"webhook": valid_hook, "secret": "sec123"})
    assert not ok_err and "abc1234567890" not in msg_err


@pytest.mark.parametrize("reset", ["clear", "day", "restart"])
def test_radar_reset_replaces_client_signals_instead_of_merging_old_data(reset):
    radar = sync.IntradayRadar()
    radar._seq = 7
    previous = radar.snapshot()
    if reset == "clear":
        radar.clear_alerts()
    elif reset == "day":
        with radar._lock:
            radar._reset_day_state_locked("2026-12-14")
    else:
        radar = sync.IntradayRadar()
        radar._seq = 9  # New service IDs can already overlap those of the old service.
    radar._alerts.append({"id": radar._seq, "code": CODE})
    data = radar.snapshot(since=7, revision=previous["alerts_revision"])
    assert not data["incremental"] and data["alerts"] == list(radar._alerts)
    assert data["alerts_revision"] != previous["alerts_revision"]


@pytest.mark.parametrize("has_shadow", [False, True])
def test_radar_old_database_migrates_and_retired_signals_are_excluded(tmp_path, monkeypatch, has_shadow):
    target = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(target) as conn:
        conn.execute("""CREATE TABLE radar_log (
            uid TEXT PRIMARY KEY, day TEXT NOT NULL, time TEXT, code TEXT NOT NULL, name TEXT, tag TEXT NOT NULL,
            price REAL, pct REAL, d_pct REAL, d_amt_wan REAL, buy_net_wan REAL, abr REAL, dist_limit REAL,
            p5 REAL, p15 REAL, p30 REAL, pclose REAL, score REAL, hit_limit INTEGER DEFAULT 0)""")
        conn.execute("INSERT INTO radar_log(uid,day,code,tag,price) VALUES ('legacy','2026-12-11',?,'急速拉升',10)", (CODE,))
        if has_shadow:
            conn.execute("ALTER TABLE radar_log ADD COLUMN shadow INTEGER NOT NULL DEFAULT 0")
    monkeypatch.setattr(db, "CACHE_DB", target)
    db._init_cache()
    day = datetime.now(sync._CHINA_TZ).date().isoformat()
    sample = {"uid": "candidate", "code": CODE, "tag": "短窗15秒", "price": 10.,
              "evidence_version": 1, "evidence": {"window_sec": 40, "base_price": 9.9}}
    db.radar_log_insert(day, [sample, dict(sample, uid="retired", tag="蓄势吸筹"),
                             dict(sample, uid="formal", tag="放量点火")])
    db.radar_log_update([("formal", "p5", 10.1)])
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM radar_log").fetchone() == (4,)
        evidence, price = conn.execute("SELECT evidence_json,p5 FROM radar_log WHERE uid='formal'").fetchone()
        assert json.loads(evidence) == sample["evidence"] and price == 10.1
    stats = db.radar_log_stats(36500)
    assert {r["tag"] for r in stats} == {"急速拉升", "放量点火"}
