"""Kanal kontrol TCP native (JSON-lines di 127.0.0.1:18089) — Fase 1.

Kanal push opsional di samping polling HTTP: server mengirim perintah kontrol
non-trading (allowlist `sync_context`, `recompute`, `ping`) ke EA yang terhubung,
dan menerima `result`/`context` dari EA. Jika socket tidak tersedia atau EA
tidak memakainya, EA tetap bekerja penuh lewat polling HTTP
(`/api/v1/ea/commands/next`).

Framing: satu pesan JSON per baris (`\\n`). Pesan pertama dari EA harus
`{"type":"auth","session_token":"..."}`; koneksi lain ditolak lalu ditutup.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
from collections import deque
from datetime import datetime
from typing import Any, Callable

from core.commands import CommandError, CommandStore
from core.signal_engine import EventBus

MAX_LINE_BYTES = 8192
DEFAULT_MAX_CLIENTS = 8


def new_session_token() -> str:
    return secrets.token_hex(16)


class EaSocketServer:
    """Server TCP asyncio untuk push perintah kontrol ke EA Connector."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        session_token: str,
        commands: CommandStore,
        bus: EventBus,
        clock: Callable[[], datetime],
        max_clients: int = DEFAULT_MAX_CLIENTS,
        on_context: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._session_token = session_token
        self._commands = commands
        self._bus = bus
        self._clock = clock
        self._on_context = on_context
        self._max_clients = max_clients
        self._server: asyncio.AbstractServer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: dict[asyncio.StreamWriter, dict[str, Any]] = {}
        self._clients_lock = threading.Lock()
        self._recent_errors: deque[str] = deque(maxlen=20)
        self._started_utc: str | None = None
        self._last_client_utc: str | None = None
        self._accepted_count = 0
        self._rejected_count = 0
        self._delivered_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> bool:
        """Bind server; bila port terpakai, catat error dan kembalikan False."""

        if self._server is not None:
            return True
        try:
            self._server = await asyncio.start_server(self._handle_client, self._host, self._port)
        except OSError as exc:
            self._recent_errors.append(f"bind failed: {type(exc).__name__}: {exc}")
            return False
        socket_info = self._server.sockets[0].getsockname() if self._server.sockets else None
        if socket_info:
            self._port = int(socket_info[1])
        self._loop = asyncio.get_running_loop()
        self._started_utc = self._clock().strftime("%Y-%m-%dT%H:%M:%SZ")
        return True

    async def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:  # pragma: no cover - defensive
                pass
        writers = list(self._clients)
        self._clients.clear()
        for writer in writers:
            try:
                writer.close()
            except Exception:  # pragma: no cover - defensive
                pass
        self._loop = None

    def status(self) -> dict[str, Any]:
        with self._clients_lock:
            clients = [
                {
                    "ea_id": meta.get("ea_id"),
                    "symbol": meta.get("symbol"),
                    "timeframe": meta.get("timeframe"),
                    "connected_utc": meta.get("connected_utc"),
                }
                for meta in self._clients.values()
            ]
        return {
            "host": self._host,
            "port": self._port,
            "running": self._server is not None,
            "clients": clients,
            "client_count": len(clients),
            "accepted_count": self._accepted_count,
            "rejected_count": self._rejected_count,
            "delivered_count": self._delivered_count,
            "started_utc": self._started_utc,
            "last_client_utc": self._last_client_utc,
            "recent_errors": list(self._recent_errors)[-3:],
        }

    # ------------------------------------------------------------- delivery
    def push_command(self, doc: dict[str, Any]) -> None:
        """Kirim perintah ke semua EA terhubung (thread-safe dari loop engine)."""

        loop = self._loop
        if loop is None or self._server is None:
            return

        def _schedule() -> None:
            loop.create_task(self._deliver_command(dict(doc)))

        try:
            loop.call_soon_threadsafe(_schedule)
        except RuntimeError:
            pass

    async def _deliver_command(self, doc: dict[str, Any]) -> bool:
        payload = json.dumps({"type": "command", "command": doc}, ensure_ascii=False, separators=(",", ":")) + "\n"
        delivered = False
        with self._clients_lock:
            writers = list(self._clients)
        for writer in writers:
            try:
                writer.write(payload.encode("utf-8"))
                await writer.drain()
                delivered = True
            except Exception:
                await self._drop(writer)
        if delivered:
            self._delivered_count += 1
        return delivered

    def push_engine_status(self, block: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or self._server is None:
            return

        def _schedule() -> None:
            loop.create_task(self._broadcast({"type": "engine_status", "engine": block}))

        try:
            loop.call_soon_threadsafe(_schedule)
        except RuntimeError:
            pass

    def push_context(self, ctx: dict[str, Any]) -> None:
        """Umumkan konteks aktif baru ke EA lewat socket (anti ping-pong via context_rev)."""

        loop = self._loop
        if loop is None or self._server is None:
            return
        payload = {
            "type": "context",
            "symbol": ctx.get("symbol"),
            "broker_symbol": ctx.get("broker_symbol"),
            "timeframe": ctx.get("timeframe"),
            "context_rev": ctx.get("context_rev"),
        }

        def _schedule() -> None:
            loop.create_task(self._broadcast(payload))

        try:
            loop.call_soon_threadsafe(_schedule)
        except RuntimeError:
            pass

    async def _broadcast(self, message: dict[str, Any]) -> None:
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._clients_lock:
            writers = list(self._clients)
        for writer in writers:
            try:
                writer.write(payload.encode("utf-8"))
                await writer.drain()
            except Exception:
                await self._drop(writer)

    def has_clients(self) -> bool:
        with self._clients_lock:
            return bool(self._clients)

    # ------------------------------------------------------------ connection
    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=10.0)
        except Exception:
            self._rejected_count += 1
            writer.close()
            return
        auth = self._parse_line(raw)
        if not auth or auth.get("type") != "auth" or auth.get("session_token") != self._session_token:
            self._rejected_count += 1
            self._recent_errors.append(f"auth rejected from {peer}")
            try:
                writer.write((json.dumps({"type": "auth_failed"}) + "\n").encode("utf-8"))
                await writer.drain()
            except Exception:
                pass
            writer.close()
            return

        if len(self._clients) >= self._max_clients:
            self._rejected_count += 1
            self._recent_errors.append("client limit reached; connection closed")
            writer.close()
            return

        meta: dict[str, Any] = {
            "ea_id": auth.get("ea_id"),
            "symbol": auth.get("symbol"),
            "timeframe": auth.get("timeframe"),
            "connected_utc": self._clock().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        with self._clients_lock:
            self._clients[writer] = meta
        self._accepted_count += 1
        self._last_client_utc = meta["connected_utc"]
        self._bus.publish(
            "INFO",
            "ea.connected",
            f"EA socket client connected ({meta.get('ea_id') or 'unknown'} on "
            f"{meta.get('symbol') or '?'}/{meta.get('timeframe') or '?'}).",
        )
        try:
            writer.write((json.dumps({"type": "welcome", "server_utc": meta["connected_utc"]}) + "\n").encode("utf-8"))
            await writer.drain()
            while self._server is not None:
                raw = await reader.readline()
                if not raw:
                    break
                if len(raw) > MAX_LINE_BYTES:
                    continue
                await self._handle_message(writer, self._parse_line(raw))
        except (ConnectionError, asyncio.IncompleteReadError, OSError):
            pass
        except Exception as exc:  # pragma: no cover - defensive
            self._recent_errors.append(f"handler error: {type(exc).__name__}: {exc}")
        finally:
            await self._drop(writer)

    async def _handle_message(self, writer: asyncio.StreamWriter, message: dict[str, Any] | None) -> None:
        if message is None:
            return
        msg_type = message.get("type")
        now = self._clock()
        if msg_type == "result":
            command_id = str(message.get("id") or "")
            status = str(message.get("status") or "")
            error = message.get("error")
            try:
                doc = self._commands.record_result(
                    command_id,
                    status=status,
                    error=str(error) if error else None,
                    result=message.get("result") if isinstance(message.get("result"), dict) else None,
                    now=now,
                )
            except CommandError as exc:
                if exc.code != "COMMAND_NOT_FOUND":
                    self._recent_errors.append(f"result rejected: {exc.code}")
                return
            self._bus.publish(
                "INFO" if doc["status"] == "done" else "WARN",
                "command.result",
                f"Command {doc['command_id']} ({doc['type']}) finished: {doc['status']}"
                + (f" — {doc['error']}" if doc["error"] else ""),
                data={"command_id": doc["command_id"], "type": doc["type"], "status": doc["status"], "error": doc["error"]},
            )
        elif msg_type == "context":
            if self._on_context is not None:
                try:
                    self._on_context(message)
                except Exception as exc:  # pragma: no cover - defensive
                    self._recent_errors.append(f"context handler error: {type(exc).__name__}: {exc}")
            else:
                self._bus.publish(
                    "INFO",
                    "ea.context",
                    "EA synced active context.",
                    data={
                        "symbol": message.get("symbol"),
                        "timeframe": message.get("timeframe"),
                        "context_rev": message.get("context_rev"),
                    },
                )
        elif msg_type == "pong":
            return
        elif msg_type == "hello":
            with self._clients_lock:
                meta = self._clients.get(writer)
                if meta is not None:
                    meta.update(
                        {
                            "ea_id": message.get("ea_id") or meta.get("ea_id"),
                            "symbol": message.get("symbol") or meta.get("symbol"),
                            "timeframe": message.get("timeframe") or meta.get("timeframe"),
                        }
                    )
        else:
            self._recent_errors.append(f"ignored message type: {msg_type!r}")

    async def _drop(self, writer: asyncio.StreamWriter) -> None:
        with self._clients_lock:
            self._clients.pop(writer, None)
        try:
            writer.close()
        except Exception:  # pragma: no cover - defensive
            pass

    @staticmethod
    def _parse_line(raw: bytes | None) -> dict[str, Any] | None:
        if not raw:
            return None
        try:
            message = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return message if isinstance(message, dict) else None
