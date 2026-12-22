# FUTURE BACKLOG — PREDICTIVE ENGINE

Dokumen ini mencatat ide dan temuan yang **ditunda** untuk pengembangan berikutnya.
Belum ada pekerjaan yang dikerjakan dari daftar ini; status tiap item: **BELUM DIKERJAKAN**.

---

## 1. Price Chart panel: placeholder "arrives in Phase 2"

- **Status:** Ditunda (belum diimplementasikan, bukan bug sistem).
- **Tanggal dicatat:** 2026-12-22.
- **Temuan:**
  - Panel Price Chart di WebUI selalu menampilkan teks:
    > "Price chart arrives in Phase 2 — Phase 1 stores closed candles per
    > symbol/timeframe in Parquet + DuckDB (see Broker & Data); candlestick
    > rendering arrives in Phase 2."
  - Teks itu di-hardcode di `webui/app.js:541-551` pada `renderChartNote()`
    lewat helper `plannedNote(...)`; fungsi ini tidak membaca data apa pun dan
    hanya menulis placeholder ke elemen `#ov-chart`.
  - Belum ada endpoint backend untuk series/OHLC/candle di `core/server.py`
    (yang ada hanya field konteks `ea_chart_symbol` / `ea_chart_timeframe`),
    dan belum ada komponen candlestick di `webui/app.js` / `webui/styles.css`.
  - Kalimat "Phase 1 / Phase 2" mengacu ke roadmap lama di
    `docs/PREDICTIVE-ENGINE_BLUEPRINT.md`, bukan fase perbaikan bug
    (`Fase 0-3` di `docs/SCOPE_PLAN_BUGFIX_AND_DEVELOPMENT.md` yang fokus pada
    stabilitas, komunikasi EA, sinkron konteks, settings, diagnostics, dan
    auto-reconnect).
  - Jadi panel kosong itu murni fitur UI yang belum dibuat, bukan kegagalan
    data/feed/engine.

- **Ide pengembangan (saran, belum disetujui untuk dikerjakan):**
  1. Tambah endpoint read-only misalnya `GET /api/v1/chart/bars?symbol=...&timeframe=...&limit=...`
     yang mengembalikan OHLC bar tertutup dari penyimpanan lokal
     (Parquet/DuckDB di data broker/market_state, atau bar dari feed MT5 sesuai
     konteks aktif). Tetap read-only, tanpa jalur eksekusi trading, bebas jam
     eksekusi pasar/izin order.
  2. Ganti `renderChartNote()` dengan render candlestick sederhana (Canvas/SVG)
     di `#ov-chart`, mode gelap sesuai tema WebUI, plus indikator ringan bila
     diperlukan.
  3. Tampilkan metadata chart secara jujur: symbol, timeframe, jumlah bar,
     sumber data (`feed`), dan status terakhir update.
  4. Minimal ubah teks placeholder agar tidak menyebut "Phase 2" yang sudah
     kedaluwarsa, bila implementasi penuh belum dilakukan.

- **Kriteria selesai (usulan):**
  - Endpoint chart punya test di `tests/test_api.py` (bentuk respons, validasi
    symbol/timeframe, batas `limit`, kasus data kosong).
  - Panel Price Chart merender candle dari data nyata di 2560px dan 1280px
    tanpa overflow/clipping, serta punya state kosong/loading/error yang jelas.
  - Tidak ada penambahan fungsi BUY/SELL/CLOSE atau eksekusi order apa pun.

- **Rujukan kode:**
  - `webui/app.js:541-551` (`renderChartNote`)
  - `webui/app.js:92` (`plannedNote`)
  - `core/server.py` (belum ada route candlestick/OHLC)
  - `docs/PREDICTIVE-ENGINE_BLUEPRINT.md` (roadmap lama Phase 1/2)
  - `docs/SCOPE_PLAN_BUGFIX_AND_DEVELOPMENT.md` (rencana perbaikan bug Fase 0-3)
