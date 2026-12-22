"""Penyimpanan arsip: sinyal (latest + archive + signals.jsonl), snapshot EA, ACK, log event.

Semua penulisan memakai pola atomik: tulis file *.tmp di direktori yang sama,
flush + fsync, lalu os.replace().
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import atomic_write_text
from core.contracts import parse_utc


_FORBIDDEN_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _safe_path_component(value: str, *, max_length: int = 120) -> str:
    """Sanitasi nilai menjadi satu komponen path yang aman di Windows dan POSIX."""

    original = str(value)
    digest = hashlib.sha256(original.encode("utf-8")).hexdigest()
    text = _FORBIDDEN_PATH_CHARS.sub("_", original).strip(" .")
    if len(text) > max_length:
        text = text[: max_length - 9].rstrip(" .") + "-" + digest[:8]
    if not text or text in (".", ".."):
        text = f"sig-{digest[:12]}"
    elif text.split(".", 1)[0].lower() in _WINDOWS_RESERVED_NAMES:
        text = f"_{text}"
    return text


def _json_text(doc: Any, *, indent: int | None = 2) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=indent) + "\n"


def _append_line(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


class Storage:
    """Arsip disk di bawah data_dir (default: <repo>/data)."""

    def __init__(self, data_dir: Path | str) -> None:
        self.root = Path(data_dir)
        self.signals_dir = self.root / "signals"
        self.signals_latest_dir = self.signals_dir / "latest"
        self.signals_archive_dir = self.signals_dir / "archive"
        self.signal_log_path = self.signals_dir / "signals.jsonl"
        self.acks_path = self.signals_dir / "acks.jsonl"
        self.snapshots_dir = self.root / "snapshots" / "ea"
        self.snapshot_latest_path = self.snapshots_dir / "latest.json"
        self.logs_dir = self.root / "logs"
        self.engine_log_path = self.logs_dir / "engine.log"

        self._lock = threading.RLock()
        self._seen_keys: set[str] = set()
        self._last_directional: dict[tuple[str, str, str], datetime] = {}
        self._load_index()

    # ------------------------------------------------------------------ index
    def _load_index(self) -> None:
        """Bangun ulang index idempotency + cooldown dari signals.jsonl saat start."""

        if not self.signal_log_path.is_file():
            return
        with self._lock:
            try:
                with open(self.signal_log_path, "r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            doc = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        self._index_signal(doc)
            except OSError:
                return

    def _index_signal(self, doc: dict[str, Any]) -> None:
        key = doc.get("idempotency_key")
        if isinstance(key, str):
            self._seen_keys.add(key)
        if doc.get("action_label") in ("BUY", "SELL"):
            try:
                template_id = str(doc["preset"]["template_id"])
                bar_close = parse_utc(doc["as_of_bar_close_utc"])
            except (KeyError, TypeError, ValueError):
                return
            index_key = (str(doc["symbol"]), str(doc["timeframe"]), template_id)
            previous = self._last_directional.get(index_key)
            if previous is None or bar_close > previous:
                self._last_directional[index_key] = bar_close

    # ---------------------------------------------------------------- signals
    def write_signal(self, doc: dict[str, Any]) -> dict[str, Any]:
        """Tulis sinyal ke latest + archive, dan append ke signals.jsonl bila key baru."""

        symbol = str(doc["symbol"])
        timeframe = str(doc["timeframe"])
        signal_id = str(doc["id"])
        key = str(doc["idempotency_key"])
        bar_close = parse_utc(doc["as_of_bar_close_utc"])

        safe_symbol = _safe_path_component(symbol)
        safe_timeframe = _safe_path_component(timeframe)
        latest_path = self.signals_latest_dir / f"{safe_symbol}_{safe_timeframe}.json"
        archive_dir = (
            self.signals_archive_dir
            / safe_symbol
            / safe_timeframe
            / f"{bar_close:%Y}"
            / f"{bar_close:%m}"
            / f"{bar_close:%d}"
        )
        filename_budget = max(40, min(100, 250 - len(str(archive_dir)) - len(".json") - 1))
        archive_path = archive_dir / f"{_safe_path_component(signal_id, max_length=filename_budget)}.json"
        text = _json_text(doc)

        with self._lock:
            atomic_write_text(latest_path, text)
            is_new = key not in self._seen_keys
            if is_new:
                _append_line(self.signal_log_path, json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n")
                self._index_signal(doc)
            archive_written = False
            archive_error: str | None = None
            try:
                atomic_write_text(archive_path, text)
                archive_written = True
            except Exception as exc:  # best-effort: kegagalan arsip tidak membatalkan sinyal
                archive_error = f"{type(exc).__name__}: {exc}"

        return {
            "latest_path": str(latest_path.relative_to(self.root)),
            "archive_path": str(archive_path.relative_to(self.root)) if archive_written else None,
            "archive_written": archive_written,
            "archive_error": archive_error,
            "appended": is_new,
        }

    def last_directional_bar_close(self, symbol: str, timeframe: str, template_id: str) -> datetime | None:
        with self._lock:
            return self._last_directional.get((symbol, timeframe, template_id))

    def read_signal_log(self) -> list[dict[str, Any]]:
        """Semua sinyal dari signals.jsonl (terlama -> terbaru); baris rusak dilewati."""

        docs: list[dict[str, Any]] = []
        if not self.signal_log_path.is_file():
            return docs
        with self._lock:
            try:
                with open(self.signal_log_path, "r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            doc = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(doc, dict):
                            docs.append(doc)
            except OSError:
                return docs
        return docs

    def find_signal(self, signal_id: str) -> dict[str, Any] | None:
        for doc in reversed(self.read_signal_log()):
            if doc.get("id") == signal_id:
                return doc
        return None

    # -------------------------------------------------------------- snapshots
    def write_snapshot(self, doc: dict[str, Any], now: datetime) -> dict[str, Any]:
        sent = parse_utc(doc["sent_utc"])
        digest = hashlib.sha256(
            json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:8]
        snapshot_id = f"{sent:%Y%m%dT%H%M%SZ}_{digest}"
        day_dir = self.snapshots_dir / f"{sent:%Y}" / f"{sent:%m}" / f"{sent:%d}"
        archive_path = day_dir / f"{snapshot_id}.json"
        text = _json_text(doc)

        with self._lock:
            atomic_write_text(archive_path, text)
            atomic_write_text(self.snapshot_latest_path, text)

        return {
            "snapshot_id": snapshot_id,
            "relative_path": str(archive_path.relative_to(self.root)),
            "received_utc": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    # ------------------------------------------------------------------- acks
    def write_ack(self, doc: dict[str, Any]) -> None:
        with self._lock:
            _append_line(self.acks_path, json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n")

    def read_acks(self) -> list[dict[str, Any]]:
        """Semua ACK EA dari acks.jsonl (terlama -> terbaru); baris rusak dilewati."""

        docs: list[dict[str, Any]] = []
        if not self.acks_path.is_file():
            return docs
        with self._lock:
            try:
                with open(self.acks_path, "r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            doc = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(doc, dict):
                            docs.append(doc)
            except OSError:
                return docs
        return docs

    # ----------------------------------------------------------------- events
    def append_event(self, event: dict[str, Any]) -> None:
        with self._lock:
            _append_line(self.engine_log_path, json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
