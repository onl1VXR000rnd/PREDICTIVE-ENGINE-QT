"""EventBus, EaSession, jam pasar, dan SignalEngine (Fase 3: L2 fast cutter).

Fase 3 menambahkan overlay template baseline + release gate:
- template hanya boleh mengeluarkan sinyal arah (BUY/SELL) bila verdict walk-forward
  `VALIDATED`; selain itu engine jatuh kembali ke `vol_regime_only` (direction selalu
  UNCERTAIN, action HOLD) dan melaporkan alasannya di reasons
- L1 market state (EWMA, GJR-GARCH, HMM, Kalman) tetap melekat pada sinyal
- keputusan akhir tetap satu-satunya lewat derive_decision (Decision Object)
- gerbang status tetap ditegakkan: MARKET_CLOSED > INSUFFICIENT_DATA > WAIT_THROTTLE > OK
- probabilitas adalah base rate 50/50 yang tidak informatif (bukan prediksi)
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from core import ENGINE_VERSION, PHASE, SCHEMA_VERSION
from core.backtest import EvaluationService, baseline_directions
from core.bar_store import BarStore
from core.broker_profile import BrokerProfileStore
from core.config import ConfigStore
from core.contracts import format_offset, format_utc, tf_minutes, validate_document
from core.data_feed import Bar, DataFeed, expected_bar_close
from core.decision import derive_decision
from core.features import FEATURES_VERSION, attach_ea_features, attach_l1_snapshot, build_price_features
from core.forward import apply_drift_status, build_forward_report, extract_oos_reference
from core.labeling import atr_series
from core.market_state import KalmanTrend, MarketStateAnalyzer, MarketStateStore, _settings_fingerprint
from core.labeling import resolve_signal_outcome
from core.risk import RiskAssessment, atr_stats_from_bars, estimate_cost_pips, evaluate_risk
from core.models import (
    MODEL_VERSION,
    ModelRegistry,
    build_model_matrix,
    confidence_from_sigma,
    top_feature_reasons,
)
from core.storage import Storage

import numpy as np

PHASE0_MODEL_ID = "stub_rule"
PHASE0_MODEL_VERSION = "0.1.0"
PHASE2_FEATURES_VERSION = "1.0.0-l1"
PHASE3_FEATURES_VERSION = "1.1.0-p3"
VALIDATED_BASELINES = ("trend_follow", "mean_reversion", "breakout")
SIGNAL_POLICY_VALIDATED_ONLY = "validated_only"
SIGNAL_POLICY_PROVISIONAL = "directional_provisional"
PROVISIONAL_LABEL = "PROVISIONAL — belum tervalidasi"


def _round_probs(probs: Mapping[str, Any]) -> dict[str, float]:
    """Normalize up/down/neutral to 4 decimals so the sum is exactly 1.0."""

    vals: dict[str, float] = {}
    for key in ("up", "down", "neutral"):
        try:
            vals[key] = max(0.0, float(probs.get(key, 0.0)))
        except (TypeError, ValueError):
            vals[key] = 0.0
    total = sum(vals.values())
    if total <= 0.0:
        vals = {"up": 0.5, "down": 0.5, "neutral": 0.0}
        total = 1.0
    scaled = {key: value / total for key, value in vals.items()}
    rounded = {key: round(value, 4) for key, value in scaled.items()}
    residual = round(1.0 - sum(rounded.values()), 4)
    if residual:
        anchor = max(rounded, key=lambda key: rounded[key])
        rounded[anchor] = round(rounded[anchor] + residual, 4)
    return rounded


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------- EventBus
def _safe_put(queue: asyncio.Queue, item: dict[str, Any]) -> None:
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass


class EventBus:
    """Buffer event di memori + fan-out SSE + append ke data/logs/engine.log."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = utc_now,
        max_lines: int = 2000,
        storage: Storage | None = None,
    ) -> None:
        self._clock = clock
        self._storage = storage
        self._lock = threading.RLock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max(100, int(max_lines)))
        self._subscribers: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = {}
        self._next_sub_id = 1

    def publish(
        self,
        level: str,
        event_type: str,
        message: str,
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
        signal_id: str | None = None,
        data: dict[str, Any] | None = None,
        ts: datetime | None = None,
    ) -> dict[str, Any]:
        event: dict[str, Any] = {
            "ts": format_utc(ts or self._clock()),
            "level": level,
            "type": event_type,
            "message": message,
        }
        if symbol is not None:
            event["symbol"] = symbol
        if timeframe is not None:
            event["timeframe"] = timeframe
        if signal_id is not None:
            event["signal_id"] = signal_id
        if data is not None:
            event["data"] = data
        validate_document("event", event)

        with self._lock:
            self._events.append(event)
            subscribers = list(self._subscribers.values())

        if self._storage is not None:
            try:
                self._storage.append_event(event)
            except OSError:
                pass

        for loop, queue in subscribers:
            try:
                loop.call_soon_threadsafe(_safe_put, queue, event)
            except RuntimeError:
                # Loop sudah ditutup (client SSE berhenti); biarkan subscriber dibersihkan sendiri.
                pass
        return event

    def history(
        self,
        *,
        limit: int = 500,
        level: str | None = None,
        event_type: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._events)
        if level:
            items = [e for e in items if e["level"] == level]
        if event_type:
            items = [e for e in items if e["type"] == event_type]
        if query:
            needle = query.lower()
            items = [e for e in items if needle in e["message"].lower() or needle in e["type"].lower()]
        return items[-limit:]

    def subscribe(self) -> tuple[int, asyncio.Queue]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        with self._lock:
            sub_id = self._next_sub_id
            self._next_sub_id += 1
            self._subscribers[sub_id] = (loop, queue)
        return sub_id, queue

    def unsubscribe(self, sub_id: int) -> None:
        with self._lock:
            self._subscribers.pop(sub_id, None)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)


# --------------------------------------------------------------------- EaSession
@dataclass
class EaState:
    online: bool = False
    ea_version: str | None = None
    chart_symbol: str | None = None
    chart_timeframe: str | None = None
    account_login_hash: str | None = None
    last_handshake_utc: datetime | None = None
    last_heartbeat_utc: datetime | None = None
    last_snapshot_utc: datetime | None = None
    last_ack_utc: datetime | None = None
    handshake_count: int = 0
    heartbeat_count: int = 0
    snapshot_count: int = 0
    ack_count: int = 0
    last_heartbeat: dict[str, Any] | None = None
    last_snapshot: dict[str, Any] | None = None
    last_ack: dict[str, Any] | None = None


class EaSession:
    """Status koneksi EA Connector: handshake, heartbeat, snapshot, ACK, timeout."""

    def __init__(
        self,
        *,
        store: ConfigStore,
        bus: EventBus,
        storage: Storage,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.store = store
        self.bus = bus
        self.storage = storage
        self._clock = clock
        self._lock = threading.RLock()
        self._state = EaState()

    def _last_activity(self, state: EaState) -> datetime | None:
        stamps = [
            stamp
            for stamp in (state.last_handshake_utc, state.last_heartbeat_utc, state.last_snapshot_utc)
            if stamp is not None
        ]
        return max(stamps) if stamps else None

    def _timeout_seconds(self) -> int:
        return self.store.settings.ea.timeout_seconds

    def _activate(self, state: EaState, now: datetime, source: str) -> None:
        if not state.online:
            state.online = True
            self.bus.publish(
                "INFO",
                "ea.connected",
                f"EA Connector connected via {source}: v{state.ea_version or 'unknown'} on "
                f"{state.chart_symbol or '?'}/{state.chart_timeframe or '?'}.",
            )

    def handshake(self, payload: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
        now = now or self._clock()
        with self._lock:
            state = self._state
            state.ea_version = str(payload["ea_version"])
            state.chart_symbol = str(payload["symbol"])
            state.chart_timeframe = str(payload["timeframe"])
            if payload.get("account_login_hash"):
                state.account_login_hash = str(payload["account_login_hash"])
            state.last_handshake_utc = now
            state.handshake_count += 1
            self._activate(state, now, "handshake")

        settings = self.store.settings
        active_symbol = settings.symbol.symbol
        broker_symbol = f"{active_symbol}{settings.symbol.broker_suffix}"
        chart_symbol = str(payload["symbol"]).upper()
        return {
            "heartbeat_seconds": settings.ea.heartbeat_seconds,
            "snapshot_interval_seconds": settings.ea.snapshot_interval_seconds,
            "active_symbol": active_symbol,
            "active_timeframe": settings.symbol.timeframe,
            "chart_symbol_match": chart_symbol in (active_symbol, broker_symbol),
            "chart_timeframe_match": payload["timeframe"] == settings.symbol.timeframe,
        }

    def heartbeat(self, payload: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
        now = now or self._clock()
        with self._lock:
            state = self._state
            state.ea_version = str(payload.get("ea_version") or state.ea_version or "0.0.0")
            state.chart_symbol = str(payload.get("symbol") or state.chart_symbol or "")
            state.chart_timeframe = str(payload.get("timeframe") or state.chart_timeframe or "")
            state.last_heartbeat_utc = now
            state.heartbeat_count += 1
            state.last_heartbeat = copy.deepcopy(payload)
            self._activate(state, now, "heartbeat")
        return {"online": True}

    def snapshot(self, payload: dict[str, Any], now: datetime | None = None) -> None:
        now = now or self._clock()
        with self._lock:
            state = self._state
            state.last_snapshot_utc = now
            state.snapshot_count += 1
            state.last_snapshot = copy.deepcopy(payload)
            self._activate(state, now, "snapshot")

    def ack(self, payload: dict[str, Any], now: datetime | None = None) -> None:
        now = now or self._clock()
        with self._lock:
            state = self._state
            state.last_ack_utc = now
            state.ack_count += 1
            state.last_ack = copy.deepcopy(payload)

    def is_online(self, now: datetime | None = None) -> bool:
        now = now or self._clock()
        with self._lock:
            state = self._state
            if not state.online:
                return False
            last = self._last_activity(state)
            if last is None:
                return False
            return (now - last).total_seconds() <= self._timeout_seconds()

    def tick(self, now: datetime | None = None) -> bool:
        """Deteksi timeout heartbeat; True bila transisi online -> offline."""

        now = now or self._clock()
        with self._lock:
            state = self._state
            if not state.online:
                return False
            last = self._last_activity(state)
            if last is None:
                return False
            elapsed = (now - last).total_seconds()
            if elapsed > self._timeout_seconds():
                state.online = False
                self.bus.publish(
                    "WARN",
                    "ea.disconnected",
                    f"EA Connector timed out after {elapsed:.1f}s without heartbeat/snapshot "
                    f"(timeout {self._timeout_seconds()}s).",
                )
                return True
        return False

    def latest_snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            snapshot = self._state.last_snapshot
            return copy.deepcopy(snapshot) if snapshot is not None else None

    def context_snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or self._clock()
        online = self.is_online(now)
        with self._lock:
            state = self._state
            return {
                "online": online,
                "ea_version": state.ea_version,
                "chart_symbol": state.chart_symbol,
                "chart_timeframe": state.chart_timeframe,
            }

    def state_snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or self._clock()
        with self._lock:
            state = self._state
            last = self._last_activity(state)
            age = round((now - last).total_seconds(), 2) if last is not None else None
            return {
                "online": self.is_online(now),
                "ea_version": state.ea_version,
                "chart_symbol": state.chart_symbol,
                "chart_timeframe": state.chart_timeframe,
                "last_handshake_utc": format_utc(state.last_handshake_utc) if state.last_handshake_utc else None,
                "last_heartbeat_utc": format_utc(state.last_heartbeat_utc) if state.last_heartbeat_utc else None,
                "last_snapshot_utc": format_utc(state.last_snapshot_utc) if state.last_snapshot_utc else None,
                "last_ack_utc": format_utc(state.last_ack_utc) if state.last_ack_utc else None,
                "last_activity_age_seconds": age,
                "handshake_count": state.handshake_count,
                "heartbeat_count": state.heartbeat_count,
                "snapshot_count": state.snapshot_count,
                "ack_count": state.ack_count,
                "timeout_seconds": self._timeout_seconds(),
            }


# ------------------------------------------------------------------ market hours
SessionTuple = tuple[int, int, int]


def resolve_sessions(
    store: ConfigStore,
    snapshot: dict[str, Any] | None,
    symbol: str,
    broker_symbol: str,
) -> tuple[list[SessionTuple], str, int]:
    """Pilih sesi trading: dari snapshot EA (bila simbol cocok) else fallback UTC.

    Mengembalikan (windows, source, gmt_offset_minutes).
    """

    gmt_offset = 0
    if snapshot is not None:
        try:
            snapshot_symbol = str(snapshot["symbol"]["name"])
            gmt_offset = int(snapshot["terminal"]["gmt_offset_minutes"])
        except (KeyError, TypeError, ValueError):
            snapshot_symbol = ""
            gmt_offset = 0
        if snapshot_symbol in (symbol, broker_symbol):
            windows: list[SessionTuple] = []
            for item in snapshot["symbol"].get("sessions_trade", []):
                try:
                    windows.append((int(item["day"]), int(item["from_min"]), int(item["to_min"])))
                except (KeyError, TypeError, ValueError):
                    continue
            if windows:
                return windows, "ea", gmt_offset

    fallback = store.sessions_default()
    return [(w.day, w.from_min, w.to_min) for w in fallback.sessions], "fallback", 0


def is_market_open(now_utc: datetime, windows: list[SessionTuple], gmt_offset_minutes: int = 0) -> bool:
    """True bila waktu broker berada di dalam salah satu window sesi trading."""

    local = now_utc.astimezone(timezone.utc) + timedelta(minutes=gmt_offset_minutes)
    mql_day = (local.weekday() + 1) % 7  # Python Senin=0..Minggu=6 -> MQL5 Minggu=0..Sabtu=6
    minute_of_day = local.hour * 60 + local.minute
    return any(day == mql_day and start <= minute_of_day <= end for day, start, end in windows)


def _bar_overlaps_sessions(
    bar_open_local: datetime, bar_close_local: datetime, windows: list[SessionTuple]
) -> bool:
    """True bila interval [bar_open_local, bar_close_local) menyentuh window sesi."""

    cursor = bar_open_local.date()
    last_date = (bar_close_local - timedelta(seconds=1)).date()
    while cursor <= last_date:
        day_start = datetime(cursor.year, cursor.month, cursor.day)
        day_end = day_start + timedelta(days=1)
        seg_start = max(bar_open_local, day_start)
        seg_end = min(bar_close_local, day_end)
        if seg_end > seg_start:
            start_min = (seg_start - day_start).total_seconds() / 60.0
            end_min = (seg_end - day_start).total_seconds() / 60.0
            mql_day = (cursor.weekday() + 1) % 7
            for day, window_start, window_end in windows:
                if day == mql_day and window_start < end_min and (window_end + 1) > start_min:
                    return True
        cursor += timedelta(days=1)
    return False


def latest_trading_bar_close(
    bar_close: datetime,
    tf_seconds: int,
    gmt_offset_minutes: int,
    windows: list[SessionTuple],
    max_days: int = 10,
) -> datetime:
    """Tutup bar terakhir yang periodenya menyentuh sesi trading (lewati weekend/libur)."""

    if not windows or tf_seconds <= 0:
        return bar_close
    offset = timedelta(minutes=int(gmt_offset_minutes))
    lower_bound = bar_close - timedelta(days=max_days)
    candidate = bar_close
    while candidate > lower_bound:
        close_local = (candidate + offset).replace(tzinfo=None)
        open_local = close_local - timedelta(seconds=tf_seconds)
        if _bar_overlaps_sessions(open_local, close_local, windows):
            return candidate
        candidate -= timedelta(seconds=tf_seconds)
    return bar_close


def pip_size_from_point(point: float, digits: int) -> float:
    """1 pip = 10 point untuk simbol 2/3/5 digit; selain itu 1 pip = 1 point."""

    return point * 10 if digits in (2, 3, 5) else point


# ------------------------------------------------------------------- SignalEngine
class SignalEngine:
    """Engine inti Fase 0: gerbang status + sinyal stub + scheduler bar close."""

    def __init__(
        self,
        *,
        store: ConfigStore,
        feed: DataFeed,
        storage: Storage,
        ea: EaSession,
        bus: EventBus,
        clock: Callable[[], datetime] = utc_now,
        bar_store: BarStore | None = None,
        profile: BrokerProfileStore | None = None,
        evaluation: EvaluationService | None = None,
        reconnect_feed: Callable[[], DataFeed | None] | None = None,
        on_feed_switch: Callable[[DataFeed], None] | None = None,
    ) -> None:
        self.store = store
        self.feed = feed
        self._reconnect_feed = reconnect_feed
        self._on_feed_switch = on_feed_switch
        self._reconnect_last_attempt: float | None = None
        self._reconnect_last_error: str | None = None
        self.storage = storage
        self.ea = ea
        self.bus = bus
        self._clock = clock
        self.bar_store = bar_store or BarStore(storage.root)
        self.profile = profile or BrokerProfileStore(store=store, bar_store=self.bar_store, clock=clock)
        self.market_state_store = MarketStateStore(storage.root)
        self.evaluation = evaluation or EvaluationService(
            store=store,
            bar_store=self.bar_store,
            profile=self.profile,
            data_dir=storage.root,
            clock=clock,
            bus=bus,
        )

        # Serialisasi compute (recompute API vs loop scheduler).
        self._compute_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._running = False
        self._last_cycle_marker: tuple[str, str, datetime] | None = None
        self._last_sync: dict[str, Any] | None = None

        self._last_signal: dict[str, Any] | None = None
        self._last_status: str | None = None
        self._last_cycle_utc: datetime | None = None
        self._last_data_quality: dict[str, Any] | None = None
        self._last_market: dict[str, Any] | None = None
        self._last_market_state: dict[str, Any] | None = None
        self._last_evaluation: dict[str, Any] | None = None

        # Phase 6: uji maju - cache laporan, status drift sebelumnya (edge-triggered event).
        self._forward_lock = threading.RLock()
        self._forward_cache: tuple[datetime, dict[str, Any]] | None = None
        self._last_forward_status: str | None = None

    # ------------------------------------------------------------- lifecycle
    @property
    def is_running(self) -> bool:
        with self._state_lock:
            return bool(self._running and self._thread is not None and self._thread.is_alive())

    def start(self) -> bool:
        with self._state_lock:
            if self._running:
                return False
            self._stop_event = threading.Event()
            stop_event = self._stop_event
            self._running = True
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(stop_event,),
                name="predictive-engine-loop",
                daemon=True,
            )
            self._thread.start()
        self.bus.publish(
            "INFO",
            "engine.started",
            f"Engine loop started (v{ENGINE_VERSION}, phase {PHASE}, feed={self.feed.name}).",
        )
        return True

    def stop(self) -> bool:
        with self._state_lock:
            if not self._running:
                return False
            self._running = False
            stop_event = self._stop_event
            thread = self._thread
        stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        self.bus.publish("INFO", "engine.stopped", "Engine loop stopped.")
        return True

    def _run_loop(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                now = self._clock()
                self.ea.tick(now)
                self.try_reconnect_feed()
                settings = self.store.settings
                symbol = settings.symbol.symbol
                tf_seconds = tf_minutes(settings.symbol.timeframe) * 60
                broker_symbol = f"{symbol}{settings.symbol.broker_suffix}"
                _windows, _source, gmt_offset = resolve_sessions(
                    self.store, self.ea.latest_snapshot(), symbol, broker_symbol
                )
                bar_offset = gmt_offset if getattr(self.feed, "broker_aligned", False) else 0
                bar_close = expected_bar_close(now, tf_seconds, bar_offset)
                trigger = bar_close + timedelta(seconds=settings.general.settle_delay_seconds)
                marker = (symbol, settings.symbol.timeframe, bar_close)
                if now >= trigger and self._last_cycle_marker != marker:
                    # Tandai lebih dulu agar bar yang error tidak diretry tiap 0.5 detik.
                    self._last_cycle_marker = marker
                    try:
                        self.compute_once(now=now, trigger="scheduler")
                    except Exception as exc:  # loop tidak boleh mati karena satu siklus gagal
                        self.bus.publish(
                            "ERROR",
                            "error",
                            f"Engine cycle failed for {settings.symbol.symbol}/{settings.symbol.timeframe}: "
                            f"{type(exc).__name__}: {exc}",
                        )
            except Exception as exc:
                self.bus.publish("ERROR", "error", f"Engine loop error: {type(exc).__name__}: {exc}")
            stop_event.wait(timeout=0.5)

    def try_reconnect_feed(self, *, force: bool = False) -> bool:
        """Ganti feed fixture ke MT5 saat terminal siap, tanpa restart engine."""

        with self._state_lock:
            provider = self._reconnect_feed
            current = self.feed
            last_attempt = self._reconnect_last_attempt
        if provider is None or getattr(current, "name", "") not in ("fixture", None):
            return False
        settings = self.store.settings
        if not settings.market_data.auto_reconnect_mt5:
            return False
        now_mono = time.monotonic()
        interval = float(settings.market_data.mt5_reconnect_interval_seconds)
        if not force and last_attempt is not None and now_mono - last_attempt < interval:
            return False
        with self._state_lock:
            self._reconnect_last_attempt = now_mono
        try:
            candidate = provider()
        except Exception as exc:
            with self._state_lock:
                self._reconnect_last_error = f"{type(exc).__name__}: {exc}"
            return False
        if candidate is None or not bool(getattr(candidate, "is_connected", lambda: False)()):
            with self._state_lock:
                self._reconnect_last_error = "MT5 feed not connected yet."
            return False
        with self._state_lock:
            previous = self.feed
            self.feed = candidate
            self._last_cycle_marker = None
            self._last_sync = None
            self._reconnect_last_error = None
        if previous is not candidate and callable(getattr(previous, "shutdown", None)):
            try:
                previous.shutdown()
            except Exception:
                pass
        if self._on_feed_switch is not None:
            self._on_feed_switch(candidate)
        from_name = getattr(previous, "name", "fixture")
        self.bus.publish(
            "INFO",
            "feed.switched",
            f"Data feed switched from {from_name} to {candidate.name} (no restart needed).",
            data={"from": from_name, "to": candidate.name},
        )
        return True

    def last_reconnect_error(self) -> str | None:
        with self._state_lock:
            return self._reconnect_last_error

    # --------------------------------------------------------------- accessors
    def last_signal(self) -> dict[str, Any] | None:
        with self._state_lock:
            return copy.deepcopy(self._last_signal) if self._last_signal is not None else None

    def signal_outcome(
        self,
        doc: dict[str, Any],
        *,
        now: datetime | None = None,
        cache: dict[str, Any] | None = None,
        bar_limit: int = 500,
    ) -> dict[str, Any]:
        """Observasi outcome sinyal dari bar closed setelah bar entry (Fase 5)."""

        try:
            symbol = str(doc.get("symbol") or "").upper()
            timeframe = str(doc.get("timeframe") or "").upper()
            limit = max(1, int(bar_limit))
            if not symbol or not timeframe:
                return {"outcome": "none", "outcome_detail": None}
            key = f"{symbol}:{timeframe}:{limit}"
            bucket = cache if cache is not None else {}
            if key not in bucket:
                tf_sec = tf_minutes(timeframe) * 60
                bars = self.bar_store.get_bars(symbol, timeframe, limit=limit)
                pip = 0.0
                snapshot = self.ea.latest_snapshot()
                if snapshot is not None:
                    try:
                        snap_sym = snapshot["symbol"]
                        pip = pip_size_from_point(float(snap_sym["point"]), int(snap_sym["digits"]))
                    except (KeyError, TypeError, ValueError):
                        pip = 0.0
                if pip <= 0:
                    feed_point = float(getattr(self.feed, "point", 0.01))
                    feed_digits = int(getattr(self.feed, "digits", 2))
                    pip = pip_size_from_point(feed_point, feed_digits) if feed_point > 0 else 0.0001
                bucket[key] = (bars, tf_sec, pip)
            bars, tf_sec, pip = bucket[key]
            return resolve_signal_outcome(
                doc,
                bars,
                pip_size=pip,
                tf_seconds=tf_sec,
                now=now or self._clock(),
            )
        except Exception:
            return {"outcome": "none", "outcome_detail": None}

    def last_status(self) -> str | None:
        with self._state_lock:
            return self._last_status

    def last_cycle_utc(self) -> datetime | None:
        with self._state_lock:
            return self._last_cycle_utc

    def last_data_quality(self) -> dict[str, Any] | None:
        with self._state_lock:
            return copy.deepcopy(self._last_data_quality) if self._last_data_quality is not None else None

    def last_market(self) -> dict[str, Any] | None:
        with self._state_lock:
            return copy.deepcopy(self._last_market) if self._last_market is not None else None

    def last_sync(self) -> dict[str, Any] | None:
        with self._state_lock:
            return copy.deepcopy(self._last_sync) if self._last_sync is not None else None

    def latest_market_state(self) -> dict[str, Any] | None:
        with self._state_lock:
            if self._last_market_state is not None:
                return copy.deepcopy(self._last_market_state)
        return self.market_state_store.latest_state()

    def latest_evaluation(self) -> dict[str, Any] | None:
        with self._state_lock:
            if self._last_evaluation is not None:
                return copy.deepcopy(self._last_evaluation)
        return self.market_state_store.latest_evaluation()

    def latest_walk_forward(self) -> dict[str, Any]:
        return self.evaluation.latest()

    # ------------------------------------------------------------ Phase 6 forward
    def _model_entry(self, template_id: str) -> dict[str, Any] | None:
        try:
            doc = ModelRegistry(self.storage.root).load()
        except Exception:
            return None
        entry = (doc.get("models") or {}).get(template_id)
        return entry if isinstance(entry, dict) else None

    def model_under_review(self, template_id: str) -> bool:
        entry = self._model_entry(template_id)
        return bool(entry and entry.get("status") == "under_review")

    def record_ack(self, doc: dict[str, Any]) -> None:
        """Catat ACK EA (received/displayed/ignored/expired) ke bus event."""

        status = str(doc.get("status") or "unknown")
        signal_id = doc.get("signal_id")
        self.bus.publish(
            "WARN" if status == "expired" else "INFO",
            "signal.ack",
            f"EA ACK {status} for signal {signal_id or doc.get('idempotency_key', '-')}.",
            signal_id=str(signal_id) if signal_id else None,
        )

    def forward_report(self, *, now: datetime | None = None, ttl_seconds: float = 10.0) -> dict[str, Any]:
        """Laporan uji maju Fase 6 (scoreboard, kalibrasi, drift vs OOS) + aksi drift."""

        current = (now or self._clock()).astimezone(timezone.utc)
        with self._forward_lock:
            cached = self._forward_cache
            if cached is not None and ttl_seconds > 0:
                age = (current - cached[0]).total_seconds()
                if 0 <= age < ttl_seconds:
                    return copy.deepcopy(cached[1])
            settings = self.store.settings
            cfg = settings.forward
            rows: list[dict[str, Any]] = []
            cache: dict[str, Any] = {}
            for doc in self.storage.read_signal_log():
                if not isinstance(doc, dict):
                    continue
                outcome = self.signal_outcome(
                    doc,
                    now=current,
                    cache=cache,
                    bar_limit=int(cfg.bar_limit),
                )
                rows.append(
                    {
                        "signal": doc,
                        "outcome": outcome.get("outcome"),
                        "outcome_detail": outcome.get("outcome_detail"),
                    }
                )
            wf = self.evaluation.latest()
            reports = wf.get("templates") if isinstance(wf, dict) else None
            reports = reports if isinstance(reports, dict) else {}
            template_id = str(settings.strategy.template)
            report = reports.get(template_id)
            if not isinstance(report, dict):
                active_id = wf.get("active_template_id") if isinstance(wf, dict) else None
                if isinstance(active_id, str) and isinstance(reports.get(active_id), dict):
                    template_id = active_id
                    report = reports.get(active_id)
            entry = self._model_entry(template_id)
            acks_reader = getattr(self.storage, "read_acks", None)
            acks: list[dict[str, Any]] = []
            if callable(acks_reader):
                try:
                    acks = acks_reader()
                except Exception:
                    acks = []
            result = build_forward_report(
                rows,
                forward_cfg=cfg,
                oos=extract_oos_reference(report) if isinstance(report, dict) else None,
                template_id=template_id,
                template_version=report.get("template_version") if isinstance(report, dict) else None,
                registry_entry=entry,
                acks=acks,
                now=current,
            )
            drift = result["drift"]
            drift_state = str(drift.get("status") or "")
            if drift_state in ("DRIFT", "OK"):
                try:
                    applied = apply_drift_status(
                        ModelRegistry(self.storage.root),
                        template_id,
                        drift_status=drift_state,
                        reason=str(drift.get("reason") or ""),
                        now=current,
                    )
                except Exception as exc:
                    applied = {"changed": False, "status": None}
                    self.bus.publish(
                        "WARN",
                        "data.warning",
                        f"Registry drift update failed: {type(exc).__name__}: {exc}",
                    )
                if applied.get("status") is not None:
                    result["model"]["status"] = applied["status"]
                    result["model"]["promoted"] = bool(applied.get("promoted"))
                    result["model"]["under_review"] = bool(applied.get("under_review"))
            previous = self._last_forward_status
            if drift_state == "DRIFT" and previous != "DRIFT":
                self.bus.publish(
                    "WARN",
                    "drift.warning",
                    f"Forward drift on {template_id}: {drift.get('reason')}",
                    data={
                        "template_id": template_id,
                        "delta_brier": drift.get("delta_brier"),
                        "oos_brier": drift.get("oos_brier"),
                        "forward_rolling_brier": drift.get("forward_rolling_brier"),
                        "drift_margin": drift.get("drift_margin"),
                        "model_status": result["model"]["status"],
                    },
                )
            elif previous == "DRIFT" and drift_state == "OK" and result["model"].get("promoted"):
                self.bus.publish(
                    "INFO",
                    "model.promoted",
                    f"Model {template_id} drift cleared; status validated and promoted for live overlay.",
                    data={"template_id": template_id, "status": result["model"]["status"]},
                )
            self._last_forward_status = drift_state
            self._forward_cache = (current, result)
            return copy.deepcopy(result)

    def _meta_overlay(
        self,
        *,
        template: Any,
        report: dict[str, Any],
        bars: Sequence[Any],
        candidate: str,
        timeframe: str,
        pip_size: float,
        market_doc: dict[str, Any] | None,
        snapshot: dict[str, Any] | None,
        settings: Any,
        theta_dir: float | None = None,
    ) -> dict[str, Any] | None:
        """Apply the validated meta-label artifact to the live candidate (Phase 4)."""

        ml = report.get("ml") if isinstance(report, dict) else None
        if not isinstance(ml, dict) or not ml.get("trained"):
            return None
        loader = getattr(self.evaluation, "load_meta_artifact", None)
        pipeline = None
        if callable(loader):
            try:
                pipeline = loader(template.id)
            except Exception:
                pipeline = None
        if pipeline is None:
            return None
        names = list(getattr(pipeline, "feature_names", []) or [])
        if not names or names[-1] != "candidate_dir":
            return None
        base_names = names[:-1]
        try:
            closes = [float(b.close) for b in bars]
            kf = KalmanTrend(
                q_level=float(settings.market_state.kalman_q_level),
                q_slope=float(settings.market_state.kalman_q_slope),
                r_obs=float(settings.market_state.kalman_r_obs),
                z_threshold=float(settings.market_state.kalman_z_threshold),
            )
            kalman = kf.run(np.asarray(closes, dtype=float), pip_size)
            features = build_price_features(
                bars,
                pip_size=pip_size,
                timeframe_minutes=tf_minutes(timeframe),
                kalman_z=[float(v) for v in kalman["z_series"]],
                kalman_slope=[float(v) for v in kalman["slope_series"]],
                params=dict(template.baseline.params),
            )
            if not features:
                return None
            row = features[-1]
            attach_l1_snapshot(row, market_doc)
            indicators = snapshot.get("indicators") if isinstance(snapshot, dict) else None
            if isinstance(indicators, list):
                attach_ea_features(row, indicators)
            X = build_model_matrix([row], [candidate], base_names)
            p_arr, sigma_arr = pipeline.predict_with_uncertainty(X)
            p_meta = float(np.atleast_1d(p_arr)[0])
            sigma = float(np.atleast_1d(sigma_arr)[0])
        except Exception:
            return None
        q = ml.get("q_opposite") or {}
        q_opp = float(q.get(candidate, 0.5))
        q_opp = min(max(q_opp, 0.0), 1.0)
        if candidate == "UP":
            probs = {"up": p_meta, "down": (1.0 - p_meta) * q_opp, "neutral": (1.0 - p_meta) * (1.0 - q_opp)}
        else:
            probs = {"up": (1.0 - p_meta) * q_opp, "down": p_meta, "neutral": (1.0 - p_meta) * (1.0 - q_opp)}
        theta = float(theta_dir) if theta_dir is not None else float(template.decision.theta_dir)
        rounded_probs = _round_probs(probs)
        p_dir = rounded_probs["up" if candidate == "UP" else "down"]
        direction = candidate if p_dir >= theta else "UNCERTAIN"
        try:
            importance = pipeline.feature_importance
            top = top_feature_reasons(importance, limit=2)
            importance_doc = {k: round(float(v), 6) for k, v in importance.items()}
        except Exception:
            top = []
            importance_doc = {}
        return {
            "model_id": pipeline.model_id,
            "model_version": MODEL_VERSION,
            "implementation": pipeline.implementation,
            "calibration": pipeline.calibration_method,
            "p_meta": round(p_meta, 4),
            "sigma": round(sigma, 4),
            "confidence": round(confidence_from_sigma(sigma), 4),
            "probability": rounded_probs,
            "direction": direction,
            "theta_dir": round(theta, 4),
            "passes_theta_dir": bool(p_dir >= theta),
            "probability_source": "meta_model_per_bar",
            "top_reasons": top,
            "feature_importance": importance_doc,
            "features_version": FEATURES_VERSION,
        }

    def _template_overlay(
        self,
        *,
        template: Any,
        symbol: str,
        timeframe: str,
        bar_close: datetime,
        tf_seconds: int,
        pip_size: float,
        spread_pips: float,
        settings: Any,
        market_doc: dict[str, Any] | None,
        snapshot: dict[str, Any] | None = None,
        theta_dir: float | None = None,
    ) -> dict[str, Any]:
        """Baseline+probability overlay; falls back to vol_regime_only unless VALIDATED."""

        effective_theta = float(theta_dir) if theta_dir is not None else float(template.decision.theta_dir)
        overlay: dict[str, Any] = {
            "validated": False,
            "verdict": "NOT_EVALUATED",
            "candidate": "NONE",
            "direction": "UNCERTAIN",
            "probability": {"up": 0.5, "down": 0.5, "neutral": 0.0},
            "confidence": 0.0,
            "ev_net": None,
            "ev_net_pips": None,
            "p_tp_before_sl": None,
            "expected_move": {"pips": 0.0, "atr_ratio": 0.0},
            "model_id": PHASE0_MODEL_ID,
            "model_version": PHASE0_MODEL_VERSION,
            "probability_source": "fallback_base_rate",
            "probability_diagnostics": {
                "source": "fallback_base_rate",
                "theta_dir": round(effective_theta, 4),
                "p_meta": None,
                "p_fav": None,
                "passes_theta_dir": False,
                "meta_skipped_reason": None,
            },
        }
        policy = str(getattr(getattr(settings, "strategy", None), "signal_policy", SIGNAL_POLICY_VALIDATED_ONLY) or SIGNAL_POLICY_VALIDATED_ONLY)
        provisional_mode = policy == SIGNAL_POLICY_PROVISIONAL
        overlay["signal_policy"] = policy
        overlay["provisional"] = False
        overlay["provisional_label"] = None
        latest = self.evaluation.latest()
        report = (latest.get("templates") or {}).get(template.id) if isinstance(latest, dict) else None
        verdict = report.get("verdict") if isinstance(report, dict) else None
        overlay["verdict"] = str(verdict) if verdict else "NOT_EVALUATED"
        blockers: list[str] = []
        if isinstance(report, dict):
            gate = report.get("release_gate") if isinstance(report.get("release_gate"), dict) else {}
            failed = gate.get("failed_criteria")
            if not isinstance(failed, list):
                failed = [c for c in (gate.get("criteria") or []) if isinstance(c, dict) and not c.get("passed")]
            overlay["failed_criteria"] = [
                {
                    "id": c.get("id"),
                    "label": c.get("label") or c.get("id"),
                    "actual": c.get("actual"),
                    "comparator": c.get("comparator"),
                    "threshold": c.get("threshold"),
                    "scope": c.get("scope"),
                    "note": c.get("note"),
                }
                for c in failed
                if isinstance(c, dict)
            ]
            overlay["insufficient_reasons"] = list(gate.get("insufficient_reasons") or [])
        else:
            overlay["failed_criteria"] = []
            overlay["insufficient_reasons"] = []
        if self.model_under_review(template.id):
            overlay["verdict"] = "UNDER_REVIEW"
            overlay["blockers"] = ["model is under review"]
            return overlay
        if not isinstance(report, dict):
            blockers.append("no walk-forward report for this template")
        else:
            if verdict != "VALIDATED":
                blockers.append(f"release-gate verdict is {overlay['verdict']}")
            if report.get("template_version") != template.version:
                blockers.append(
                    f"report template version {report.get('template_version')} != active {template.version}"
                )
            if report.get("symbol") != symbol:
                blockers.append(f"report symbol {report.get('symbol')} != active {symbol}")
            if report.get("timeframe") != timeframe:
                blockers.append(f"report timeframe {report.get('timeframe')} != active {timeframe}")
        baseline_supported = template.baseline.type in VALIDATED_BASELINES
        if not baseline_supported:
            blockers.append(f"baseline type {template.baseline.type} is not directional-validated")
        if pip_size <= 0:
            blockers.append("pip size is not positive")
        overlay["blockers"] = blockers
        if blockers and not provisional_mode:
            return overlay
        if not baseline_supported or pip_size <= 0:
            return overlay
        history = self.bar_store.get_bars(symbol, timeframe, limit=1200)
        bars = [b for b in history if b.open_time_utc + timedelta(seconds=tf_seconds) <= bar_close]
        if len(bars) < 20:
            overlay["blockers"] = [f"only {len(bars)} closed bars available (need 20)"]
            return overlay
        candidates = baseline_directions(template, bars, settings.market_state, pip_size=pip_size)
        candidate = candidates[-1]
        if blockers:
            # Policy directional_provisional: baseline direction may leave without a
            # VALIDATED report, always labelled PROVISIONAL with the raw probability/EV.
            overlay["provisional"] = True
            overlay["provisional_label"] = PROVISIONAL_LABEL
        else:
            overlay["validated"] = True
        overlay["candidate"] = candidate
        overlay["model_id"] = f"baseline_{template.baseline.type}"
        overlay["model_version"] = template.version

        closes = [float(b.close) for b in bars]
        highs = [float(b.high) for b in bars]
        lows = [float(b.low) for b in bars]
        atr14 = atr_series(highs, lows, closes, 14)
        atr50 = atr_series(highs, lows, closes, 50)
        atr_ratio = 0.0
        atr_pips = 0.0
        if atr14[-1] is not None:
            atr_pips = float(atr14[-1]) / pip_size
            if atr50[-1] is not None and float(atr50[-1]) > 0:
                atr_ratio = float(atr14[-1]) / float(atr50[-1])

        report_doc = report if isinstance(report, dict) else {}
        live = report_doc.get("probabilities_for_live") or {}
        if candidate in ("UP", "DOWN"):
            probs_doc = live.get(candidate) if isinstance(live, dict) else None
            used_fallback_probs = not isinstance(probs_doc, dict) or not probs_doc
            if used_fallback_probs:
                base_doc = (live.get("base") if isinstance(live, dict) else None) or {}
                probs_doc = {
                    "up": base_doc.get("up", 0.5),
                    "down": base_doc.get("down", 0.5),
                    "neutral": base_doc.get("neutral", 0.0),
                }
            try:
                up = max(0.0, float(probs_doc.get("up", 1.0 / 3.0)))
                down = max(0.0, float(probs_doc.get("down", 1.0 / 3.0)))
                neutral = max(0.0, float(probs_doc.get("neutral", 1.0 / 3.0)))
            except (TypeError, ValueError):
                up = down = neutral = 1.0 / 3.0
            probs = _round_probs({"up": up, "down": down, "neutral": neutral})
            direction = candidate
            confidence_value = max(probs["up"], probs["down"])
            ml_info = SignalEngine._meta_overlay(
                self,
                template=template,
                report=report_doc,
                bars=bars,
                candidate=candidate,
                timeframe=timeframe,
                pip_size=pip_size,
                market_doc=market_doc,
                snapshot=snapshot,
                settings=settings,
                theta_dir=effective_theta,
            )
            meta_skipped_reason: str | None = None
            probability_source = "fallback_base_rate" if used_fallback_probs else "oos_conditional_frequency"
            if ml_info is not None:
                probs = dict(ml_info["probability"])
                direction = str(ml_info["direction"])
                confidence_value = float(ml_info["confidence"])
                probability_source = str(ml_info.get("probability_source") or "meta_model_per_bar")
                overlay["model_id"] = str(ml_info["model_id"])
                overlay["model_version"] = str(ml_info["model_version"])
                overlay["ml"] = ml_info
            else:
                ml_block = report_doc.get("ml") if isinstance(report_doc.get("ml"), dict) else {}
                if not report_doc:
                    meta_skipped_reason = "no_walk_forward_report"
                elif not ml_block.get("trained"):
                    meta_skipped_reason = "ml_not_trained"
                else:
                    meta_skipped_reason = "meta_artifact_or_features_unavailable"
            p_fav = probs["up"] if candidate == "UP" else probs["down"]
            p_adv = probs["down"] if candidate == "UP" else probs["up"]
            overlay["probability_source"] = probability_source
            overlay["probability_diagnostics"] = {
                "source": probability_source,
                "theta_dir": round(effective_theta, 4),
                "p_meta": (float(ml_info["p_meta"]) if ml_info is not None else None),
                "p_fav": round(p_fav, 4),
                "passes_theta_dir": bool(p_fav >= effective_theta),
                "meta_skipped_reason": meta_skipped_reason,
            }
            tp_pips = float(template.labeling.k_tp) * atr_pips
            sl_pips = float(template.labeling.k_sl) * atr_pips
            gross = p_fav * tp_pips - p_adv * sl_pips
            tf_minutes_value = max(float(tf_seconds) / 60.0, 1e-6)
            try:
                profile_doc = self.profile.build(now=bar_close)
            except Exception:
                profile_doc = None
            cost_pips = estimate_cost_pips(
                spread_pips=float(spread_pips),
                snapshot=snapshot,
                profile_doc=profile_doc,
                settings=settings,
                direction=candidate,
                horizon_bars=int(settings.symbol.horizon_bars),
                tf_minutes=tf_minutes_value,
                pip_size=pip_size,
            )
            ev_net_pips = gross - cost_pips
            sigma_pips = 0.0
            if market_doc and market_doc.get("volatility"):
                sigma_pips = float(market_doc["volatility"].get("forecast_sigma_pips") or 0.0)
            overlay.update(
                direction=direction,
                probability=probs,
                confidence=round(confidence_value, 4),
                p_tp_before_sl=round(p_fav, 4),
                ev_net_pips=round(ev_net_pips, 4),
                ev_net={
                    "pips": round(ev_net_pips, 4),
                    "cost_pips": round(cost_pips, 4),
                    "gross_pips": round(gross, 4),
                },
                expected_move={
                    "pips": round(sigma_pips if sigma_pips > 0 else atr_pips, 4),
                    "atr_ratio": round(atr_ratio, 4),
                },
            )
        else:
            base = live.get("NONE") or live.get("base") or {}
            try:
                up = max(0.0, float(base.get("up", 0.5)))
                down = max(0.0, float(base.get("down", 0.5)))
                neutral = max(0.0, float(base.get("neutral", 0.0)))
            except (TypeError, ValueError):
                up, down, neutral = 0.5, 0.5, 0.0
            overlay["probability"] = _round_probs({"up": up, "down": down, "neutral": neutral})
            overlay["probability_source"] = "base_rate"
            overlay["probability_diagnostics"] = {
                "source": "base_rate",
                "theta_dir": round(effective_theta, 4),
                "p_meta": None,
                "p_fav": None,
                "passes_theta_dir": False,
                "meta_skipped_reason": None,
            }
        return overlay

    def _compute_market_state(
        self,
        *,
        symbol: str,
        timeframe: str,
        bar_close: datetime,
        tf_seconds: int,
        pip_size: float,
        settings: Any,
        now: datetime,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        cfg = settings.market_state
        bar_close_iso = format_utc(bar_close)
        fingerprint = _settings_fingerprint(cfg)
        cached = self.market_state_store.get_state(symbol, timeframe, bar_close_iso)
        bars: list[Any] | None = None
        if cached is not None and cached.get("diagnostics", {}).get("settings_fingerprint") == fingerprint:
            state_doc = cached
        else:
            limit = max(cfg.garch_window_bars, cfg.hmm_window_bars, cfg.kalman_window_bars) + 5
            history = self.bar_store.get_bars(symbol, timeframe, limit=limit)
            bars = [
                bar
                for bar in history
                if bar.open_time_utc + timedelta(seconds=tf_seconds) <= bar_close
            ]
            if len(bars) < cfg.garch_min_observations:
                state_doc = None
            else:
                state_doc = MarketStateAnalyzer(cfg).analyze(
                    bars,
                    symbol=symbol,
                    timeframe=timeframe,
                    pip_size=pip_size,
                    horizon_bars=settings.symbol.horizon_bars,
                    generated_utc=now,
                )
                self.market_state_store.write_state(state_doc)

        evaluation_doc: dict[str, Any] | None = None
        if state_doc is not None:
            cached_eval = self.market_state_store.get_evaluation(symbol, timeframe, bar_close_iso)
            if cached_eval is not None and cached_eval.get("settings_fingerprint") == fingerprint:
                evaluation_doc = cached_eval
            else:
                if bars is None:
                    limit = max(cfg.garch_window_bars, cfg.hmm_window_bars, cfg.kalman_window_bars) + 5
                    history = self.bar_store.get_bars(symbol, timeframe, limit=limit)
                    bars = [
                        bar
                        for bar in history
                        if bar.open_time_utc + timedelta(seconds=tf_seconds) <= bar_close
                    ]
                evaluation_doc = MarketStateAnalyzer(cfg).evaluate(
                    bars,
                    symbol=symbol,
                    timeframe=timeframe,
                    generated_utc=now,
                )
                self.market_state_store.write_evaluation(evaluation_doc)
        with self._state_lock:
            self._last_market_state = state_doc
            self._last_evaluation = evaluation_doc
        return state_doc, evaluation_doc

    def broker_profile(self, now: datetime | None = None) -> dict[str, Any]:
        return self.profile.build(now=now)

    def set_broker_overrides(self, payload: Any, now: datetime | None = None) -> dict[str, Any]:
        doc = self.profile.set_overrides(payload, now=now)
        self.bus.publish("INFO", "status.changed", "Broker profile override updated via WebUI.")
        return doc

    def quality_summary(self, now: datetime | None = None) -> dict[str, Any]:
        now = (now or self._clock()).astimezone(timezone.utc)
        settings = self.store.settings
        symbol = settings.symbol.symbol
        timeframe = settings.symbol.timeframe
        broker_symbol = f"{symbol}{settings.symbol.broker_suffix}"
        stats = self.bar_store.stats(symbol, timeframe)
        return {
            "updated_utc": format_utc(now),
            "feed": self.feed.name,
            "connected": bool(self.feed.is_connected()),
            "active": {
                "symbol": symbol,
                "broker_symbol": broker_symbol,
                "timeframe": timeframe,
                "bars_required": settings.symbol.bars_required,
                "backfill_bars": settings.symbol.backfill_bars,
                "horizon_bars": settings.symbol.horizon_bars,
            },
            "history_quality": stats,
            "last_sync": self.last_sync(),
            "last_data_quality": self.last_data_quality(),
            "last_market": self.last_market(),
            "last_status": self.last_status(),
            "last_cycle_utc": format_utc(self._last_cycle_utc) if self._last_cycle_utc else None,
            "series": self.bar_store.list_files(),
        }

    def _sync_bars(self, symbol: str, timeframe: str, now: datetime, settings: Any) -> dict[str, Any]:
        """Backfill penuh sekali per seri, lalu incremental idempoten ke BarStore."""

        existing = self.bar_store.count(symbol, timeframe)
        if existing == 0:
            wanted = int(settings.symbol.backfill_bars)
            mode = "backfill"
        else:
            wanted = 3
            mode = "incremental"
        try:
            bars = self.feed.get_bars(symbol, timeframe, limit=wanted)
        except Exception as exc:
            self.bus.publish(
                "WARN",
                "data.warning",
                f"Feed fetch failed for {symbol}/{timeframe}: {type(exc).__name__}: {exc}",
                symbol=symbol,
                timeframe=timeframe,
            )
            return {"mode": mode, "fetched": 0, "inserted": 0, "duplicates": 0, "error": type(exc).__name__}
        result = self.bar_store.upsert(symbol, timeframe, list(bars), now=now)
        return {
            "mode": mode,
            "fetched": len(bars),
            "inserted": int(result["inserted"]),
            "duplicates": int(result["duplicates"]),
            "total": int(result["total"]),
        }

    # ----------------------------------------------------------------- compute
    def compute_once(self, now: datetime | None = None, trigger: str = "recompute") -> dict[str, Any]:
        """Hitung satu sinyal stub untuk bar terakhir yang closed (deterministik).

        trigger: "scheduler" | "recompute" (mempengaruhi event bar.closed saja).
        """

        with self._compute_lock:
            started_perf = time.perf_counter()
            now = (now or self._clock()).astimezone(timezone.utc)
            settings = self.store.settings
            template = self.store.registry.get(settings.strategy.template)
            if template.baseline.type not in ("vol_regime_only", *VALIDATED_BASELINES):
                raise RuntimeError(
                    f"baseline '{template.baseline.type}' is not implemented"
                )

            symbol = settings.symbol.symbol
            timeframe = settings.symbol.timeframe
            tf_min = tf_minutes(timeframe)
            tf_seconds = tf_min * 60
            broker_symbol = f"{symbol}{settings.symbol.broker_suffix}"
            risk = settings.risk
            decision_cfg = settings.decision

            ea_online = self.ea.is_online(now)
            snapshot = self.ea.latest_snapshot()
            windows, sessions_source, gmt_offset = resolve_sessions(self.store, snapshot, symbol, broker_symbol)
            bar_offset = gmt_offset if getattr(self.feed, "broker_aligned", False) else 0
            bar_close = expected_bar_close(now, tf_seconds, bar_offset)
            bar_open = bar_close - timedelta(seconds=tf_seconds)
            market_open = is_market_open(now, windows, gmt_offset)

            # ---------------------------------------------------- data quality
            if hasattr(self.feed, "set_gmt_offset"):
                try:
                    self.feed.set_gmt_offset(gmt_offset)
                except Exception:
                    pass
            connected = self.feed.is_connected()
            sync_info: dict[str, Any] = {"mode": "none", "fetched": 0, "inserted": 0, "duplicates": 0}
            if connected:
                sync_info = self._sync_bars(symbol, timeframe, now, settings)
            self._last_sync = dict(sync_info)
            history = self.bar_store.stats(symbol, timeframe)
            bars_available = int(history["bars"]) if connected else 0
            bars_required = settings.symbol.bars_required
            last_bar: Bar | None = None
            fresh = False
            age_seconds = max(0.0, (now - bar_close).total_seconds())
            if connected:
                tail = self.bar_store.get_bars(symbol, timeframe, limit=1)
                if tail:
                    last_bar = tail[-1]
                    last_close = last_bar.open_time_utc + timedelta(seconds=tf_seconds)
                    if abs((last_close - bar_close).total_seconds()) <= 1.0:
                        fresh = True
                    else:
                        trading_close = latest_trading_bar_close(
                            bar_close, tf_seconds, bar_offset, windows
                        )
                        too_old = (trading_close - last_close).total_seconds() > tf_seconds + 1.0
                        too_new = (last_close - bar_close).total_seconds() > 1.0
                        fresh = not too_old and not too_new
                    fresh = fresh and age_seconds <= 2 * tf_seconds

            spread_pips = float(self.feed.spread_pips(symbol))
            pip_size = 0.0
            if snapshot is not None and ea_online:
                try:
                    snap_sym = str(snapshot["symbol"]["name"])
                    if snap_sym in (symbol, broker_symbol):
                        digits = int(snapshot["symbol"]["digits"])
                        point = float(snapshot["symbol"]["point"])
                        pip = pip_size_from_point(point, digits)
                        bid = float(snapshot["chart"]["bid"])
                        ask = float(snapshot["chart"]["ask"])
                        if pip > 0 and ask >= bid:
                            spread_pips = (ask - bid) / pip
                            pip_size = pip
                except (KeyError, TypeError, ValueError, ZeroDivisionError):
                    pass
            if pip_size <= 0:
                feed_digits = int(getattr(self.feed, "digits", 2))
                feed_point = float(getattr(self.feed, "point", 0.01))
                pip_size = pip_size_from_point(feed_point, feed_digits) if feed_point > 0 else 0.0001
            spread_pips = round(max(0.0, spread_pips), 2)
            spread_ok = spread_pips <= risk.spread_max_pips
            closed_bars: list[Bar] = []
            if connected:
                raw_bars = self.bar_store.get_bars(symbol, timeframe, limit=300)
                closed_bars = [
                    b for b in raw_bars if b.open_time_utc + timedelta(seconds=tf_seconds) <= bar_close
                ]
            atr_pips, atr_ratio = atr_stats_from_bars(closed_bars, pip_size=pip_size) if pip_size > 0 else (0.0, None)
            if snapshot is not None:
                self.profile.record_snapshot(snapshot, now)
            self.profile.record_spread(now, spread_pips)

            # ------------------------------------------------- L1 market state
            market_doc: dict[str, Any] | None = None
            if connected and pip_size > 0:
                try:
                    market_doc, _ = self._compute_market_state(
                        symbol=symbol,
                        timeframe=timeframe,
                        bar_close=bar_close,
                        tf_seconds=tf_seconds,
                        pip_size=pip_size,
                        settings=settings,
                        now=now,
                    )
                except Exception as exc:
                    self.bus.publish(
                        "WARN",
                        "market_state.failed",
                        f"L1 market state failed: {type(exc).__name__}: {exc}",
                        symbol=symbol,
                        timeframe=timeframe,
                    )
                    market_doc = None

            missing: list[str] = []
            if not connected:
                missing.append("mt5_disconnected")
            if connected and bars_available < bars_required:
                missing.append("bars_below_required")
            if connected and not fresh:
                missing.append("stale_bar")
            if not ea_online:
                missing.append("ea_offline")

            # ---------------------------------------------------- status gating
            status_reasons: list[str] = []
            if not market_open:
                status = "MARKET_CLOSED"
                status_reasons.append(
                    f"Market closed: {symbol} is outside its trading sessions at {format_utc(now)} UTC "
                    f"({sessions_source} schedule, broker offset {format_offset(gmt_offset)})."
                )
            else:
                insufficient: list[str] = []
                if not connected:
                    insufficient.append("MT5 data feed is not connected.")
                if connected and bars_available < bars_required:
                    insufficient.append(f"Only {bars_available} bars available; {bars_required} required.")
                if connected and not fresh:
                    insufficient.append(
                        f"Latest closed bar is stale for {format_utc(bar_close)} UTC "
                        f"(data age {age_seconds:.1f}s)."
                    )
                if not ea_online:
                    insufficient.append("EA Connector is offline or its heartbeat/snapshot is stale.")
                if insufficient:
                    status = "INSUFFICIENT_DATA"
                    status_reasons = insufficient
                else:
                    throttle: list[str] = []
                    if not spread_ok:
                        throttle.append(
                            f"Spread {spread_pips:.2f} pips exceeds limit {risk.spread_max_pips:.2f} pips."
                        )
                    last_directional = self.storage.last_directional_bar_close(symbol, timeframe, template.id)
                    if last_directional is not None and decision_cfg.cooldown_bars > 0:
                        bars_since = (bar_close - last_directional).total_seconds() / tf_seconds
                        if 0 <= bars_since < decision_cfg.cooldown_bars:
                            remaining = int(decision_cfg.cooldown_bars - bars_since)
                            throttle.append(
                                f"Cooldown active: {remaining} bar(s) remaining after the last directional signal."
                            )
                    if atr_ratio is not None and not (risk.vol_min_ratio <= atr_ratio <= risk.vol_max_ratio):
                        throttle.append(
                            f"Volatility ratio ATR14/ATR50 {atr_ratio:.2f} is outside the allowed band "
                            f"[{risk.vol_min_ratio:.2f}, {risk.vol_max_ratio:.2f}]."
                        )
                    if throttle:
                        status = "WAIT_THROTTLE"
                        status_reasons = throttle
                    else:
                        status = "OK"
                        status_reasons = ["All status gates passed."]

            # -------------------------------- L1 state + L2 template overlay
            trend_regime = str(market_doc.get("trend_regime") or "NEUTRAL") if market_doc else "NEUTRAL"
            if trend_regime not in ("BULLISH", "BEARISH", "NEUTRAL"):
                trend_regime = "NEUTRAL"
            overlay: dict[str, Any] = {
                "validated": False,
                "verdict": "NOT_EVALUATED",
                "candidate": "NONE",
                "direction": "UNCERTAIN",
                "probability": {"up": 0.5, "down": 0.5, "neutral": 0.0},
                "confidence": 0.0,
                "ev_net": None,
                "ev_net_pips": None,
                "p_tp_before_sl": None,
                "expected_move": {"pips": 0.0, "atr_ratio": 0.0},
                "model_id": PHASE0_MODEL_ID,
                "model_version": PHASE0_MODEL_VERSION,
                "signal_policy": str(
                    getattr(getattr(settings, "strategy", None), "signal_policy", SIGNAL_POLICY_VALIDATED_ONLY)
                    or SIGNAL_POLICY_VALIDATED_ONLY
                ),
                "provisional": False,
                "provisional_label": None,
            }
            if status == "OK":
                overlay = self._template_overlay(
                    template=template,
                    symbol=symbol,
                    timeframe=timeframe,
                    bar_close=bar_close,
                    tf_seconds=tf_seconds,
                    pip_size=pip_size,
                    spread_pips=spread_pips,
                    settings=settings,
                    market_doc=market_doc,
                    snapshot=snapshot,
                    theta_dir=decision_cfg.theta_dir,
                )
            probability = dict(overlay["probability"])
            confidence = float(overlay["confidence"])
            direction = str(overlay["direction"])
            risk_assessment: RiskAssessment | None = None
            if status == "OK":
                sigma_h = 0.0
                if market_doc is not None and isinstance(market_doc.get("volatility"), dict):
                    sigma_h = float(market_doc["volatility"].get("forecast_sigma_pips") or 0.0)
                try:
                    profile_doc = self.profile.build(now=now)
                except Exception:
                    profile_doc = None
                try:
                    risk_assessment = evaluate_risk(
                        direction=direction,
                        template=template,
                        settings=settings,
                        snapshot=snapshot if (snapshot is not None and ea_online) else None,
                        profile_doc=profile_doc,
                        bars=closed_bars,
                        symbol=symbol,
                        broker_symbol=broker_symbol,
                        pip_size=pip_size,
                        spread_pips=spread_pips,
                        sigma_horizon_pips=sigma_h,
                        horizon_bars=settings.symbol.horizon_bars,
                        tf_minutes=float(tf_min),
                    )
                except Exception as exc:
                    risk_assessment = RiskAssessment(
                        risk=None,
                        allowed=False,
                        gate_reasons=[f"Risk layer failed: {type(exc).__name__}: {exc}."],
                    )
            risk_doc = risk_assessment.risk if risk_assessment is not None else None
            risk_layer_allow = bool(risk_assessment and risk_assessment.allowed and risk_doc is not None)
            provisional = bool(overlay.get("provisional"))
            provisional_label = overlay.get("provisional_label") if provisional else None
            verdict_message = None
            if status == "OK" and not overlay.get("validated") and not provisional:
                overlay_detail = "; ".join(str(b) for b in (overlay.get("blockers") or []))
                verdict_message = (
                    f"Release-gate verdict is {overlay.get('verdict')}; template is not validated."
                    + (f" {overlay_detail}." if overlay_detail else "")
                )
            decision = derive_decision(
                status=status,
                trend_regime=trend_regime,
                direction=direction,
                probability=probability,
                confidence=confidence,
                ev_net_pips=overlay["ev_net_pips"],
                risk_layer_allow=risk_layer_allow,
                theta_dir=decision_cfg.theta_dir,
                theta_ev_pips=decision_cfg.theta_ev_pips,
                candidate=(overlay.get("candidate") if status == "OK" else None),
                stale_bar=("stale_bar" in missing),
                verdict_blocked=bool(status == "OK" and not overlay.get("validated") and not provisional),
                verdict_message=verdict_message,
            )
            prob_diag = overlay.get("probability_diagnostics") or {
                "source": "fallback_base_rate",
                "theta_dir": round(float(decision_cfg.theta_dir), 4),
                "p_meta": None,
                "p_fav": None,
                "passes_theta_dir": False,
                "meta_skipped_reason": None,
            }

            if status == "OK":
                if overlay["validated"]:
                    if overlay["candidate"] in ("UP", "DOWN"):
                        reasons = [
                            f"Template {template.id}@{template.version} is VALIDATED by the walk-forward release gate; "
                            f"baseline candidate {overlay['candidate']} with p_fav={overlay['p_tp_before_sl']:.2f} "
                            f"and EV_net={overlay['ev_net_pips']:.2f} pips.",
                        ]
                    else:
                        reasons = [
                            f"Template {template.id}@{template.version} is VALIDATED by the walk-forward release gate; "
                            "the baseline rule returned NONE on this bar.",
                        ]
                elif provisional:
                    if overlay["candidate"] in ("UP", "DOWN"):
                        reasons = [
                            f"{PROVISIONAL_LABEL}: template {template.id}@{template.version} release-gate "
                            f"verdict is {overlay['verdict']}; baseline candidate {overlay['candidate']} with "
                            f"p_fav={overlay['p_tp_before_sl']:.2f} and EV_net={overlay['ev_net_pips']:.2f} pips, "
                            "reported as-is.",
                        ]
                    else:
                        reasons = [
                            f"{PROVISIONAL_LABEL}: template {template.id}@{template.version} release-gate "
                            f"verdict is {overlay['verdict']}; the baseline rule returned NONE on this bar.",
                        ]
                    for blocker in overlay.get("blockers") or []:
                        reasons.append(f"Provisional basis: {blocker}.")
                    for failed in overlay.get("failed_criteria") or []:
                        reasons.append(
                            f"Failed criterion {failed.get('label') or failed.get('id')}: "
                            f"actual {failed.get('actual')} rule {failed.get('comparator')} {failed.get('threshold')}"
                            + (f" ({failed.get('note')})" if failed.get("note") else "")
                            + "."
                        )
                else:
                    reasons = [
                        f"Template {template.id}@{template.version} release-gate verdict is {overlay['verdict']}; "
                        "the engine runs the vol_regime_only fallback (no directional signals).",
                        f"Probability is an uninformative base rate (up={probability['up']:.2f}, "
                        f"down={probability['down']:.2f}); direction is UNCERTAIN.",
                    ]
                    for failed in overlay.get("failed_criteria") or []:
                        reasons.append(
                            f"Failed criterion {failed.get('label') or failed.get('id')}: "
                            f"actual {failed.get('actual')} rule {failed.get('comparator')} {failed.get('threshold')}"
                            + (f" ({failed.get('note')})" if failed.get("note") else "")
                            + "."
                        )
                    for detail in overlay.get("insufficient_reasons") or []:
                        reasons.append(f"Insufficient data: {detail}")
                    for blocker in overlay.get("blockers") or []:
                        reasons.append(f"Directional gate blocked: {blocker}.")
                reasons.append(
                    f"Spread {spread_pips:.2f} pips is within the {risk.spread_max_pips:.2f} pips limit; "
                    f"{bars_available} bars available (required {bars_required})."
                )
                ml_info = overlay.get("ml")
                if isinstance(ml_info, dict):
                    reasons.append(
                        f"Meta-label {ml_info.get('implementation')} model {ml_info.get('model_id')} "
                        f"({ml_info.get('calibration')} calibration): p_meta={ml_info.get('p_meta')}, "
                        f"sigma={ml_info.get('sigma')}, confidence={ml_info.get('confidence')}; "
                        f"direction {ml_info.get('direction')} at theta_dir={ml_info.get('theta_dir', template.decision.theta_dir)} "
                        f"({'passes' if ml_info.get('passes_theta_dir') else 'below'} theta_dir)."
                    )
                    for extra in (ml_info.get("top_reasons") or []):
                        reasons.append(f"Meta-label driver: {extra}")
                if market_doc is not None and market_doc.get("volatility") and market_doc.get("regime"):
                    vol = market_doc["volatility"]
                    reg = market_doc["regime"]
                    trend = market_doc.get("trend") or {}
                    reasons.append(
                        f"L1 state: {vol['method']} sigma {vol['forecast_sigma_pips']:.2f} pips over "
                        f"{vol['horizon_bars']} bars; regime {reg['label']} "
                        f"(calm={reg['calm']:.2f}, active={reg['active']:.2f}, stress={reg['stress']:.2f}); "
                        f"Kalman trend {trend_regime} (z={float(trend.get('z_score', 0.0)):.2f})."
                    )
                else:
                    reasons.append("L1 market state unavailable: not enough closed bars for model fits.")
                if risk_assessment is not None and risk_doc is not None:
                    reasons.append(
                        f"Risk layer ({risk_assessment.details.get('paths')} MC paths, seed "
                        f"{risk_assessment.details.get('seed')}): lot {risk_doc['suggested_lot']:.2f}, "
                        f"SL {risk_doc['stop_distance_pips']:.1f} pips, TP {risk_doc['take_profit_pips']:.1f} pips, "
                        f"P(DD breach)={risk_doc['p_drawdown_breach']:.2%}, "
                        f"ES95={risk_doc['expected_shortfall_pips']:.1f} pips (advisory)."
                    )
                if risk_assessment is not None:
                    reasons.extend(risk_assessment.gate_reasons)
                else:
                    reasons.append("Risk layer unavailable; directional signals are blocked by the risk gate.")
            else:
                reasons = list(status_reasons) + [
                    "No directional signal is emitted while the status gate is not OK."
                ]
            reasons = reasons[:5]

            # ------------------------------------------------------- identity
            bar_close_iso = format_utc(bar_close)
            idempotency_key = (
                f"{symbol}|{timeframe}|{bar_close_iso}|{template.id}@{template.version}|"
                f"{overlay['model_id']}@{overlay['model_version']}"
            )
            id_hash = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:8]
            signal_id = f"{symbol}-{timeframe}-{bar_close_iso}-{id_hash}"

            horizon_bars = settings.symbol.horizon_bars
            horizon_minutes = horizon_bars * tf_min
            expires_at = bar_close + timedelta(minutes=horizon_minutes)
            broker_time = (bar_close + timedelta(minutes=gmt_offset)).strftime("%Y-%m-%dT%H:%M:%S") + format_offset(gmt_offset)

            last_bar_iso = format_utc(last_bar.open_time_utc) if last_bar is not None else "none"
            identity = (
                f"{symbol}|{timeframe}|bars={bars_available}|last_bar_open={last_bar_iso}|"
                f"features={PHASE3_FEATURES_VERSION}|template={template.id}@{template.version}|"
                f"verdict={overlay['verdict']}"
            )
            data_hash = "sha256:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()

            data_quality = {
                "fresh": fresh,
                "age_seconds": round(age_seconds, 3),
                "bars_available": bars_available,
                "bars_required": bars_required,
                "missing": missing,
                "spread_pips": spread_pips,
                "spread_ok": spread_ok,
                "ea_online": ea_online,
            }

            latency_ms = round((time.perf_counter() - started_perf) * 1000.0, 2)
            signal_doc: dict[str, Any] = {
                "schema_version": SCHEMA_VERSION,
                "id": signal_id,
                "idempotency_key": idempotency_key,
                "symbol": symbol,
                "broker_symbol": broker_symbol,
                "timeframe": timeframe,
                "as_of_bar_open_utc": format_utc(bar_open),
                "as_of_bar_close_utc": bar_close_iso,
                "broker_time": broker_time,
                "generated_utc": format_utc(now),
                "horizon_bars": horizon_bars,
                "horizon_minutes": horizon_minutes,
                "expires_at_utc": format_utc(expires_at),
                "preset": {
                    "template_id": template.id,
                    "template_version": template.version,
                    "model_id": overlay["model_id"],
                    "model_version": overlay["model_version"],
                },
                "status": decision.status,
                "status_reasons": status_reasons,
                "trend_regime": decision.trend_regime,
                "direction": decision.direction,
                "probability": decision.probability,
                "confidence": decision.confidence,
                "action": decision.action,
                "action_label": decision.action_label,
                "gate": decision.gate,
                "verdict": overlay.get("verdict") or "NOT_EVALUATED",
                "signal_policy": overlay.get("signal_policy") or SIGNAL_POLICY_VALIDATED_ONLY,
                "provisional": provisional,
                "provisional_label": provisional_label,
                "blockers": [dict(b) for b in decision.blockers],
                "expected_move": dict(overlay["expected_move"]),
                "ev_net": copy.deepcopy(overlay["ev_net"]),
                "p_tp_before_sl": overlay["p_tp_before_sl"],
                "volatility": copy.deepcopy(market_doc.get("volatility")) if market_doc else None,
                "regime": copy.deepcopy(market_doc.get("regime")) if market_doc else None,
                "trend": copy.deepcopy(market_doc.get("trend")) if market_doc else None,
                "risk": copy.deepcopy(risk_doc),
                "data_quality": data_quality,
                "reasons": reasons,
                "data_hash": data_hash,
                "diagnostics": {
                    "latency_ms": latency_ms,
                    "features_version": PHASE3_FEATURES_VERSION,
                    "probability": prob_diag,
                    "notes": [
                        "phase_3_l2_fast_cutter",
                        "phase_5_l4_l5_risk",
                        f"template_verdict={overlay['verdict']}",
                        (
                            "baseline_directional"
                            if overlay["validated"]
                            else ("baseline_directional_provisional" if provisional else "vol_regime_only_fallback")
                        ),
                    ],
                },
            }

            # Engine tidak boleh pernah menulis sinyal yang melanggar kontrak.
            validate_document("signal", signal_doc)
            write_result = self.storage.write_signal(signal_doc)
            if write_result.get("archive_written") is False:
                self.bus.publish(
                    "WARN",
                    "signal.archive_failed",
                    f"Signal {signal_id}: archive write failed: {write_result.get('archive_error')}",
                    symbol=symbol,
                    timeframe=timeframe,
                    signal_id=signal_id,
                    data={"error": write_result.get("archive_error")},
                )
            self.profile.persist(now)

            # --------------------------------------------------- events + state
            if trigger == "scheduler":
                self.bus.publish(
                    "INFO",
                    "bar.closed",
                    f"Closed bar {bar_open:%H:%M}-{bar_close:%H:%M} UTC processed for {symbol}/{timeframe}.",
                    symbol=symbol,
                    timeframe=timeframe,
                )

            with self._state_lock:
                previous_status = self._last_status
                self._last_signal = copy.deepcopy(signal_doc)
                self._last_status = status
                self._last_cycle_utc = now
                self._last_data_quality = copy.deepcopy(data_quality)
                self._last_market = {
                    "open": market_open,
                    "sessions_source": sessions_source,
                    "gmt_offset_minutes": gmt_offset,
                    "windows": len(windows),
                }

            if status != previous_status:
                self.bus.publish(
                    "INFO" if status == "OK" else "WARN",
                    "status.changed",
                    f"Status changed {previous_status or 'NONE'} -> {status}: {status_reasons[0]}",
                    symbol=symbol,
                    timeframe=timeframe,
                )

            self.bus.publish(
                "INFO" if status == "OK" else "WARN",
                "signal.published",
                f"Signal {signal_id}: status={status} action_label={decision.action_label} "
                f"gate={decision.gate} direction={direction} "
                f"p_up={probability['up']:.2f} p_down={probability['down']:.2f}.",
                symbol=symbol,
                timeframe=timeframe,
                signal_id=signal_id,
            )
            try:
                self.forward_report(now=now, ttl_seconds=0.0)
            except Exception as exc:  # pragma: no cover - defensive
                self.bus.publish(
                    "WARN",
                    "data.warning",
                    f"Forward evaluation failed: {type(exc).__name__}: {exc}",
                )
            return signal_doc
