"""Konteks aktif symbol/timeframe ter-sinkron dua arah (Fase 2).

Satu sumber kebenaran untuk perubahan konteks dari WebUI maupun dari chart EA:
- setiap perubahan diterima menaikkan `context_rev` (monoton);
- `updated_by` mencatat asal perubahan terakhir ("init" | "webui" | "ea");
- echo dari push WebUI yang datang kembali dari EA dalam jendela debounce
  (`DEBOUNCE_SECONDS`) diabaikan, kecuali EA membawa `context_rev` yang lebih baru.

State dipersist atomik ke `data/context.json`.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from core.config import atomic_write_text

DEBOUNCE_SECONDS = 2.0


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class ContextStore:
    def __init__(
        self,
        path: Path | str,
        *,
        initial_symbol: str,
        initial_timeframe: str,
        initial_broker_symbol: str,
        clock: Callable[[], datetime],
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        loaded = self._load()
        if loaded is not None:
            self._state = loaded
        else:
            now = clock()
            self._state = {
                "symbol": initial_symbol,
                "broker_symbol": initial_broker_symbol,
                "timeframe": initial_timeframe,
                "context_rev": 1,
                "updated_by": "init",
                "updated_utc": _iso_z(now),
            }
            self._persist()

    def _load(self) -> dict[str, Any] | None:
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(doc, dict):
            return None
        required = ("symbol", "broker_symbol", "timeframe", "context_rev", "updated_by", "updated_utc")
        if any(key not in doc for key in required):
            return None
        return doc

    def _persist(self) -> None:
        atomic_write_text(self.path, json.dumps(self._state, ensure_ascii=False, indent=2) + "\n")

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def apply_webui(
        self,
        *,
        symbol: str,
        timeframe: str,
        broker_symbol: str,
        now: datetime | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Perubahan dari WebUI/settings; True bila konteks aktif benar-benar berubah."""

        now = now or self._clock()
        with self._lock:
            state = self._state
            if (
                state["symbol"] == symbol
                and state["timeframe"] == timeframe
                and state["broker_symbol"] == broker_symbol
            ):
                return dict(state), False
            state = {
                "symbol": symbol,
                "broker_symbol": broker_symbol,
                "timeframe": timeframe,
                "context_rev": int(state["context_rev"]) + 1,
                "updated_by": "webui",
                "updated_utc": _iso_z(now),
            }
            self._state = state
            self._persist()
            return dict(state), True

    def apply_ea(
        self,
        *,
        symbol: str,
        timeframe: str,
        broker_symbol: str | None = None,
        incoming_rev: int = 0,
        now: datetime | None = None,
    ) -> tuple[dict[str, Any], bool, str]:
        """Perubahan dilaporkan EA; kembalikan (state, accepted, reason)."""

        now = now or self._clock()
        with self._lock:
            state = self._state
            if state["symbol"] == symbol and state["timeframe"] == timeframe:
                return dict(state), False, "unchanged"
            if state["updated_by"] == "webui":
                updated_dt = _parse_iso(state.get("updated_utc"))
                if updated_dt is not None and (now - updated_dt).total_seconds() < DEBOUNCE_SECONDS:
                    if int(incoming_rev) <= int(state["context_rev"]):
                        return dict(state), False, "debounce_echo"
            new_rev = max(int(state["context_rev"]), int(incoming_rev)) + 1
            state = {
                "symbol": symbol,
                "broker_symbol": broker_symbol or state.get("broker_symbol") or symbol,
                "timeframe": timeframe,
                "context_rev": new_rev,
                "updated_by": "ea",
                "updated_utc": _iso_z(now),
            }
            self._state = state
            self._persist()
            return dict(state), True, "applied"
