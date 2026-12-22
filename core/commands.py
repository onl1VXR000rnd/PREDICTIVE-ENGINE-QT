"""Antrean perintah kontrol non-trading EA (SQLite) — Fase 1.

Tabel `control_commands` di `data/db/commands.sqlite`. Tipe perintah dibatasi
allowlist (`sync_context`, `recompute`, `ping`); tidak ada kolom order trading
(side/volume/sl/tp/ticket) karena kanal ini read-only untuk posisi.

Siklus status: pending -> delivered -> done | failed; pending yang lewat
`expires_utc` menjadi expired.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

COMMAND_TYPES: tuple[str, ...] = ("sync_context", "recompute", "ping")
FINAL_STATUSES: tuple[str, ...] = ("done", "failed")
STATUSES: tuple[str, ...] = ("pending", "delivered", "done", "failed", "expired", "rejected")
DEFAULT_TTL_SECONDS = 15
MAX_PARAMS_JSON_CHARS = 2000


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class CommandError(Exception):
    """Error domain antrean perintah; dipetakan ke respons error standar server."""

    def __init__(self, status_code: int, code: str, message: str, fields: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields or {}


class CommandStore:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS control_commands (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                params_json TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                created_utc TEXT NOT NULL,
                delivered_utc TEXT,
                expires_utc TEXT NOT NULL,
                result_json TEXT,
                error TEXT
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ create
    def create(
        self,
        *,
        command_type: str,
        params: dict[str, Any] | None,
        idempotency_key: str,
        now: datetime,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> tuple[dict[str, Any], bool]:
        if command_type not in COMMAND_TYPES:
            raise CommandError(
                422,
                "COMMAND_TYPE_NOT_ALLOWED",
                f"Command type '{command_type}' is not allowed. Allowed types: {', '.join(COMMAND_TYPES)}. "
                "Trading commands are not supported on this channel.",
                {"type": "must be one of " + ", ".join(COMMAND_TYPES)},
            )
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise CommandError(422, "VALIDATION_ERROR", "Idempotency-Key header is required.", {"Idempotency-Key": "required"})
        idempotency_key = idempotency_key.strip()
        if len(idempotency_key) > 300:
            raise CommandError(422, "VALIDATION_ERROR", "Idempotency-Key is too long (max 300).", {"Idempotency-Key": "max_length=300"})
        params = params if params is not None else {}
        if not isinstance(params, dict):
            raise CommandError(422, "VALIDATION_ERROR", "params must be a JSON object.", {"params": "must be an object"})
        try:
            params_json = json.dumps(params, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise CommandError(422, "VALIDATION_ERROR", "params must be JSON-serializable.", {"params": str(exc)}) from exc
        if len(params_json) > MAX_PARAMS_JSON_CHARS:
            raise CommandError(422, "VALIDATION_ERROR", "params is too large.", {"params": f"max {MAX_PARAMS_JSON_CHARS} chars"})

        created_utc = iso_z(now)
        expires_utc = iso_z(now + timedelta(seconds=ttl_seconds))
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM control_commands WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if row is not None:
                doc = self._row_to_doc(row)
                same_payload = row["type"] == command_type and row["params_json"] == params_json
                if not same_payload:
                    raise CommandError(
                        409,
                        "IDEMPOTENCY_KEY_CONFLICT",
                        f"Idempotency-Key '{idempotency_key}' was already used with a different payload.",
                        {"Idempotency-Key": "already used with different payload"},
                    )
                return doc, False
            command_id = str(uuid.uuid4())
            self._conn.execute(
                """
                INSERT INTO control_commands
                    (id, type, params_json, idempotency_key, status, attempts, created_utc, delivered_utc, expires_utc)
                VALUES (?, ?, ?, ?, 'pending', 0, ?, NULL, ?)
                """,
                (command_id, command_type, params_json, idempotency_key, created_utc, expires_utc),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM control_commands WHERE id = ?", (command_id,)).fetchone()
            return self._row_to_doc(row), True

    # ------------------------------------------------------------------- fetch
    def get(self, command_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM control_commands WHERE id = ?", (command_id,)).fetchone()
        if row is None:
            raise CommandError(404, "COMMAND_NOT_FOUND", f"Command '{command_id}' was not found.")
        return self._row_to_doc(row)

    def list(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        if now is not None:
            self.expire_stale(now)
        query = "SELECT * FROM control_commands"
        args: list[Any] = []
        if status is not None:
            if status not in STATUSES:
                raise CommandError(422, "VALIDATION_ERROR", f"Unknown status filter '{status}'.", {"status": "must be one of " + ", ".join(STATUSES)})
            query += " WHERE status = ?"
            args.append(status)
        query += " ORDER BY created_utc DESC, id DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._lock:
            rows = self._conn.execute(query, args).fetchall()
        return [self._row_to_doc(row) for row in rows]

    def next_pending(self, *, now: datetime, ea_id: str | None = None) -> dict[str, Any] | None:
        """Kembalikan perintah pending tertua yang belum expired; tandai delivered."""

        self.expire_stale(now)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM control_commands WHERE status = 'pending' ORDER BY created_utc ASC, id ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            self._conn.execute(
                "UPDATE control_commands SET status = 'delivered', delivered_utc = ?, attempts = attempts + 1 WHERE id = ?",
                (iso_z(now), row["id"]),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM control_commands WHERE id = ?", (row["id"],)).fetchone()
        doc = self._row_to_doc(row)
        if ea_id:
            doc["ea_id"] = ea_id
        return doc

    def mark_delivered(self, command_id: str, *, now: datetime) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM control_commands WHERE id = ?", (command_id,)).fetchone()
            if row is None:
                raise CommandError(404, "COMMAND_NOT_FOUND", f"Command '{command_id}' was not found.")
            if row["status"] == "pending":
                self._conn.execute(
                    "UPDATE control_commands SET status = 'delivered', delivered_utc = ?, attempts = attempts + 1 WHERE id = ?",
                    (iso_z(now), command_id),
                )
                self._conn.commit()
            row = self._conn.execute("SELECT * FROM control_commands WHERE id = ?", (command_id,)).fetchone()
        return self._row_to_doc(row)

    def record_result(
        self,
        command_id: str,
        *,
        status: str,
        error: str | None = None,
        result: dict[str, Any] | None = None,
        now: datetime,
    ) -> dict[str, Any]:
        if status not in FINAL_STATUSES:
            raise CommandError(422, "VALIDATION_ERROR", "Result status must be 'done' or 'failed'.", {"status": "must be done | failed"})
        result_json: str | None = None
        if result is not None:
            if not isinstance(result, dict):
                raise CommandError(422, "VALIDATION_ERROR", "result must be a JSON object.", {"result": "must be an object"})
            try:
                result_json = json.dumps(result, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            except (TypeError, ValueError) as exc:
                raise CommandError(422, "VALIDATION_ERROR", "result must be JSON-serializable.", {"result": str(exc)}) from exc
        with self._lock:
            row = self._conn.execute("SELECT * FROM control_commands WHERE id = ?", (command_id,)).fetchone()
            if row is None:
                raise CommandError(404, "COMMAND_NOT_FOUND", f"Command '{command_id}' was not found.")
            if row["status"] in FINAL_STATUSES:
                raise CommandError(
                    409,
                    "COMMAND_ALREADY_FINISHED",
                    f"Command '{command_id}' is already finished with status '{row['status']}'.",
                )
            self._conn.execute(
                "UPDATE control_commands SET status = ?, result_json = ?, error = ? WHERE id = ?",
                (status, result_json, error, command_id),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM control_commands WHERE id = ?", (command_id,)).fetchone()
        return self._row_to_doc(row)

    def expire_stale(self, now: datetime) -> int:
        cutoff = iso_z(now)
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE control_commands SET status = 'expired', error = 'expired before delivery' "
                "WHERE status = 'pending' AND expires_utc < ?",
                (cutoff,),
            )
            self._conn.commit()
            return cursor.rowcount

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute("SELECT status, COUNT(*) AS n FROM control_commands GROUP BY status").fetchall()
        counts = {status: 0 for status in STATUSES}
        for row in rows:
            counts[row["status"]] = row["n"]
        return counts

    # ------------------------------------------------------------------ helper
    @staticmethod
    def _row_to_doc(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "command_id": row["id"],
            "type": row["type"],
            "params": json.loads(row["params_json"]),
            "idempotency_key": row["idempotency_key"],
            "status": row["status"],
            "attempts": row["attempts"],
            "created_utc": row["created_utc"],
            "delivered_utc": row["delivered_utc"],
            "expires_utc": row["expires_utc"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "error": row["error"],
        }
