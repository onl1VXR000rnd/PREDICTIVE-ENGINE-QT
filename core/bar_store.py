"""Penyimpanan candle L0: arsip Parquet per simbol/timeframe + query DuckDB.

Prinsip:
- Parquet adalah sumber kebenaran (data/raw/<SYMBOL>_<TF>.parquet).
- Upsert idempoten: kunci (symbol, timeframe, open_time_utc); bar yang sama
  tidak pernah tersimpan ganda, dan urutan selalu terlama -> terbaru.
- Penulisan atomik: file *.tmp di direktori yang sama lalu os.replace().
- DuckDB (data/db/predictive_engine.duckdb) menyimpan katalog file dan dipakai
  untuk query/stats (gaps, coverage) langsung di atas Parquet.
"""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from core.contracts import format_utc, tf_minutes
from core.data_feed import Bar

_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")

_BAR_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("timeframe", pa.string()),
        ("open_time_utc", pa.timestamp("us")),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("tick_volume", pa.int64()),
        ("spread_points", pa.int64()),
    ]
)


def _naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _sql_path(path: Path) -> str:
    return path.as_posix().replace("'", "''")


def _bar_row(symbol: str, timeframe: str, bar: Bar) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "open_time_utc": _naive_utc(bar.open_time_utc),
        "open": float(bar.open),
        "high": float(bar.high),
        "low": float(bar.low),
        "close": float(bar.close),
        "tick_volume": int(bar.tick_volume),
        "spread_points": int(bar.spread_points),
    }


def _empty_stats() -> dict[str, Any]:
    return {
        "bars": 0,
        "gaps": 0,
        "duplicates": 0,
        "first_bar_utc": None,
        "last_bar_utc": None,
        "coverage_pct": 0.0,
    }


class BarStore:
    """Arsip candle Parquet + katalog/query DuckDB yang idempoten dan atomik."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.raw_dir = self.data_dir / "raw"
        self.db_dir = self.data_dir / "db"
        self.db_path = self.db_dir / "predictive_engine.duckdb"
        self._lock = threading.RLock()
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self._init_catalog()

    # ------------------------------------------------------------- internals
    def parquet_path(self, symbol: str, timeframe: str) -> Path:
        sym = _SAFE_NAME.sub("_", symbol.upper())
        tf = _SAFE_NAME.sub("_", timeframe.upper())
        return self.raw_dir / f"{sym}_{tf}.parquet"

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path))

    def _init_catalog(self) -> None:
        with self._lock:
            con = self._connect()
            try:
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS bar_files (
                        symbol VARCHAR,
                        timeframe VARCHAR,
                        path VARCHAR,
                        bars BIGINT,
                        updated_utc VARCHAR
                    )
                    """
                )
            finally:
                con.close()

    def _register_file(self, symbol: str, timeframe: str, path: Path, bars: int, now: datetime) -> None:
        con = self._connect()
        try:
            con.execute("BEGIN TRANSACTION")
            con.execute("DELETE FROM bar_files WHERE symbol = ? AND timeframe = ?", [symbol, timeframe])
            con.execute(
                "INSERT INTO bar_files VALUES (?, ?, ?, ?, ?)",
                [symbol, timeframe, path.as_posix(), int(bars), format_utc(now)],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def _read_rows(self, path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        table = pq.read_table(path)
        return table.to_pylist()

    @staticmethod
    def _write_parquet_atomic(table: pa.Table, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        pq.write_table(table, tmp)
        try:
            fd = os.open(str(tmp), os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass
        os.replace(tmp, path)

    # ---------------------------------------------------------------- writes
    def upsert(
        self,
        symbol: str,
        timeframe: str,
        bars: list[Bar],
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Upsert bar secara idempoten; kembalikan statistik ringkas."""

        symbol = symbol.upper()
        timeframe = timeframe.upper()
        tf_minutes(timeframe)
        now = now or datetime.now(timezone.utc)
        if not bars:
            stats = self.stats(symbol, timeframe)
            return {"inserted": 0, "duplicates": 0, "total": stats["bars"], "changed": False}

        with self._lock:
            path = self.parquet_path(symbol, timeframe)
            existing_rows = self._read_rows(path)
            merged: dict[datetime, dict[str, Any]] = {}
            for row in existing_rows:
                key = _naive_utc(row["open_time_utc"])
                merged[key] = {**row, "open_time_utc": key}

            inserted = 0
            duplicates = 0
            changed = False
            batch_keys: set[datetime] = set()
            for bar in bars:
                row = _bar_row(symbol, timeframe, bar)
                key = row["open_time_utc"]
                if key in merged or key in batch_keys:
                    duplicates += 1
                else:
                    inserted += 1
                if merged.get(key) != row:
                    changed = True
                batch_keys.add(key)
                merged[key] = row

            if changed:
                ordered = [merged[key] for key in sorted(merged)]
                table = pa.Table.from_pylist(ordered, schema=_BAR_SCHEMA)
                self._write_parquet_atomic(table, path)
                self._register_file(symbol, timeframe, path, len(ordered), now)
            else:
                ordered = list(merged.values())
            return {
                "inserted": inserted,
                "duplicates": duplicates,
                "total": len(ordered),
                "changed": changed,
            }

    # ----------------------------------------------------------------- reads
    def get_bars(self, symbol: str, timeframe: str, limit: int = 1) -> list[Bar]:
        """Bar terakhir (terlama -> terbaru), maksimal `limit` bar."""

        if limit <= 0:
            return []
        symbol = symbol.upper()
        timeframe = timeframe.upper()
        tf_minutes(timeframe)
        path = self.parquet_path(symbol, timeframe)
        if not path.is_file():
            return []
        with self._lock:
            con = self._connect()
            try:
                rows = con.execute(
                    f"""
                    SELECT open_time_utc, open, high, low, close, tick_volume, spread_points
                    FROM read_parquet('{_sql_path(path)}')
                    ORDER BY open_time_utc DESC
                    LIMIT ?
                    """,
                    [int(limit)],
                ).fetchall()
            finally:
                con.close()
        rows.reverse()
        return [
            Bar(
                open_time_utc=_aware_utc(row[0]),
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                tick_volume=int(row[5]),
                spread_points=int(row[6]),
            )
            for row in rows
        ]

    def stats(self, symbol: str, timeframe: str) -> dict[str, Any]:
        """Ringkasan kualitas riwayat: bars, gaps, duplicates, coverage."""

        symbol = symbol.upper()
        timeframe = timeframe.upper()
        step = tf_minutes(timeframe) * 60
        path = self.parquet_path(symbol, timeframe)
        if not path.is_file():
            return _empty_stats()
        with self._lock:
            con = self._connect()
            try:
                p = _sql_path(path)
                row = con.execute(
                    f"""
                    WITH diffs AS (
                        SELECT open_time_utc AS ts,
                               lag(open_time_utc) OVER (ORDER BY open_time_utc) AS prev
                        FROM read_parquet('{p}')
                    )
                    SELECT
                        count(*) AS bars,
                        min(ts) AS first_ts,
                        max(ts) AS last_ts,
                        coalesce(sum(
                            CASE
                                WHEN prev IS NOT NULL AND epoch(ts) - epoch(prev) > {step}
                                THEN CAST((epoch(ts) - epoch(prev)) / {step} AS BIGINT) - 1
                                ELSE 0
                            END
                        ), 0) AS gaps
                    FROM diffs
                    """
                ).fetchone()
                dup = con.execute(
                    f"SELECT count(*) - count(DISTINCT open_time_utc) FROM read_parquet('{p}')"
                ).fetchone()[0]
            finally:
                con.close()
        bars = int(row[0] or 0)
        gaps = int(row[3] or 0)
        expected = bars + gaps
        coverage = round(100.0 * bars / expected, 2) if expected > 0 else 0.0
        return {
            "bars": bars,
            "gaps": gaps,
            "duplicates": int(dup or 0),
            "first_bar_utc": format_utc(_aware_utc(row[1])) if row[1] is not None else None,
            "last_bar_utc": format_utc(_aware_utc(row[2])) if row[2] is not None else None,
            "coverage_pct": coverage,
        }

    def count(self, symbol: str, timeframe: str) -> int:
        return int(self.stats(symbol, timeframe)["bars"])

    def list_files(self) -> list[dict[str, Any]]:
        with self._lock:
            con = self._connect()
            try:
                rows = con.execute(
                    "SELECT symbol, timeframe, path, bars, updated_utc FROM bar_files ORDER BY symbol, timeframe"
                ).fetchall()
            finally:
                con.close()
        return [
            {"symbol": r[0], "timeframe": r[1], "path": r[2], "bars": int(r[3]), "updated_utc": r[4]}
            for r in rows
        ]
