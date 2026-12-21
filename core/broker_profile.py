"""Broker Profile L0: auto-detect (snapshot EA + bar store) dengan override manual.

Dokumen yang dihasilkan selalu memenuhi schemas/broker_profile.schema.json.
Override disimpan di config/broker_profile.json (atomik) agar bertahan lintas
restart; field yang di-reset ke auto menjadi null.
"""

from __future__ import annotations

import copy
import json
import statistics
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from core import SCHEMA_VERSION
from core.bar_store import BarStore
from core.config import ConfigStore, atomic_write_text
from core.contracts import ContractError, format_utc, validate_document

SPREAD_WINDOW_DAYS = 30
OVERRIDABLE_FIELDS: tuple[str, ...] = ("commission_per_lot_round_turn",)

_TRADE_MODES = {"demo", "contest", "real"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class BrokerProfileError(ValueError):
    """Payload override tidak valid; fields berisi pesan per field."""

    def __init__(self, fields: dict[str, str]) -> None:
        self.fields = dict(fields)
        super().__init__("broker profile validation failed: " + "; ".join(f"{k}: {v}" for k, v in self.fields.items()))


def _num(value: Any, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if out != out or out in (float("inf"), float("-inf")):
        return default
    return out


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class BrokerProfileStore:
    """Menyimpan snapshot terakhir + sampel spread, lalu membentuk Broker Profile."""

    def __init__(
        self,
        *,
        store: ConfigStore,
        bar_store: BarStore,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.store = store
        self.bar_store = bar_store
        self._clock = clock
        self.path: Path = store.config_dir / "broker_profile.json"
        self._lock = threading.RLock()
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_utc: datetime | None = None
        self._spread_samples: list[tuple[datetime, float]] = []
        self._overrides: dict[str, float | None] = {k: None for k in OVERRIDABLE_FIELDS}
        self._load_overrides()

    # --------------------------------------------------------------- storage
    def _load_overrides(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        overrides = raw.get("overrides") if isinstance(raw, dict) else None
        if not isinstance(overrides, dict):
            return
        for key in OVERRIDABLE_FIELDS:
            value = overrides.get(key)
            if value is None:
                self._overrides[key] = None
            elif isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                self._overrides[key] = float(value)

    def persist(self, now: datetime | None = None) -> dict[str, Any]:
        doc = self.build(now=now)
        atomic_write_text(self.path, json.dumps(doc, indent=2, sort_keys=False) + "\n")
        return doc

    # --------------------------------------------------------------- updates
    def record_snapshot(self, snapshot: dict[str, Any], now: datetime | None = None) -> None:
        with self._lock:
            self._snapshot = copy.deepcopy(snapshot)
            self._snapshot_utc = (now or self._clock()).astimezone(timezone.utc)

    def latest_snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._snapshot) if self._snapshot is not None else None

    def record_spread(self, now: datetime, spread_pips: float) -> None:
        if spread_pips is None:
            return
        try:
            value = float(spread_pips)
        except (TypeError, ValueError):
            return
        if value < 0 or value != value:
            return
        with self._lock:
            self._spread_samples.append((now.astimezone(timezone.utc), round(value, 3)))
            cutoff = now.astimezone(timezone.utc) - timedelta(days=SPREAD_WINDOW_DAYS)
            self._spread_samples = [s for s in self._spread_samples if s[0] >= cutoff]

    def overrides(self) -> dict[str, float | None]:
        with self._lock:
            return dict(self._overrides)

    def set_overrides(self, payload: Any, now: datetime | None = None) -> dict[str, Any]:
        fields: dict[str, str] = {}
        if not isinstance(payload, dict):
            raise BrokerProfileError({"<root>": "overrides payload must be a JSON object"})
        for key in payload:
            if key not in OVERRIDABLE_FIELDS:
                fields[key] = "field is not overridable"
        if "commission_per_lot_round_turn" not in payload:
            fields["commission_per_lot_round_turn"] = "required (number >= 0 or null)"
        else:
            value = payload["commission_per_lot_round_turn"]
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    fields["commission_per_lot_round_turn"] = "must be a number >= 0 or null"
                elif value < 0 or value != value or value in (float("inf"), float("-inf")):
                    fields["commission_per_lot_round_turn"] = "must be a number >= 0 or null"
        if fields:
            raise BrokerProfileError(fields)
        with self._lock:
            self._overrides["commission_per_lot_round_turn"] = (
                None if payload["commission_per_lot_round_turn"] is None else float(payload["commission_per_lot_round_turn"])
            )
        return self.persist(now)

    # ---------------------------------------------------------------- build
    def _sessions(self, snapshot: dict[str, Any] | None, symbol: str, broker_symbol: str) -> tuple[list[dict[str, int]], str]:
        if snapshot is not None:
            try:
                snap_symbol = str(snapshot["symbol"]["name"])
            except (KeyError, TypeError):
                snap_symbol = ""
            if snap_symbol in (symbol, broker_symbol):
                windows: list[dict[str, int]] = []
                for item in snapshot.get("symbol", {}).get("sessions_trade", []) or []:
                    try:
                        day = int(item["day"])
                        start = int(item["from_min"])
                        end = int(item["to_min"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if 0 <= day <= 6 and 0 <= start <= 1439 and 0 <= end <= 1439:
                        windows.append({"day": day, "from_min": start, "to_min": end})
                if windows:
                    return windows, "ea"
        fallback = self.store.sessions_default()
        return [
            {"day": int(w.day), "from_min": int(w.from_min), "to_min": int(w.to_min)}
            for w in fallback.sessions
        ], "fallback"

    def _spread_summary(self) -> dict[str, Any]:
        with self._lock:
            samples = list(self._spread_samples)
        values = [p for _, p in samples]
        return {
            "median_pips": round(float(statistics.median(values)), 3) if values else None,
            "p95_pips": _percentile(values, 95) if values else None,
            "window_days": SPREAD_WINDOW_DAYS,
            "samples": len(values),
        }

    def build(self, now: datetime | None = None) -> dict[str, Any]:
        now = (now or self._clock()).astimezone(timezone.utc)
        settings = self.store.settings
        symbol = settings.symbol.symbol
        broker_symbol = f"{symbol}{settings.symbol.broker_suffix}"
        with self._lock:
            snapshot = copy.deepcopy(self._snapshot)
            overrides = dict(self._overrides)

        snap = snapshot or {}
        terminal = snap.get("terminal") or {}
        account = snap.get("account") or {}
        snap_symbol = snap.get("symbol") or {}
        commission_est = snap.get("commission_estimate") or {}
        sessions, sessions_source = self._sessions(snapshot, symbol, broker_symbol)

        broker_name = str(snap_symbol.get("name") or broker_symbol)
        trade_mode = str(account.get("trade_mode") or "unknown").lower()
        if trade_mode not in _TRADE_MODES:
            trade_mode = "unknown"
        currency = str(account.get("currency") or "USD").upper()
        if len(currency) != 3 or not currency.isalpha():
            currency = "USD"
        gmt_offset = max(-720, min(840, _int(terminal.get("gmt_offset_minutes"), 0)))
        leverage = max(1, _int(account.get("leverage"), 1))

        manual_commission = overrides.get("commission_per_lot_round_turn")
        if manual_commission is not None:
            commission = {
                "per_lot_round_turn": float(manual_commission),
                "status": "manual",
                "source": "manual_override",
            }
        elif commission_est.get("known") and commission_est.get("per_lot_round_turn") is not None:
            commission = {
                "per_lot_round_turn": float(commission_est["per_lot_round_turn"]),
                "status": "estimated",
                "source": str(commission_est.get("source") or "deal_history"),
            }
        else:
            commission = {
                "per_lot_round_turn": None,
                "status": "unknown",
                "source": str(commission_est.get("source") or "no_deal_history"),
            }
        if commission["source"] not in ("deal_history", "manual_override", "no_deal_history"):
            commission["source"] = "no_deal_history"

        history = self.bar_store.stats(symbol, settings.symbol.timeframe)

        doc: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "updated_utc": format_utc(now),
            "broker_company": str(terminal.get("company") or ""),
            "terminal_build": max(0, _int(terminal.get("build"), 0)),
            "account": {
                "currency": currency,
                "leverage": leverage,
                "trade_mode": trade_mode,
            },
            "gmt_offset_minutes": gmt_offset,
            "dst_active": bool(terminal.get("dst_active", False)),
            "symbol": {
                "active_symbol": symbol,
                "broker_name": broker_name,
                "digits": max(0, min(10, _int(snap_symbol.get("digits"), 2))),
                "point": max(0.0, _num(snap_symbol.get("point"), 0.01)),
                "contract_size": max(0.0, _num(snap_symbol.get("contract_size"), 100.0)),
                "tick_size": max(0.0, _num(snap_symbol.get("tick_size"), 0.01)),
                "tick_value": max(0.0, _num(snap_symbol.get("tick_value"), 1.0)),
                "swap_long": _num(snap_symbol.get("swap_long"), 0.0),
                "swap_short": _num(snap_symbol.get("swap_short"), 0.0),
                "stops_level_points": max(0, _int(snap_symbol.get("stops_level_points"), 0)),
                "freeze_level_points": max(0, _int(snap_symbol.get("freeze_level_points"), 0)),
                "sessions_source": sessions_source,
                "sessions_trade": sessions,
            },
            "spread": self._spread_summary(),
            "commission": commission,
            "history_quality": {
                "bars": int(history["bars"]),
                "gaps": int(history["gaps"]),
                "duplicates": int(history["duplicates"]),
                "first_bar_utc": history["first_bar_utc"],
                "last_bar_utc": history["last_bar_utc"],
                "coverage_pct": float(history["coverage_pct"]),
            },
            "overrides": {k: overrides.get(k) for k in OVERRIDABLE_FIELDS},
        }
        validate_document("broker_profile", doc)
        return doc


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("empty")
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return round(ordered[low] + (ordered[high] - ordered[low]) * frac, 3)
