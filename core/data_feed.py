"""Abstraksi data feed candle dan FixtureFeed deterministik.

Fase 0 hanya menyediakan FixtureFeed (candle sintetis deterministik, tanpa
jaringan) untuk test dan demo pipeline. Adapter MT5Feed (MetaTrader5 Python)
menyusul di Fase 1.
"""

from __future__ import annotations

import random
import threading
import zlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from core.contracts import tf_minutes

# Skala volatilitas per bar (dalam satuan harga XAUUSD) untuk candle fixture.
_TF_SIGMA: dict[str, float] = {
    "M5": 0.8,
    "M15": 1.4,
    "M30": 2.0,
    "H1": 2.8,
    "H4": 5.6,
    "D1": 11.0,
}


@dataclass(frozen=True)
class Bar:
    open_time_utc: datetime
    open: float
    high: float
    low: float
    close: float
    tick_volume: int
    spread_points: int


def floor_utc(dt: datetime, step_seconds: int) -> datetime:
    """Bulatkan datetime ke bawah pada kelipatan step_seconds (UTC)."""

    utc = dt.astimezone(timezone.utc)
    stamp = int(utc.timestamp()) // step_seconds * step_seconds
    return datetime.fromtimestamp(stamp, tz=timezone.utc)


def expected_bar_close(now: datetime, step_seconds: int, offset_minutes: int = 0) -> datetime:
    """Tutup bar terakhir yang sudah closed menurut jam broker (offset menit).

    Batas bar mengikuti tengah malam/jam dinding waktu broker, lalu dikonversi
    kembali ke UTC. Untuk offset yang merupakan kelipatan durasi bar (mis. H1/M15
    dengan offset jam bulat) hasilnya sama dengan floor_utc; untuk D1/H4 batasnya
    bergeser sesuai offset broker.
    """

    offset = timedelta(minutes=int(offset_minutes))
    broker_now = now.astimezone(timezone.utc) + offset
    return floor_utc(broker_now, step_seconds) - offset


class DataFeed(ABC):
    """Kontrak minimum yang dibutuhkan SignalEngine dari sumber data."""

    name: str = "abstract"
    broker_aligned: bool = False

    @abstractmethod
    def is_connected(self) -> bool:
        """True bila sumber data (MT5 / fixture) terhubung."""

    @abstractmethod
    def bars_available(self, symbol: str, timeframe: str) -> int:
        """Jumlah bar closed yang tersedia untuk simbol/timeframe."""

    @abstractmethod
    def get_bars(self, symbol: str, timeframe: str, limit: int) -> list[Bar]:
        """Bar closed terakhir (terlama -> terbaru), maksimal `limit` bar."""

    @abstractmethod
    def spread_pips(self, symbol: str) -> float:
        """Spread terkini dalam pips (fallback bila snapshot EA tidak tersedia)."""

    def clock(self) -> datetime | None:
        """Jam deterministik feed (hanya fixture); None berarti pakai jam sistem."""
        return None


def _system_utc_now() -> datetime:
    return datetime.now(timezone.utc)


class FixtureFeed(DataFeed):
    """Candle sintetis deterministik ber-seed tetap untuk test dan demo Fase 0.

    Dua mode:
    - anchor_utc tetap  : jam feed beku di anchor (dipakai test agar deterministik).
    - anchor_utc None   : mode rolling; bar selalu berakhir di bar close terdekat
                          dari jam sistem (dipakai launcher demo Fase 0).
    """

    name = "fixture"

    def __init__(
        self,
        *,
        anchor_utc: datetime | None = None,
        total_bars: int = 800,
        seed: int = 20261221,
        spread_pips: float = 2.4,
        connected: bool = True,
        start_price: float = 2650.0,
        digits: int = 2,
        point: float = 0.01,
        now_fn=None,
    ) -> None:
        if anchor_utc is not None and anchor_utc.tzinfo is None:
            raise ValueError("anchor_utc must be timezone-aware (UTC)")
        if total_bars < 2:
            raise ValueError("total_bars must be >= 2")
        if digits < 0 or digits > 10:
            raise ValueError("digits must be within 0..10")
        if point <= 0:
            raise ValueError("point must be > 0")

        self._anchor = anchor_utc.astimezone(timezone.utc) if anchor_utc is not None else None
        self._now_fn = now_fn or _system_utc_now
        self.total_bars = int(total_bars)
        self.seed = int(seed)
        self._spread_pips = float(spread_pips)
        self._connected = bool(connected)
        self.start_price = float(start_price)
        self.digits = int(digits)
        self.point = float(point)
        # Konvensi umum: 2/3/5 digit -> 1 pip = 10 point; selain itu 1 pip = 1 point.
        self.pip_size = self.point * 10 if self.digits in (2, 3, 5) else self.point
        self.spread_points = max(1, int(round(self._spread_pips * self.pip_size / self.point)))
        self._cache: dict[tuple[str, str, datetime], list[Bar]] = {}
        self._lock = threading.Lock()

    def clock(self) -> datetime:
        if self._anchor is not None:
            return self._anchor
        return self._now_fn().astimezone(timezone.utc)

    def set_connected(self, connected: bool) -> None:
        self._connected = bool(connected)

    def is_connected(self) -> bool:
        return self._connected

    def bars_available(self, symbol: str, timeframe: str) -> int:
        tf_minutes(timeframe)  # validasi nama timeframe
        return self.total_bars if self._connected else 0

    def get_bars(self, symbol: str, timeframe: str, limit: int) -> list[Bar]:
        if limit <= 0:
            return []
        series = self._series(symbol, timeframe)
        return list(series[-limit:])

    def spread_pips(self, symbol: str) -> float:
        return self._spread_pips

    def _series(self, symbol: str, timeframe: str) -> list[Bar]:
        tf_seconds = tf_minutes(timeframe) * 60
        anchor_close = floor_utc(self.clock(), tf_seconds)
        key = (symbol, timeframe, anchor_close)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                return cached

            # Batasi cache rolling agar memori tidak tumbuh tanpa batas.
            if len(self._cache) > 8:
                self._cache.clear()
            times = [
                anchor_close - timedelta(seconds=tf_seconds * (self.total_bars - index))
                for index in range(self.total_bars)
            ]
            rng = random.Random(self.seed + zlib.crc32(f"{symbol}|{timeframe}".encode("utf-8")))
            sigma = _TF_SIGMA.get(timeframe, 1.4)
            price = self.start_price
            floor_price = self.point * 10
            bars: list[Bar] = []
            for bar_time in times:
                open_price = price
                close_price = max(floor_price, open_price + rng.gauss(0.0, sigma))
                high = max(open_price, close_price) + abs(rng.gauss(0.0, sigma * 0.45))
                low = max(floor_price, min(open_price, close_price) - abs(rng.gauss(0.0, sigma * 0.45)))
                bars.append(
                    Bar(
                        open_time_utc=bar_time,
                        open=round(open_price, self.digits),
                        high=round(high, self.digits),
                        low=round(low, self.digits),
                        close=round(close_price, self.digits),
                        tick_volume=400 + rng.randint(0, 600),
                        spread_points=self.spread_points,
                    )
                )
                price = close_price
            self._cache[key] = bars
            return bars
