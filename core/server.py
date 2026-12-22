"""FastAPI server Fase 0: health/status/settings/signal stub + endpoint EA + SSE + WebUI statis.

Semua error memakai format standar:
{"error": {"code": "...", "message": "...", "fields": {...}}}
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
import uuid
from contextvars import ContextVar
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable, Literal

if __package__ in (None, ""):
    repo_root = str(Path(__file__).resolve().parent.parent)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

from contextlib import asynccontextmanager

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from core import ENGINE_NAME, ENGINE_VERSION, PHASE, SCHEMA_VERSION
from core.bar_store import BarStore
from core.broker_profile import BrokerProfileError, BrokerProfileStore
from core.commands import COMMAND_TYPES, CommandError, CommandStore
from core.config import REPO_ROOT, ConfigError, ConfigStore, SettingsValidationError
from core.context import ContextStore
from core.contracts import ContractError, format_utc, validate_document
from core.data_feed import DataFeed, FixtureFeed
from core.ea_socket import EaSocketServer, new_session_token
from core.models import REGISTRY_SCHEMA_VERSION, ModelRegistry
from core.signal_engine import EaSession, EventBus, SignalEngine, utc_now
from core.storage import Storage

_UTC_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"
_SYMBOL_PATTERN = r"^[A-Z0-9][A-Z0-9._#-]{1,31}$"
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_REQUEST_ID: ContextVar[str | None] = ContextVar("request_id", default=None)
_TIMEFRAMES = ("M5", "M15", "M30", "H1", "H4", "D1")
_LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")
FEED_CHOICES = ("auto", "fixture", "mt5")


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        fields: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields
        super().__init__(message)


def error_response(
    status_code: int,
    code: str,
    message: str,
    fields: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message, "fields": fields or {}}}
    return JSONResponse(status_code=status_code, content=body)


# ------------------------------------------------------------------ request DTO
class EaTerminalInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company: str = Field(default="", max_length=120)
    name: str = Field(default="", max_length=120)
    build: int = Field(default=0, ge=0)
    language: str = Field(default="", max_length=64)


class EaHandshakeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    ea_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    symbol: str = Field(pattern=_SYMBOL_PATTERN)
    timeframe: Literal["M5", "M15", "M30", "H1", "H4", "D1"]
    account_login_hash: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    terminal: EaTerminalInfo | None = None


class EaHeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    ea_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    sent_utc: str = Field(pattern=_UTC_PATTERN)
    connected: bool
    trade_allowed: bool
    symbol: str = Field(pattern=_SYMBOL_PATTERN)
    timeframe: Literal["M5", "M15", "M30", "H1", "H4", "D1"]
    bid: float = Field(gt=0)
    ask: float = Field(gt=0)
    spread_points: int = Field(ge=0)

    @field_validator("ask")
    @classmethod
    def _ask_not_below_bid(cls, value: float, info) -> float:
        bid = info.data.get("bid")
        if bid is not None and value < bid:
            raise ValueError("ask must be >= bid")
        return value


class EaContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=_SYMBOL_PATTERN)
    timeframe: Literal["M5", "M15", "M30", "H1", "H4", "D1"]
    context_rev: int = Field(default=0, ge=0)
    observed_at: str | None = Field(default=None, pattern=_UTC_PATTERN)
    origin: Literal["ea"] = "ea"


class EaSignalAckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=1, max_length=300)
    signal_id: str | None = Field(default=None, min_length=1, max_length=160)
    status: Literal["received", "displayed", "ignored", "expired"]
    sent_utc: str | None = Field(default=None, pattern=_UTC_PATTERN)


def _sse_format(event: dict[str, Any]) -> str:
    """Format satu event menjadi frame SSE (`data: <json>\\n\\n`)."""

    return f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"


# -------------------------------------------------------------------- app factory
def create_app(
    *,
    store: ConfigStore | None = None,
    feed: DataFeed | None = None,
    data_dir: Path | str | None = None,
    clock: Callable[[], datetime] | None = None,
    webui_dir: Path | str | None = None,
    shutdown_callback: Callable[[], None] | None = None,
    restart_callback: Callable[[str | None], None] | None = None,
    feed_reconnect: Callable[[], DataFeed | None] | None = None,
) -> FastAPI:
    """Bangun aplikasi FastAPI lengkap dengan store, storage, event bus, EA session, engine."""

    if store is None:
        store = ConfigStore()
    if feed is None:
        feed = FixtureFeed()
    if clock is None:
        clock = feed.clock or utc_now

    settings = store.settings
    resolved_data_dir = Path(data_dir) if data_dir is not None else REPO_ROOT / settings.general.data_dir
    storage = Storage(resolved_data_dir)
    bar_store = BarStore(resolved_data_dir)
    bus = EventBus(clock=clock, max_lines=settings.logging.max_lines, storage=storage)
    ea = EaSession(store=store, bus=bus, storage=storage, clock=clock)
    profile = BrokerProfileStore(store=store, bar_store=bar_store, clock=clock)
    engine = SignalEngine(
        store=store,
        feed=feed,
        storage=storage,
        ea=ea,
        bus=bus,
        clock=clock,
        bar_store=bar_store,
        profile=profile,
        reconnect_feed=feed_reconnect,
        on_feed_switch=lambda new_feed: setattr(app.state, "feed", new_feed),
    )

    app = FastAPI(
        title=f"{ENGINE_NAME} API",
        version=ENGINE_VERSION,
        description="Phase 6 API: forward-test scoreboard, calibration drift vs OOS and model under_review status.",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )

    @app.middleware("http")
    async def _request_id_middleware(request: Request, call_next):
        incoming = (request.headers.get("x-request-id") or "").strip()
        rid = incoming if _REQUEST_ID_PATTERN.fullmatch(incoming) else uuid.uuid4().hex[:12]
        request.state.request_id = rid
        token = _REQUEST_ID.set(rid)
        try:
            response = await call_next(request)
        finally:
            _REQUEST_ID.reset(token)
        response.headers["X-Request-ID"] = rid
        return response

    commands = CommandStore(resolved_data_dir / "db" / "commands.sqlite")
    settings = store.settings
    context_store = ContextStore(
        resolved_data_dir / "context.json",
        initial_symbol=settings.symbol.symbol,
        initial_timeframe=settings.symbol.timeframe,
        initial_broker_symbol=f"{settings.symbol.symbol}{settings.symbol.broker_suffix}",
        clock=clock,
    )
    if context_store.apply_webui(
        symbol=settings.symbol.symbol,
        timeframe=settings.symbol.timeframe,
        broker_symbol=f"{settings.symbol.symbol}{settings.symbol.broker_suffix}",
        now=clock(),
    )[1]:
        pass  # settings.yaml berbeda dari context.json -> context.json disinkronkan
    socket_token = new_session_token()

    def normalize_ea_symbol(raw_symbol: str, suffix: str) -> str | None:
        symbol = (raw_symbol or "").strip().upper()
        if suffix and symbol.endswith(suffix.upper()) and len(symbol) > len(suffix):
            symbol = symbol[: -len(suffix)]
        if not re.fullmatch(_SYMBOL_PATTERN, symbol):
            return None
        return symbol

    def context_with_sync() -> dict[str, Any]:
        ctx = context_store.snapshot()
        ea_state = ea.context_snapshot(clock())
        syncing = False
        chart_symbol = ea_state.get("chart_symbol") or ""
        if ea_state.get("online") and chart_symbol:
            suffix = store.settings.symbol.broker_suffix
            chart_base = normalize_ea_symbol(chart_symbol, suffix) or chart_symbol.upper()
            if chart_base != ctx["symbol"] or (ea_state.get("chart_timeframe") or "") != ctx["timeframe"]:
                syncing = True
        out = dict(ctx)
        out["syncing"] = syncing
        out["ea_chart_symbol"] = ea_state.get("chart_symbol")
        out["ea_chart_timeframe"] = ea_state.get("chart_timeframe")
        return out

    def publish_context_changed(ctx: dict[str, Any], origin: str) -> None:
        bus.publish(
            "INFO",
            "context.changed",
            f"Active context changed to {ctx['symbol']}/{ctx['timeframe']} "
            f"(rev {ctx['context_rev']}, origin {origin}).",
            data=dict(ctx),
        )

    def apply_ea_context(message: dict[str, Any], *, source: str = "http") -> dict[str, Any]:
        now = clock()
        current_settings = store.settings
        suffix = current_settings.symbol.broker_suffix
        raw_symbol = str(message.get("symbol") or "")
        base_symbol = normalize_ea_symbol(raw_symbol, suffix)
        if base_symbol is None:
            raise ApiError(422, "VALIDATION_ERROR", "Invalid symbol in EA context.", {"symbol": "invalid"})
        timeframe = str(message.get("timeframe") or "")
        if timeframe not in ("M5", "M15", "M30", "H1", "H4", "D1"):
            raise ApiError(422, "VALIDATION_ERROR", "Invalid timeframe in EA context.", {"timeframe": "invalid"})
        try:
            incoming_rev = int(message.get("context_rev") or 0)
        except (TypeError, ValueError):
            incoming_rev = 0
        broker_symbol = raw_symbol.upper() if raw_symbol.upper().endswith(suffix.upper()) and suffix else f"{base_symbol}{suffix}"
        snap, accepted, reason = context_store.apply_ea(
            symbol=base_symbol,
            timeframe=timeframe,
            broker_symbol=broker_symbol,
            incoming_rev=incoming_rev,
            now=now,
        )
        if accepted:
            raw = store.raw_settings()
            raw["symbol"]["symbol"] = snap["symbol"]
            raw["symbol"]["timeframe"] = snap["timeframe"]
            store.update_settings(raw)
            publish_context_changed(snap, "ea")
        bus.publish(
            "INFO",
            "ea.context",
            f"EA context {raw_symbol}/{timeframe} via {source}: "
            + ("accepted" if accepted else f"ignored ({reason})")
            + ".",
            data={
                "symbol": base_symbol,
                "timeframe": timeframe,
                "context_rev": snap["context_rev"],
                "accepted": accepted,
                "reason": reason,
                "source": source,
            },
        )
        return {"accepted": accepted, "reason": reason, "context": context_with_sync()}

    def enqueue_command(command_type: str, params: dict[str, Any], idempotency_key: str) -> tuple[dict[str, Any], bool]:
        now = clock()
        doc, created = commands.create(
            command_type=command_type,
            params=params,
            idempotency_key=idempotency_key,
            now=now,
            ttl_seconds=store.settings.control.command_ttl_seconds,
        )
        if created:
            bus.publish(
                "INFO",
                "command.created",
                f"Control command {doc['command_id']} ({doc['type']}) created.",
                data={"command_id": doc["command_id"], "type": doc["type"]},
            )
            if ea_socket.has_clients():
                ea_socket.push_command(doc)
                doc = commands.mark_delivered(doc["command_id"], now=now)
                bus.publish(
                    "INFO",
                    "command.delivered",
                    f"Command {doc['command_id']} ({doc['type']}) delivered via control socket.",
                    data={"command_id": doc["command_id"], "type": doc["type"], "channel": "socket"},
                )
        return doc, created

    ea_socket = EaSocketServer(
        host=settings.ea.socket_host,
        port=settings.ea.socket_port,
        session_token=socket_token,
        commands=commands,
        bus=bus,
        clock=clock,
        on_context=lambda message: apply_ea_context(message, source="socket"),
    )

    @asynccontextmanager
    async def _lifespan(app: FastAPI):
        if store.settings.ea.use_socket:
            if await ea_socket.start():
                bus.publish(
                    "INFO",
                    "engine.started",
                    f"Control socket listening on {settings.ea.socket_host}:{settings.ea.socket_port}.",
                )
            else:
                bus.publish(
                    "WARN",
                    "data.warning",
                    f"Control socket could not bind {settings.ea.socket_host}:{settings.ea.socket_port}; "
                    "EA control falls back to HTTP polling.",
                )
        try:
            yield
        finally:
            await ea_socket.stop()
            commands.close()

    app.router.lifespan_context = _lifespan
    app.state.store = store
    app.state.feed = feed
    app.state.storage = storage
    app.state.bar_store = bar_store
    app.state.profile = profile
    app.state.bus = bus
    app.state.ea = ea
    app.state.engine = engine
    app.state.commands = commands
    app.state.context = context_store
    app.state.ea_socket = ea_socket
    app.state.socket_session_token = socket_token
    app.state.evaluation = engine.evaluation
    app.state.clock = clock
    app.state.shutdown_callback = shutdown_callback
    app.state.restart_callback = restart_callback
    app.state.sse_stop = asyncio.Event()
    app.state.started_monotonic = time.monotonic()
    app.state.started_utc = format_utc(clock())

    def uptime_seconds() -> float:
        return round(time.monotonic() - app.state.started_monotonic, 3)

    def engine_status_block() -> dict[str, Any]:
        """Status jujur engine untuk EA/WebUI: OK | DEGRADED | ERROR."""

        now_dt = clock()
        reasons: list[str] = []
        cycle_event_types = ("bar.closed", "signal.published", "status.changed")
        last_cycle_utc: str | None = None
        for event in reversed(bus.history(limit=300)):
            if event.get("type") in cycle_event_types:
                last_cycle_utc = event.get("ts")
                break
        errors = bus.history(limit=100, level="ERROR")
        last_error_event = errors[-1] if errors else None
        if not engine.is_running:
            reasons.append("ENGINE_STOPPED")
        feed_name = getattr(engine.feed, "name", "fixture")
        if feed_name != "mt5":
            reasons.append("FEED_NOT_MT5")
        status = "OK"
        last_error = None
        if last_error_event is not None and (last_cycle_utc is None or str(last_error_event.get("ts")) >= last_cycle_utc):
            status = "ERROR"
            last_error = last_error_event.get("message")
        elif reasons:
            status = "DEGRADED"
        return {
            "status": status,
            "status_reasons": reasons,
            "feed": feed_name,
            "last_cycle_utc": last_cycle_utc,
            "last_error": last_error,
            "commands": commands.counts(),
        }

    def mt5_connected() -> bool:
        current_feed = engine.feed
        if getattr(current_feed, "name", "fixture") != "mt5":
            return False
        try:
            return bool(current_feed.is_connected())
        except Exception:
            return False

    def socket_client_count() -> int:
        try:
            return int(ea_socket.status().get("client_count", 0))
        except Exception:
            return 0

    def ea_engine_status(now: datetime) -> str:
        ctx = context_with_sync()
        ea_state = ea.state_snapshot(now)
        if not ea_state.get("online"):
            return "OFFLINE"
        if ctx.get("syncing"):
            return "SYNCING"
        active = store.settings.symbol
        broker = f"{active.symbol}{active.broker_suffix}"
        chart_symbol = str(ea_state.get("chart_symbol") or "").upper()
        if chart_symbol and chart_symbol not in (active.symbol, broker):
            return "MISMATCH"
        if ea_state.get("chart_timeframe") and ea_state.get("chart_timeframe") != active.timeframe:
            return "MISMATCH"
        return "ONLINE"

    def build_diagnostics(now: datetime) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        settings_now = store.settings
        feed_name = getattr(engine.feed, "name", "fixture")
        if not engine.is_running:
            items.append({
                "code": "ENGINE_STOPPED",
                "severity": "ERROR",
                "title": "Engine loop is not running",
                "detail": "The scheduler is stopped, so no new bars are processed.",
                "fix": "Press Start engine (or restart from the WebUI/terminal).",
            })
        if feed_name != "mt5":
            if settings_now.market_data.auto_reconnect_mt5:
                fix = (
                    "Open MetaTrader 5 and log in. The engine retries MT5 automatically "
                    f"every {settings_now.market_data.mt5_reconnect_interval_seconds}s."
                )
            else:
                fix = "Open MetaTrader 5, log in, then restart the engine with feed auto or mt5."
            items.append({
                "code": "FEED_FIXTURE",
                "severity": "WARN",
                "title": "MT5 feed not connected — using fixture data",
                "detail": "Market data comes from the deterministic fixture feed, not MetaTrader 5.",
                "fix": fix,
            })
        elif not mt5_connected():
            items.append({
                "code": "MT5_DISCONNECTED",
                "severity": "ERROR",
                "title": "MT5 feed is disconnected",
                "detail": "The engine selected the MT5 feed but the terminal is not answering.",
                "fix": "Check that MetaTrader 5 is running and logged in on this PC.",
            })
        ea_state = ea.state_snapshot(now)
        if not ea_state.get("online"):
            items.append({
                "code": "EA_OFFLINE",
                "severity": "WARN",
                "title": "EA Connector is offline",
                "detail": "No heartbeat or snapshot has arrived within the EA timeout.",
                "fix": "Attach PES_EA_Connector to a chart and allow WebRequest to http://127.0.0.1:8089.",
            })
        ctx = context_with_sync()
        if ctx.get("syncing"):
            items.append({
                "code": "CONTEXT_SYNCING",
                "severity": "INFO",
                "title": "Chart is switching to the active symbol/timeframe",
                "detail": (
                    f"Engine context is {ctx.get('symbol')}/{ctx.get('timeframe')}; "
                    f"EA chart is {ea_state.get('chart_symbol')}/{ea_state.get('chart_timeframe')}."
                ),
                "fix": "Wait a few seconds; the EA moves the chart automatically.",
            })
        elif ea_state.get("online") and ea_engine_status(now) == "MISMATCH":
            items.append({
                "code": "CHART_MISMATCH",
                "severity": "WARN",
                "title": "EA chart does not match the engine context",
                "detail": (
                    f"Engine context is {ctx.get('symbol')}/{ctx.get('timeframe')}; "
                    f"EA chart is {ea_state.get('chart_symbol')}/{ea_state.get('chart_timeframe')}."
                ),
                "fix": "Open the same symbol/timeframe in MT5 or change context in the WebUI title bar.",
            })
        if ea_state.get("online") and settings_now.ea.use_socket and socket_client_count() == 0:
            items.append({
                "code": "CONTROL_SOCKET_IDLE",
                "severity": "INFO",
                "title": "EA is using HTTP polling (control socket has no client)",
                "detail": f"Control socket is enabled on port {settings_now.ea.socket_port} but no EA is connected.",
                "fix": "Enable InpUseControlSocket and allow DLL/socket in the EA, or keep HTTP polling (it still works).",
            })
        status_block = engine_status_block()
        if status_block.get("last_error"):
            items.append({
                "code": "LAST_ERROR",
                "severity": "ERROR",
                "title": "Last engine cycle reported an error",
                "detail": str(status_block["last_error"]),
                "fix": "Open the Logs tab (level ERROR) to see the full trace.",
            })
        elif engine.last_reconnect_error() and feed_name != "mt5":
            items.append({
                "code": "MT5_RECONNECT_PENDING",
                "severity": "INFO",
                "title": "Waiting for MT5 to become available",
                "detail": str(engine.last_reconnect_error()),
                "fix": "Open MetaTrader 5 and log in; the engine keeps retrying automatically.",
            })
        dq = engine.last_data_quality()
        if dq is not None and dq.get("fresh") is False:
            items.append({
                "code": "DATA_STALE",
                "severity": "WARN",
                "title": "Last market data snapshot is stale",
                "detail": str(dq.get("reason") or dq.get("status") or "fresh=false"),
                "fix": "Check the MT5 chart and the EA heartbeat; the terminal may be closed or in a weekend gap.",
            })
        last_signal = engine.last_signal()
        if last_signal is None and engine.is_running:
            items.append({
                "code": "NO_SIGNAL_YET",
                "severity": "INFO",
                "title": "No signal has been computed yet",
                "detail": "The engine waits for enough bars / the next bar close.",
                "fix": "Press Recompute in the WebUI or wait for the next closed bar.",
            })
        return items

    # ------------------------------------------------------------ error handlers
    @app.exception_handler(ApiError)
    async def _api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.fields)

    @app.exception_handler(SettingsValidationError)
    async def _settings_error_handler(_request: Request, exc: SettingsValidationError) -> JSONResponse:
        return error_response(422, "VALIDATION_ERROR", "Settings validation failed.", exc.fields)

    @app.exception_handler(ContractError)
    async def _contract_error_handler(_request: Request, exc: ContractError) -> JSONResponse:
        fields: dict[str, str] = {}
        for item in exc.errors:
            path, _, message = item.partition(": ")
            fields[path or "<root>"] = message or item
        return error_response(
            422,
            "VALIDATION_ERROR",
            f"{exc.contract} contract validation failed.",
            fields,
        )

    @app.exception_handler(RequestValidationError)
    async def _request_validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        fields: dict[str, str] = {}
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
            fields[loc] = str(err.get("msg", "invalid value"))
        return error_response(422, "VALIDATION_ERROR", "Request validation failed.", fields)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        try:
            code = HTTPStatus(exc.status_code).name
        except ValueError:
            code = "HTTP_ERROR"
        return error_response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(ConfigError)
    async def _config_error_handler(_request: Request, exc: ConfigError) -> JSONResponse:
        return error_response(500, "CONFIG_ERROR", str(exc))

    @app.exception_handler(CommandError)
    async def _command_error_handler(_request: Request, exc: CommandError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.fields)

    @app.exception_handler(Exception)
    async def _unhandled_error_handler(_request: Request, exc: Exception) -> JSONResponse:
        # Detail exception hanya masuk log engine, tidak dikirim ke client.
        try:
            bus.publish(
                "ERROR",
                "error",
                f"Unhandled server error: {type(exc).__name__}: {exc}",
                data={"request_id": _REQUEST_ID.get()},
            )
        except Exception:
            pass
        return error_response(500, "INTERNAL_ERROR", "Unexpected server error.")

    # ------------------------------------------------------------------- system
    @app.get("/api/v1/health", tags=["system"])
    def health() -> dict[str, Any]:
        now = clock()
        status_block = engine_status_block()
        ea_state = ea.state_snapshot(now)
        last_cycle = engine.last_cycle_utc()
        return {
            "status": "ok",
            "service": ENGINE_NAME,
            "version": ENGINE_VERSION,
            "phase": PHASE,
            "schema_version": SCHEMA_VERSION,
            "uptime_seconds": uptime_seconds(),
            "engine_status": status_block["status"],
            "feed": getattr(engine.feed, "name", "fixture"),
            "mt5_connected": mt5_connected(),
            "ea_online": bool(ea_state.get("online")),
            "ea_engine_status": ea_engine_status(now),
            "socket_clients": socket_client_count(),
            "last_cycle": format_utc(last_cycle) if last_cycle is not None else None,
            "last_error": status_block.get("last_error"),
        }

    @app.get("/api/v1/status", tags=["system"])
    def status() -> dict[str, Any]:
        current = store.settings
        now = clock()
        template = store.registry.get(current.strategy.template)
        last_signal = engine.last_signal()
        signal_summary = None
        if last_signal is not None:
            signal_summary = {
                "id": last_signal["id"],
                "action_label": last_signal["action_label"],
                "action": last_signal["action"],
                "gate": last_signal["gate"],
                "direction": last_signal["direction"],
                "status": last_signal["status"],
                "trend_regime": last_signal["trend_regime"],
                "probability": last_signal["probability"],
                "confidence": last_signal["confidence"],
                "generated_utc": last_signal["generated_utc"],
                "expires_at_utc": last_signal["expires_at_utc"],
                "as_of_bar_close_utc": last_signal["as_of_bar_close_utc"],
                "status_reasons": last_signal["status_reasons"],
                "reasons": last_signal["reasons"],
            }
        last_cycle = engine.last_cycle_utc()
        return {
            "service": {"name": ENGINE_NAME, "version": ENGINE_VERSION, "phase": PHASE, "schema_version": SCHEMA_VERSION},
            "server_utc": format_utc(now),
            "engine": {
                "running": engine.is_running,
                "started_utc": app.state.started_utc,
                "uptime_seconds": uptime_seconds(),
                "last_cycle_utc": format_utc(last_cycle) if last_cycle is not None else None,
            },
            "active": {
                "symbol": current.symbol.symbol,
                "broker_symbol": f"{current.symbol.symbol}{current.symbol.broker_suffix}",
                "timeframe": current.symbol.timeframe,
                "horizon_bars": current.symbol.horizon_bars,
                "template_id": template.id,
                "template_version": template.version,
                "template_name": template.name,
                "template_status": template.status,
                "feed": getattr(engine.feed, "name", "fixture"),
            },
            "status": engine.last_status(),
            "signal": signal_summary,
            "data_quality": engine.last_data_quality(),
            "market": engine.last_market(),
            "history_quality": bar_store.stats(current.symbol.symbol, current.symbol.timeframe),
            "sync": engine.last_sync(),
            "ea": ea.state_snapshot(now),
            "context": context_with_sync(),
            "health": {
                "feed": getattr(engine.feed, "name", "fixture"),
                "mt5_connected": mt5_connected(),
                "ea_online": bool(ea.state_snapshot(now).get("online")),
                "ea_engine_status": ea_engine_status(now),
                "socket_clients": socket_client_count(),
                "last_cycle": format_utc(last_cycle) if last_cycle is not None else None,
                "last_error": engine_status_block().get("last_error"),
            },
            "diagnostics": build_diagnostics(now),
        }

    # ------------------------------------------------------- broker & data L0
    @app.get("/api/v1/broker/profile", tags=["data"])
    def broker_profile() -> dict[str, Any]:
        return engine.broker_profile(now=clock())

    @app.put("/api/v1/broker/overrides", tags=["data"])
    async def broker_overrides(request: Request) -> dict[str, Any]:
        try:
            payload = await request.json()
        except Exception as exc:
            raise ApiError(400, "INVALID_JSON", "Request body must be valid JSON.") from exc
        try:
            return engine.set_broker_overrides(payload, now=clock())
        except BrokerProfileError as exc:
            raise ApiError(422, "VALIDATION_ERROR", "Broker profile validation failed.", exc.fields) from exc

    @app.get("/api/v1/data/quality", tags=["data"])
    def data_quality() -> dict[str, Any]:
        return engine.quality_summary(now=clock())

    # ------------------------------------------------------------------- signal
    @app.get("/api/v1/signal", tags=["signal"])
    def get_signal(
        symbol: str | None = Query(default=None, max_length=32),
        timeframe: str | None = Query(default=None, max_length=4),
    ) -> JSONResponse:
        current = store.settings
        active_symbol = current.symbol.symbol
        active_broker = f"{active_symbol}{current.symbol.broker_suffix}"
        active_timeframe = current.symbol.timeframe
        if symbol is not None or timeframe is not None:
            requested_symbol = (symbol or active_symbol).upper()
            requested_timeframe = (timeframe or active_timeframe).upper()
            if requested_symbol not in (active_symbol, active_broker) or requested_timeframe != active_timeframe:
                raise ApiError(
                    409,
                    "SYMBOL_MISMATCH",
                    f"Active engine symbol/timeframe is {active_symbol}/{active_timeframe}; "
                    f"requested {requested_symbol}/{requested_timeframe}.",
                )
        last_signal = engine.last_signal()
        if last_signal is None:
            raise ApiError(
                404,
                "NO_SIGNAL",
                f"No signal has been computed yet for {active_symbol}/{active_timeframe}.",
            )
        content = dict(last_signal)
        content["engine"] = engine_status_block()
        return JSONResponse(content=content)

    @app.get("/api/v1/signals", tags=["signal"])
    def list_signals(
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        symbol: str | None = Query(default=None, max_length=32),
        timeframe: str | None = Query(default=None, max_length=4),
        status_filter: str | None = Query(default=None, alias="status", max_length=32),
        action_label: str | None = Query(default=None, max_length=32),
        template_id: str | None = Query(default=None, max_length=32),
    ) -> dict[str, Any]:
        docs = storage.read_signal_log()
        matched: list[dict[str, Any]] = []
        for doc in reversed(docs):
            if symbol and doc.get("symbol") != symbol.upper():
                continue
            if timeframe and doc.get("timeframe") != timeframe.upper():
                continue
            if status_filter and doc.get("status") != status_filter:
                continue
            if action_label and doc.get("action_label") != action_label:
                continue
            if template_id and doc.get("preset", {}).get("template_id") != template_id:
                continue
            matched.append(doc)
        items = []
        outcome_cache: dict[str, Any] = {}
        for doc in matched[offset : offset + limit]:
            outcome = engine.signal_outcome(doc, now=clock(), cache=outcome_cache)
            items.append(
                {
                    "id": doc.get("id"),
                    "symbol": doc.get("symbol"),
                    "timeframe": doc.get("timeframe"),
                    "template_id": doc.get("preset", {}).get("template_id"),
                    "as_of_bar_close_utc": doc.get("as_of_bar_close_utc"),
                    "generated_utc": doc.get("generated_utc"),
                    "expires_at_utc": doc.get("expires_at_utc"),
                    "status": doc.get("status"),
                    "action_label": doc.get("action_label"),
                    "action": doc.get("action"),
                    "gate": doc.get("gate"),
                    "direction": doc.get("direction"),
                    "trend_regime": doc.get("trend_regime"),
                    "probability": doc.get("probability"),
                    "confidence": doc.get("confidence"),
                    "outcome": outcome.get("outcome"),
                    "outcome_detail": outcome.get("outcome_detail"),
                }
            )
        return {"total": len(matched), "limit": limit, "offset": offset, "items": items}

    @app.get("/api/v1/signals/{signal_id}", tags=["signal"])
    def get_signal_by_id(signal_id: str) -> dict[str, Any]:
        doc = storage.find_signal(signal_id)
        if doc is None:
            raise ApiError(404, "NOT_FOUND", f"Signal '{signal_id}' was not found.")
        outcome = engine.signal_outcome(doc, now=clock())
        return {**doc, "outcome": outcome.get("outcome"), "outcome_detail": outcome.get("outcome_detail")}

    # ------------------------------------------------------------ market state
    @app.get("/api/v1/market-state/latest", tags=["market_state"])
    def get_market_state_latest() -> dict[str, Any]:
        doc = engine.latest_market_state()
        if doc is None:
            raise ApiError(
                404,
                "NO_MARKET_STATE",
                "No L1 market state has been computed yet. Run a recompute or wait for the next bar close.",
            )
        return doc

    @app.get("/api/v1/evaluation/summary", tags=["market_state"])
    def get_evaluation_summary() -> dict[str, Any]:
        doc = engine.latest_evaluation()
        wf = engine.latest_walk_forward()
        run = engine.evaluation.run_status()
        active_report = wf.get("active") if isinstance(wf.get("active"), dict) else {}
        release_gate = active_report.get("release_gate") if isinstance(active_report.get("release_gate"), dict) else {}
        walk_forward = {
            "available": bool(wf.get("available")),
            "generated_utc": wf.get("generated_utc"),
            "active_template_id": wf.get("active_template_id"),
            "verdict": wf.get("verdict"),
            "active": wf.get("active"),
            "comparison": wf.get("comparison") or [],
            "artifacts": wf.get("artifacts") or {},
            "stale": bool(wf.get("stale")),
            "stale_reasons": wf.get("stale_reasons") or [],
            "current_settings": wf.get("current_settings"),
            "evaluated_settings": wf.get("evaluated_settings"),
            "failed_criteria": release_gate.get("failed_criteria") or [],
            "insufficient_reasons": release_gate.get("insufficient_reasons") or [],
        }
        return {
            "available": doc is not None,
            "evaluation": doc,
            "walk_forward": walk_forward,
            "forward": engine.forward_report(),
            "run": run,
        }

    @app.get("/api/v1/forward/summary", tags=["evaluation"])
    def get_forward_summary(refresh: bool = Query(default=False)) -> dict[str, Any]:
        return engine.forward_report(ttl_seconds=0.0 if refresh else 10.0)

    @app.get("/api/v1/models", tags=["evaluation"])
    def list_models() -> dict[str, Any]:
        registry = ModelRegistry(storage.root)
        entries = registry.entries()
        return {
            "schema_version": REGISTRY_SCHEMA_VERSION,
            "available": bool(entries),
            "models": entries,
        }

    @app.post("/api/v1/evaluation/run", tags=["evaluation"])
    def run_evaluation() -> JSONResponse:
        started = engine.evaluation.start()
        if not started:
            raise ApiError(409, "EVALUATION_RUNNING", "A walk-forward evaluation is already running.")
        return JSONResponse(status_code=202, content={"status": "started", "run": engine.evaluation.run_status()})

    # ------------------------------------------------------------------- engine
    @app.post("/api/v1/engine/recompute", tags=["engine"])
    def engine_recompute() -> dict[str, Any]:
        return engine.compute_once(trigger="recompute")

    @app.post("/api/v1/engine/start", tags=["engine"])
    def engine_start() -> dict[str, Any]:
        changed = engine.start()
        return {"running": engine.is_running, "changed": changed}

    @app.post("/api/v1/engine/stop", tags=["engine"])
    def engine_stop() -> dict[str, Any]:
        changed = engine.stop()
        return {"running": engine.is_running, "changed": changed}

    @app.post("/api/v1/engine/shutdown", tags=["engine"])
    async def engine_shutdown() -> dict[str, Any]:
        app.state.sse_stop.set()
        engine.stop()
        callback = app.state.shutdown_callback
        if callback is not None:
            callback()
        return {"shutting_down": True}

    @app.post("/api/v1/engine/restart", tags=["engine"])
    async def engine_restart(request: Request) -> dict[str, Any]:
        raw = await request.body()
        feed_choice: str | None = None
        if raw and raw.strip():
            try:
                payload = json.loads(raw)
            except Exception as exc:
                raise ApiError(400, "INVALID_JSON", "Request body must be valid JSON.") from exc
            if not isinstance(payload, dict):
                raise ApiError(
                    422,
                    "VALIDATION_ERROR",
                    "Request body must be a JSON object.",
                    {"body": "must be an object"},
                )
            feed_choice = payload.get("feed")
            if feed_choice is not None and feed_choice not in FEED_CHOICES:
                raise ApiError(
                    422,
                    "VALIDATION_ERROR",
                    "Invalid feed choice.",
                    {"feed": "must be one of auto, fixture, mt5"},
                )
        was_running = engine.is_running
        app.state.sse_stop.set()
        engine.stop()
        callback = app.state.restart_callback
        if callback is not None:
            callback(feed_choice)
            return {"restarting": True, "feed": feed_choice or feed.name, "running": engine.is_running}
        if was_running:
            engine.start()
        return {"restarting": False, "feed": feed.name, "running": engine.is_running}

    # ----------------------------------------------------------------- settings
    @app.get("/api/v1/settings", tags=["settings"])
    def get_settings() -> dict[str, Any]:
        return {
            "settings": store.raw_settings(),
            "read_only_fields": ["general.host", "general.port", "schema_version"],
        }

    @app.put("/api/v1/settings", tags=["settings"])
    async def put_settings(request: Request) -> dict[str, Any]:
        try:
            payload = await request.json()
        except Exception as exc:
            raise ApiError(400, "INVALID_JSON", "Request body must be valid JSON.") from exc
        old_settings = store.settings
        updated, diff = store.update_settings(payload)
        context_info = None
        sync_command_id = None
        old_key = (old_settings.symbol.symbol, old_settings.symbol.timeframe, old_settings.symbol.broker_suffix)
        new_key = (updated.symbol.symbol, updated.symbol.timeframe, updated.symbol.broker_suffix)
        if new_key != old_key:
            broker_symbol = f"{updated.symbol.symbol}{updated.symbol.broker_suffix}"
            ctx, changed = context_store.apply_webui(
                symbol=updated.symbol.symbol,
                timeframe=updated.symbol.timeframe,
                broker_symbol=broker_symbol,
                now=clock(),
            )
            if changed:
                publish_context_changed(ctx, "webui")
                cmd, _created = enqueue_command(
                    "sync_context",
                    {
                        "symbol": ctx["symbol"],
                        "broker_symbol": ctx["broker_symbol"],
                        "timeframe": ctx["timeframe"],
                        "context_rev": ctx["context_rev"],
                    },
                    f"context-sync-{ctx['context_rev']}-{ctx['symbol']}-{ctx['timeframe']}",
                )
                sync_command_id = cmd["command_id"]
                ea_socket.push_context(ctx)
                context_info = ctx
        result: dict[str, Any] = {
            "settings": updated.model_dump(mode="json"),
            "diff": diff,
            "context": context_with_sync(),
        }
        if context_info is not None:
            result["sync_command_id"] = sync_command_id
        return result

    @app.get("/api/v1/templates", tags=["settings"])
    def get_templates() -> dict[str, Any]:
        summary, active = store.templates_summary()
        wf = engine.evaluation.latest()
        current = store.settings
        reports_doc = wf.get("templates") if isinstance(wf.get("templates"), dict) else {}
        comparison = {row.get("template_id"): row for row in (wf.get("comparison") or []) if isinstance(row, dict)}
        for entry in summary:
            row = comparison.get(entry.get("id"))
            report = reports_doc.get(entry.get("id"))
            entry_stale = False
            entry_reasons: list[str] = []
            if isinstance(report, dict):
                if report.get("symbol") != current.symbol.symbol:
                    entry_stale = True
                    entry_reasons.append(
                        f"Dievaluasi untuk symbol {report.get('symbol')}, setting aktif {current.symbol.symbol}."
                    )
                if report.get("timeframe") != current.symbol.timeframe:
                    entry_stale = True
                    entry_reasons.append(
                        f"Dievaluasi untuk timeframe {report.get('timeframe')}, setting aktif {current.symbol.timeframe}."
                    )
            if row and entry.get("id") == wf.get("active_template_id") and wf.get("stale"):
                entry_stale = True
                entry_reasons = list(dict.fromkeys(entry_reasons + list(wf.get("stale_reasons") or [])))
            entry["stale"] = entry_stale
            entry["stale_reasons"] = entry_reasons
            if entry_stale and row:
                entry["release_status"] = "stale"
            else:
                entry["release_status"] = (row.get("verdict") or "NOT_EVALUATED").lower() if row else "not_evaluated"
            entry["evaluation"] = row
        return {
            "active": active,
            "templates": summary,
            "evaluation_stale": bool(wf.get("stale")),
            "evaluation_stale_reasons": wf.get("stale_reasons") or [],
            "current_settings": wf.get("current_settings"),
        }

    # --------------------------------------------------------------------- logs
    @app.get("/api/v1/logs", tags=["logs"])
    def get_logs(
        limit: int = Query(default=500, ge=1, le=2000),
        level: str | None = Query(default=None, max_length=8),
        type_filter: str | None = Query(default=None, alias="type", max_length=40),
        q: str | None = Query(default=None, max_length=120),
    ) -> dict[str, Any]:
        if level is not None and level not in _LEVELS:
            raise ApiError(
                422,
                "VALIDATION_ERROR",
                "Invalid log level filter.",
                {"level": "must be one of DEBUG, INFO, WARN, ERROR"},
            )
        events = bus.history(limit=limit, level=level, event_type=type_filter, query=q)
        return {"events": events, "count": len(events)}

    @app.get("/events", tags=["logs"])
    async def events_stream(request: Request) -> StreamingResponse:
        async def generator():
            sub_id, queue = bus.subscribe()
            stop_event = app.state.sse_stop
            try:
                yield ": connected\n\n"
                while not stop_event.is_set():
                    if await request.is_disconnected():
                        break
                    getter = asyncio.create_task(queue.get())
                    stopper = asyncio.create_task(stop_event.wait())
                    done, pending = await asyncio.wait(
                        {getter, stopper}, timeout=15.0, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in pending:
                        task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    if stopper in done:
                        break
                    if not done:
                        yield ": keep-alive\n\n"
                        continue
                    if getter in done and not getter.cancelled():
                        yield _sse_format(getter.result())
                if stop_event.is_set():
                    yield 'event: shutdown\ndata: {"status": "shutting_down"}\n\n'
            except asyncio.CancelledError:
                raise
            finally:
                bus.unsubscribe(sub_id)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "close",
                "X-Accel-Buffering": "no",
            },
        )

    # ----------------------------------------------------------------------- EA
    @app.post("/api/v1/ea/handshake", tags=["ea"])
    def ea_handshake(payload: EaHandshakeRequest) -> dict[str, Any]:
        body = payload.model_dump(exclude_none=True)
        result = ea.handshake(body, now=clock())
        current = store.settings
        active_broker_symbol = f"{current.symbol.symbol}{current.symbol.broker_suffix}"
        requested_symbol = str(body.get("symbol") or "")
        requested_timeframe = str(body.get("timeframe") or "")
        socket_enabled = current.ea.use_socket
        return {
            "accepted": True,
            "engine_version": ENGINE_VERSION,
            "schema_version": SCHEMA_VERSION,
            **result,
            "context": {
                "symbol": context_store.snapshot()["symbol"],
                "broker_symbol": active_broker_symbol,
                "timeframe": context_store.snapshot()["timeframe"],
                "context_rev": context_store.snapshot()["context_rev"],
                "updated_by": context_store.snapshot()["updated_by"],
                "updated_utc": context_store.snapshot()["updated_utc"],
                "syncing": context_with_sync()["syncing"],
                "requested_symbol": requested_symbol,
                "requested_timeframe": requested_timeframe,
                "symbol_match": requested_symbol in (current.symbol.symbol, active_broker_symbol),
                "timeframe_match": requested_timeframe == current.symbol.timeframe,
                "sync_required": requested_timeframe != current.symbol.timeframe
                or requested_symbol not in (current.symbol.symbol, active_broker_symbol),
            },
            "engine": engine_status_block(),
            "socket": {
                "enabled": socket_enabled,
                "host": current.ea.socket_host,
                "port": current.ea.socket_port,
                "session_token": socket_token if socket_enabled else None,
            },
        }

    @app.post("/api/v1/ea/heartbeat", tags=["ea"])
    def ea_heartbeat(payload: EaHeartbeatRequest) -> dict[str, Any]:
        result = ea.heartbeat(payload.model_dump(exclude_none=True), now=clock())
        return {
            "ok": True,
            "online": result["online"],
            "server_utc": format_utc(clock()),
            "request_snapshot": store.settings.ea.request_snapshot,
            "engine": engine_status_block(),
        }

    @app.post("/api/v1/ea/snapshot", tags=["ea"])
    def ea_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
        validate_document("ea_snapshot", payload)
        now = clock()
        stored = storage.write_snapshot(payload, now=now)
        ea.snapshot(payload, now=now)
        profile.record_snapshot(payload, now=now)
        current = store.settings
        return {
            "ok": True,
            "received_utc": format_utc(now),
            "snapshot_id": stored["snapshot_id"],
            "active_symbol": current.symbol.symbol,
            "active_timeframe": current.symbol.timeframe,
        }

    @app.post("/api/v1/ea/signal-ack", tags=["ea"])
    def ea_signal_ack(payload: EaSignalAckRequest) -> dict[str, Any]:
        now = clock()
        doc = payload.model_dump(exclude_none=True)
        doc["received_utc"] = format_utc(now)
        storage.write_ack(doc)
        ea.ack(doc, now=now)
        engine.record_ack(doc)
        return {"ok": True}

    @app.get("/api/v1/ea/config", tags=["ea"])
    def ea_config() -> dict[str, Any]:
        indicators = store.ea_indicators()
        current = store.settings
        return {
            "schema_version": indicators.schema_version,
            "indicators": indicators.indicators,
            "heartbeat_seconds": current.ea.heartbeat_seconds,
            "snapshot_interval_seconds": current.ea.snapshot_interval_seconds,
            "use_socket": current.ea.use_socket,
            "socket_enabled": current.ea.use_socket,
            "socket_port": current.ea.socket_port,
        }

    # ----------------------------------------------------- control commands (non-trading)
    @app.post("/api/v1/ea/commands", tags=["ea"])
    def create_command(request: Request, payload: dict[str, Any]) -> JSONResponse:
        now = clock()
        idempotency_key = request.headers.get("Idempotency-Key")
        if not idempotency_key:
            raise ApiError(422, "VALIDATION_ERROR", "Idempotency-Key header is required.", {"Idempotency-Key": "required"})
        if not isinstance(payload, dict):
            raise ApiError(422, "VALIDATION_ERROR", "Request body must be a JSON object.")
        command_type = payload.get("type")
        params = payload.get("params") or {}
        doc, created = enqueue_command(command_type, params, idempotency_key)
        if created:
            return JSONResponse(status_code=202, content=doc)
        return JSONResponse(status_code=200, content=doc)

    @app.post("/api/v1/ea/context", tags=["ea"])
    def ea_context(payload: EaContextRequest) -> dict[str, Any]:
        return apply_ea_context(payload.model_dump(exclude_none=True), source="http")

    @app.post("/api/v1/ea/commands/next", tags=["ea"])
    def next_command(payload: dict[str, Any] | None = None) -> JSONResponse:
        body = payload if isinstance(payload, dict) else {}
        doc = commands.next_pending(now=clock(), ea_id=body.get("ea_id"))
        if doc is None:
            return Response(status_code=204)
        bus.publish(
            "INFO",
            "command.delivered",
            f"Command {doc['command_id']} ({doc['type']}) delivered via HTTP polling.",
            data={"command_id": doc["command_id"], "type": doc["type"], "channel": "http"},
        )
        return JSONResponse(content={"command": doc, "server_utc": format_utc(clock())})

    @app.post("/api/v1/ea/commands/{command_id}/result", tags=["ea"])
    def command_result(command_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApiError(422, "VALIDATION_ERROR", "Request body must be a JSON object.")
        doc = commands.record_result(
            command_id,
            status=payload.get("status"),
            error=payload.get("error"),
            result=payload.get("result") if isinstance(payload.get("result"), dict) else None,
            now=clock(),
        )
        bus.publish(
            "INFO" if doc["status"] == "done" else "WARN",
            "command.result",
            f"Command {doc['command_id']} ({doc['type']}) finished: {doc['status']}"
            + (f" — {doc['error']}" if doc["error"] else ""),
            data={
                "command_id": doc["command_id"],
                "type": doc["type"],
                "status": doc["status"],
                "error": doc["error"],
            },
        )
        return doc

    @app.get("/api/v1/ea/commands", tags=["ea"])
    def list_commands(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        status: str | None = Query(default=None, max_length=16),
    ) -> dict[str, Any]:
        docs = commands.list(limit=limit, offset=offset, status=status, now=clock())
        return {"count": len(docs), "total": commands.counts(), "commands": docs}

    @app.get("/api/v1/ea/commands/{command_id}", tags=["ea"])
    def command_detail(command_id: str) -> dict[str, Any]:
        return commands.get(command_id)

    @app.get("/api/v1/control/status", tags=["ea"])
    def control_status() -> dict[str, Any]:
        return {
            "allowed_types": list(COMMAND_TYPES),
            "commands": commands.counts(),
            "socket": ea_socket.status(),
            "engine": engine_status_block(),
        }

    # -------------------------------------------------------------------- WebUI
    static_dir = Path(webui_dir) if webui_dir is not None else REPO_ROOT / "webui"
    if static_dir.is_dir():

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(
                static_dir / "index.html",
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-cache"},
            )

        app.mount("/", StaticFiles(directory=static_dir, html=True), name="webui")

    return app


def __getattr__(name: str) -> Any:
    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
