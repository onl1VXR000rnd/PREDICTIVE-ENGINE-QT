"""Adapter data feed MetaTrader5 (L0): backfill + incremental + auto suffix.

Paket Python `MetaTrader5` hanya tersedia di Windows. Modul ini tidak
mengimpornya sampai connect() dipanggil sehingga test di Linux dapat memakai
client injectable (duck-typed) tanpa dependensi tersebut.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from core.contracts import tf_minutes
from core.data_feed import Bar, DataFeed

MAX_BARS_PER_REQUEST = 5000

# Kandidat sufiks broker umum, dicoba setelah nama exact dan sufiks konfigurasi.
SYMBOL_SUFFIX_CANDIDATES: tuple[str, ...] = (
    "",
    ".m",
    "m",
    ".pro",
    ".ecn",
    ".raw",
    ".r",
    "+",
    "#",
    "-ECN",
    ".i",
    "i",
    "_i",
    ".c",
    "c",
    ".a",
)


def _rate_value(rate: Any, name: str, index: int) -> Any:
    """Ambil field dari numpy structured scalar, dict, atau tuple/list."""

    if isinstance(rate, dict):
        return rate[name]
    if hasattr(rate, name):
        return getattr(rate, name)
    if isinstance(rate, (tuple, list)):
        return rate[index]
    if hasattr(rate, "dtype") and getattr(rate.dtype, "names", None):
        return rate[name]
    raise TypeError(f"Unsupported rate row type: {type(rate).__name__}")


class MT5Feed(DataFeed):
    """Feed candle closed dari MT5 Python API dengan resolusi sufiks otomatis."""

    name = "mt5"
    broker_aligned = True

    def __init__(
        self,
        *,
        client: Any | None = None,
        broker_symbol: str | None = None,
        gmt_offset_minutes: int = 0,
        probe_bars: int = MAX_BARS_PER_REQUEST,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self._configured_broker_symbol = broker_symbol or None
        self._gmt_offset_minutes = int(gmt_offset_minutes)
        self._probe_bars = max(1, int(probe_bars))
        self._resolved: dict[str, str] = {}
        self._lock = threading.RLock()
        self._connected = False

    # ------------------------------------------------------------- lifecycle
    def connect(self) -> None:
        with self._lock:
            if self._client is None:
                try:
                    import MetaTrader5 as mt5  # type: ignore[import-not-found]
                except ImportError as exc:
                    raise RuntimeError(
                        "MetaTrader5 Python package is not installed (Windows only)."
                    ) from exc
                init_fn = getattr(mt5, "initialize", None)
                if callable(init_fn) and not init_fn():
                    raise RuntimeError(f"MT5 initialize() failed: {getattr(mt5, 'last_error', lambda: None)()}")
                self._client = mt5
                self._owns_client = True
                # Paket MetaTrader5 resmi tidak punya is_connected(); initialize()
                # yang sukses adalah bukti koneksi IPC ke terminal.
                if not callable(getattr(mt5, "is_connected", None)):
                    self._connected = True
            else:
                init_fn = getattr(self._client, "initialize", None)
                if callable(init_fn) and not self.is_connected():
                    if not init_fn():
                        raise RuntimeError("MT5 initialize() failed")
                    if not callable(getattr(self._client, "is_connected", None)):
                        self._connected = True
            if not self.is_connected():
                raise RuntimeError("MetaTrader5 terminal is not connected.")
            self._connected = True

    def shutdown(self) -> None:
        with self._lock:
            if self._client is not None and self._owns_client:
                fn = getattr(self._client, "shutdown", None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
            self._connected = False

    def is_connected(self) -> bool:
        client = self._client
        if client is None:
            return False
        fn = getattr(client, "is_connected", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return False
        return self._connected

    def clock(self) -> datetime | None:
        return None

    # -------------------------------------------------------------- metadata
    def set_gmt_offset(self, minutes: int) -> None:
        self._gmt_offset_minutes = int(minutes)

    def _available_symbols(self) -> list[str]:
        client = self._client
        if client is None:
            return []
        fn = getattr(client, "symbols_get", None)
        if not callable(fn):
            return []
        try:
            items = fn()
        except TypeError:
            try:
                items = fn("*")
            except Exception:
                return []
        except Exception:
            return []
        names: list[str] = []
        try:
            item_list = list(items) if items is not None else []
        except TypeError:
            item_list = []
        for item in item_list:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                name = item.get("name")
                if name:
                    names.append(str(name))
            else:
                name = getattr(item, "name", None)
                if name:
                    names.append(str(name))
        return names

    def resolve_symbol(self, symbol: str) -> str:
        """Pilih nama simbol broker: konfigurasi -> exact -> sufiks -> prefix match."""

        with self._lock:
            if self._configured_broker_symbol:
                return self._configured_broker_symbol
            base = symbol.upper()
            cached = self._resolved.get(base)
            if cached:
                return cached

            names = self._available_symbols()
            by_upper = {name.upper(): name for name in names}
            chosen: str | None = None
            for suffix in SYMBOL_SUFFIX_CANDIDATES:
                candidate = (base + suffix).upper()
                if candidate in by_upper:
                    chosen = by_upper[candidate]
                    break
            if chosen is None:
                # Broker dengan sufiks tak dikenal: ambil nama terpendek yang diawali base.
                prefixes = sorted(
                    (name for name in names if name.upper().startswith(base)),
                    key=lambda n: (len(n), n),
                )
                if prefixes:
                    chosen = prefixes[0]
            resolved = chosen or base
            self._resolved[base] = resolved
            return resolved

    def _symbol_info(self, broker_symbol: str) -> Any:
        client = self._client
        if client is None:
            return None
        fn = getattr(client, "symbol_info", None)
        if not callable(fn):
            return None
        try:
            return fn(broker_symbol)
        except Exception:
            return None

    def _symbol_select(self, broker_symbol: str) -> None:
        client = self._client
        fn = getattr(client, "symbol_select", None)
        if callable(fn):
            try:
                fn(broker_symbol, True)
            except Exception:
                pass

    @staticmethod
    def _info_attr(info: Any, name: str, default: Any = None) -> Any:
        if info is None:
            return default
        if isinstance(info, dict):
            return info.get(name, default)
        return getattr(info, name, default)

    def _pip_size(self, broker_symbol: str, digits: int | None = None, point: float | None = None) -> float:
        info = self._symbol_info(broker_symbol)
        if digits is None:
            digits = int(self._info_attr(info, "digits", 2) or 2)
        if point is None:
            point = float(self._info_attr(info, "point", 0.01) or 0.01)
        return point * 10 if digits in (2, 3, 5) else point

    def spread_pips(self, symbol: str) -> float:
        broker_symbol = self.resolve_symbol(symbol)
        client = self._client
        tick_fn = getattr(client, "symbol_info_tick", None) if client is not None else None
        if callable(tick_fn):
            try:
                tick = tick_fn(broker_symbol)
                bid = float(self._info_attr(tick, "bid", 0.0) or 0.0)
                ask = float(self._info_attr(tick, "ask", 0.0) or 0.0)
                pip = self._pip_size(broker_symbol)
                if pip > 0 and ask >= bid and ask > 0:
                    return round((ask - bid) / pip, 2)
            except Exception:
                pass
        info = self._symbol_info(broker_symbol)
        point = float(self._info_attr(info, "point", 0.01) or 0.01)
        spread_points = float(self._info_attr(info, "spread", 0.0) or 0.0)
        pip = self._pip_size(broker_symbol, point=point)
        return round(spread_points * point / pip, 2) if pip > 0 else 0.0

    # ------------------------------------------------------------------ data
    def _timeframe_const(self, timeframe: str) -> Any:
        tf_minutes(timeframe)
        const_name = f"TIMEFRAME_{timeframe.upper()}"
        client = self._client
        if client is not None and hasattr(client, const_name):
            return getattr(client, const_name)
        try:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("MetaTrader5 timeframe constants are unavailable.") from exc
        return getattr(mt5, const_name)

    def _server_now(self, broker_symbol: str) -> datetime | None:
        client = self._client
        tick_fn = getattr(client, "symbol_info_tick", None) if client is not None else None
        if not callable(tick_fn):
            return None
        try:
            tick = tick_fn(broker_symbol)
            stamp = self._info_attr(tick, "time", None)
            if stamp is None:
                return None
            return datetime.fromtimestamp(int(stamp), tz=timezone.utc)
        except Exception:
            return None

    def _to_bar(self, rate: Any, tf_seconds: int, server_now: datetime | None) -> Bar | None:
        stamp = int(_rate_value(rate, "time", 0))
        open_utc = datetime.fromtimestamp(stamp, tz=timezone.utc) - timedelta(
            minutes=self._gmt_offset_minutes
        )
        if server_now is not None:
            # Buang bar yang masih terbentuk: tutupnya melewati jam server (wall-clock broker).
            if open_utc + timedelta(minutes=self._gmt_offset_minutes) + timedelta(seconds=tf_seconds) > server_now:
                return None
        return Bar(
            open_time_utc=open_utc,
            open=float(_rate_value(rate, "open", 1)),
            high=float(_rate_value(rate, "high", 2)),
            low=float(_rate_value(rate, "low", 3)),
            close=float(_rate_value(rate, "close", 4)),
            tick_volume=int(_rate_value(rate, "tick_volume", 5) or 0),
            spread_points=int(_rate_value(rate, "spread", 6) or 0),
        )

    def _fetch_raw(self, broker_symbol: str, timeframe: str, count: int) -> list[Any]:
        client = self._client
        fn = getattr(client, "copy_rates_from_pos", None) if client is not None else None
        if not callable(fn):
            raise RuntimeError("MT5 client does not provide copy_rates_from_pos().")
        tf_const = self._timeframe_const(timeframe)
        res = fn(broker_symbol, tf_const, 1, int(count))
        if res is None:
            return []
        return list(res)

    def get_bars(self, symbol: str, timeframe: str, limit: int) -> list[Bar]:
        """Ambil maksimal `limit` bar closed (terlama -> terbaru), chunked."""

        if limit <= 0 or not self.is_connected():
            return []
        tf_seconds = tf_minutes(timeframe) * 60
        broker_symbol = self.resolve_symbol(symbol)
        self._symbol_select(broker_symbol)
        server_now = self._server_now(broker_symbol)
        client = self._client
        fn = getattr(client, "copy_rates_from_pos", None)
        if not callable(fn):
            raise RuntimeError("MT5 client does not provide copy_rates_from_pos().")
        tf_const = self._timeframe_const(timeframe)

        collected: list[Bar] = []
        # start_pos=0 adalah bar yang masih terbentuk; mulai dari 1 (bar closed terbaru).
        start_pos = 1
        while len(self._dedupe(collected)) < int(limit):
            need = int(limit) - len(self._dedupe(collected))
            count = min(MAX_BARS_PER_REQUEST, need)
            try:
                raw = fn(broker_symbol, tf_const, start_pos, count)
            except Exception:
                break
            if raw is None:
                break
            rows = list(raw)
            if not rows:
                break
            for rate in rows:
                bar = self._to_bar(rate, tf_seconds, server_now)
                if bar is not None:
                    collected.append(bar)
            if len(rows) < count:
                break
            start_pos += len(rows)
        return self._dedupe(collected)[-int(limit):]

    @staticmethod
    def _dedupe(bars: list[Bar]) -> list[Bar]:
        by_time: dict[datetime, Bar] = {}
        for bar in bars:
            by_time[bar.open_time_utc] = bar
        return [by_time[key] for key in sorted(by_time)]

    def bars_available(self, symbol: str, timeframe: str) -> int:
        if not self.is_connected():
            return 0
        broker_symbol = self.resolve_symbol(symbol)
        fn = getattr(self._client, "bars_count", None)
        if callable(fn):
            try:
                return int(fn(broker_symbol, timeframe))
            except Exception:
                pass
        try:
            raw = self._fetch_raw(broker_symbol, timeframe, self._probe_bars)
        except Exception:
            return 0
        tf_seconds = tf_minutes(timeframe) * 60
        server_now = self._server_now(broker_symbol)
        closed = [r for r in raw if self._to_bar(r, tf_seconds, server_now) is not None]
        return len(closed)
