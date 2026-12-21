# PREDICTIVE ENGINE — Architecture Blueprint & Final Scope Planning

> **Status:** FINAL DRAFT v1.0 — menunggu approval pemilik. Belum ada kode yang ditulis.
> **Tanggal:** 2026-12-21
> **Proyek:** PREDICTIVE-ENGINE-QT (`onl1VXR000rnd/PREDICTIVE-ENGINE-QT`)
> **Dokumen pendamping:** `PREDICTIVE-ENGINE_Konsep_Dan_Ide_Teknis.md` (draf konsep awal; dokumen ini menggantikan detail teknisnya)
> **Bahasa:** Indonesia dengan istilah teknis Inggris.

---

## 0. Ringkasan Eksekutif

**PREDICTIVE ENGINE** adalah mesin prediktif kuantitatif untuk trading forex yang berjalan lokal di PC Windows pemilik, terhubung ke satu terminal MetaTrader 5 melalui satu EA Connector (`PES_EA_Connector`), dan menghasilkan **satu keluaran JSON per simbol, per timeframe, per bar close**: probabilitas arah pasar yang terkalibrasi, angka teknis pendukung (volatilitas, rezim, keyakinan, EV bersih), serta label keputusan yang konsisten.

Sistem ini **hanya menghasilkan sinyal** (signal-only). Tidak membuka order, tidak memegang posisi, tidak mengelola uang. Eksekusi tetap di tangan manusia atau EA lain di luar mesin.

Tiga pilar produk:

1. **Kalibrasi, bukan akurasi semu.** Jika mesin berkata `p_up = 0.58`, maka di luar sampel sekitar 58% dari sinyal seperti itu memang naik. Metrik utama adalah Brier score, log-loss, dan calibration curve — bukan "akurasi".
2. **Kejujuran sebagai fitur.** `UNCERTAIN`, `NEUTRAL`, `HOLD`, `WAIT`, `INSUFFICIENT_DATA`, `MARKET_CLOSED`, dan `WAIT_THROTTLE` adalah keluaran sah. Mesin yang berani berkata "belum ada bukti" lebih berguna daripada mesin yang selalu menjawab.
3. **Keputusan yang bisa diaudit.** Satu objek keputusan menjadi satu-satunya sumber kebenaran; empat keluarga label diturunkan darinya, sehingga mustahil saling bertentangan. Semua klaim edge berasal dari evaluasi out-of-sample tanpa kebocoran waktu.

Jawaban jujur atas pertanyaan "apakah mungkin membangun sistem ini?": **Ya, mungkin dibangun.** Pipeline, probabilitas terkalibrasi, volatilitas, rezim, dan sizing risiko adalah pekerjaan rekayasa yang pasti bisa selesai. **Edge arah setelah biaya bersifat empiris** — dibuktikan atau ditolak di Fase 3 dengan data XAUUSD nyata; sistem dirancang agar hasil "tidak ada edge" menjadi keluaran yang terlihat dan terhormat, bukan disembunyikan.

---

## 1. Tujuan Besar

| Aspek | Deskripsi |
|---|---|
| **Tujuan** | Mesin prediktif forex dengan pendekatan *smart hybrid*: baseline rule-based + machine learning + model statistik pasar (GARCH, HMM, Kalman, Bayesian, Monte Carlo). |
| **Keluaran utama** | Satu file/endpoint JSON berisi probabilitas arah terkalibrasi, angka teknis pendukung, alasan, dan label keputusan. |
| **Konsumen keluaran** | EA Connector di MT5 (panah/alert/log), WebUI Dashboard (tampilan visual), log arsip (audit & evaluasi). |
| **Lingkungan jalan** | PC Windows pemilik, Python 3.13.3, MT5 terminal lokal. |
| **Mode operasi** | Sinyal saja (signal-only). Tidak ada auto-trade di dalam mesin. |
| **Simbol & timeframe default** | `XAUUSD` · `M15` · horizon `4 bar` (60 menit) — semuanya dapat diubah dari WebUI. |

---

## 2. Prinsip & Invarian

### 2.1 Dua invarian (satu-satunya pagar mutlak)

1. **Setiap klaim akurasi berasal dari evaluasi out-of-sample tanpa kebocoran waktu** (walk-forward dengan purge + embargo, holdout final yang disentuh sekali). *Alasan: tanpa ini angka terlihat bagus tetapi salah.*
2. **JSON jujur:** bila data atau bukti kurang, keluarannya `INSUFFICIENT_DATA` / `UNCERTAIN`, bukan tebakan yang dipaksakan. *Alasan: keluaran ini dibaca keputusan uang.*

### 2.2 Prinsip desain pendukung

| Prinsip | Implikasi praktis |
|---|---|
| **Pemisahan jalur prediksi vs observasi** | Hanya data harga dan konteks pasar yang boleh menjadi fitur model. Data akun, sinyal EA, dan hasil PnL/Drawdown hanya untuk monitoring. |
| **Konfigurasi tanpa edit kode** | Semua parameter (simbol, timeframe, horizon, template, threshold, ON/OFF market info, interval) dapat diubah dari WebUI dan disimpan ke file konfigurasi. |
| **Otomatisasi maksimal** | Satu entry point (`StartPredictiveEngine.py`): tarik data, muat konfigurasi, jalankan server + loop prediksi, buka browser. |
| **Template sebagai data** | Pendekatan strategi adalah bundel konfigurasi di registry, bukan codebase terpisah. |
| **WebUI tidak wajib** | Engine tetap berjalan penuh tanpa WebUI. WebUI hanya jendela kontrol dan observasi. |
| **Ringan & aman** | Hanya user-space: tanpa registry Windows, tanpa System32, tanpa admin, tanpa service, semua binding jaringan ke `127.0.0.1`. |
| **Metode sederhana dulu** | Setiap lapisan punya baseline sederhana yang harus dikalahkan sebelum model kompleks masuk. |

---

## 3. Decision Log — Keputusan yang Sudah Dikunci

| # | Keputusan | Nilai yang dikunci | Alasan / Catatan |
|---|---|---|---|
| D-01 | Peran engine di MT5 | **Sinyal saja** | Tidak ada order eksekusi di dalam engine. |
| D-02 | Pendekatan prediksi | **Smart Hybrid** (baseline + ML + model statistik) | Baseline rule-based + meta-labeling ML + GARCH/HMM/Kalman/Bayesian/Monte Carlo. |
| D-03 | Lingkungan MT5 | **Windows lokal milik pemilik** | Cloud Linux hanya untuk pengembangan & test dengan fixture. |
| D-04 | Jumlah EA | **Satu EA Connector** (`PES_EA_Connector/Predictive_Engine_Connector.mq5`) | Hanya ada satu EA di proyek ini; dokumen konsep lama berisi salah tulis soal banyak EA dan bagian itu diabaikan sepenuhnya. |
| D-05 | Sumber data | **Lima keluarga data** (Bagian 6) | Dua jalur: prediksi (harga + konteks pasar) dan observasi (EA, akun, sinyal live). |
| D-06 | Skema label | **Satu objek keputusan** menjadi satu-satunya sumber kebenaran; empat keluarga label diturunkan darinya | Lihat Bagian 7.2. |
| D-07 | Simbol default | **XAUUSD** | Dropdown memilih pair/symbol; suffix broker (`XAUUSD.m`, `XAUUSDm`) di-resolve otomatis dari daftar simbol MT5. |
| D-08 | Timeframe default | **M15** | Dropdown memilih timeframe. |
| D-09 | Horizon default | **4 bar (60 menit di M15)** | Dapat diatur (1, 2, 4, 8, 16 bar atau nilai bebas) dari WebUI. |
| D-10 | Template strategi | **Ya** — template system yang dapat dipilih lewat dropdown | Template = konfigurasi, tervalidasi sendiri-sendiri. Lihat Bagian 8.7. |
| D-11 | Deteksi broker | **Otomatis lewat EA Connector** + override manual di WebUI sebagai cadangan | Broker, spread, swap, digit, sesi, GMT offset, dll. Lihat Bagian 11.3. |
| D-12 | Market info (OSINT / kalender MT5 / Alpha Vantage) | **Fase akhir (Fase 7)**, opsional dengan toggle ON/OFF + interval scraping | Awalnya dipakai sebagai *blackout flag*, bukan fitur numerik mentah. |
| D-13 | WebUI | **Vanilla HTML + CSS (Tailwind build lokal) + JavaScript** | Tanpa build step, tanpa framework, harus berjalan offline. |
| D-14 | Tema WebUI | **Dark mode hanya**, background `#090a0d` | Tanpa light theme. |
| D-15 | Layout WebUI | **Tanpa responsive**; tetap, padat, dirancang untuk monitor 30" 2K (2560×1440) | `border: 1px`, `border-radius: 0`, gaya native Windows software. |
| D-16 | Versi Python | **3.13.3** | Semua dependensi sudah dicek punya wheel untuk Python 3.13 / Windows (Bagian 14). |
| D-17 | Keamanan | **Tanpa logika berbahaya**: tidak menyentuh registry Windows, System32, driver, atau layanan sistem | User-space murni. Lihat Bagian 13.3. |
| D-18 | Indikator EA | Indikator berbasis harga boleh menjadi **fitur kandidat**, wajib lolos ablation out-of-sample | Sinyal EA dan hasil akun hanya lapisan observasi. |
| D-19 | Komisi broker | Default "spread saja + komisi ditandai belum diketahui"; disempurnakan otomatis dari deal history saat sudah ada trade | Lihat Bagian 11.3. |
| D-20 | Kriteria rilis | Lihat Bagian 9.4 | Usulan default, dapat diubah pemilik. |

---

## 4. Ruang Lingkup

### 4.1 In scope

- Engine Python lokal: ingestion data MT5, state pasar (GARCH/HMM/Kalman), fitur, labeling, baseline + ML, kalibrasi, keputusan, risiko (Monte Carlo), penulisan JSON atomik, log append-only.
- Server FastAPI lokal (`127.0.0.1`) + SSE + serve WebUI statis.
- WebUI Dashboard Control Panel: Overview, Signals, Settings/Engine Control, Broker & Data, Evaluation, Logs.
- EA Connector MQL5: pengiriman snapshot indikator/broker/akun, heartbeat, polling sinyal, HUD di chart, alert, log.
- Launcher satu klik (`StartPredictiveEngine.py`).
- Evaluasi: walk-forward purge + embargo, holdout final, metrik dan laporan.
- Test otomatis (unit, integrasi API, kontrak JSON) + daftar uji manual pendek untuk PC pemilik.

### 4.2 Out of scope (non-goals)

- Eksekusi order otomatis / manajemen posisi oleh engine.
- Banyak EA, banyak strategi kode terpisah, atau audit arah puluhan EA.
- Order book / order flow (Kyle, OFI), market making (Avellaneda–Stoikov), eksekusi order besar (Almgren–Chriss) — datanya tidak tersedia.
- WebUI responsive/mobile, light theme, build pipeline frontend.
- Cloud deployment, multi-user, autentikasi SaaS.
- Instalasi service Windows, modifikasi registry, akses System32, driver, atau elevasi admin.
- Jaminan profit; prediksi yang "hampir selalu benar".

---

## 5. Arsitektur Sistem

### 5.1 Tiga ekosistem

```text
┌─────────────────────────────────────────────────────────────────────────────────────┐
│                              PC WINDOWS PEMILIK (lokal)                              │
│                                                                                     │
│  ┌───────────────────────────┐        ┌──────────────────────────────────────────┐  │
│  │  ECOSYSTEM 1: EA MQL5     │        │  ECOSYSTEM 2: PYTHON ENGINE              │  │
│  │  PES_EA_Connector/        │        │  StartPredictiveEngine.py                │  │
│  │                           │  HTTP  │                                          │  │
│  │  Predictive_Engine_       │──POST─▶│  FastAPI bridge 127.0.0.1:8000           │  │
│  │  Connector.mq5            │◀──GET──│  ├─ /api/v1/signal    (EA polling)       │  │
│  │  ├─ baca indikator chart  │  127.0 │  ├─ /api/v1/ea/*      (snapshot/heartbeat)│  │
│  │  ├─ baca data broker/akun │  .0.1  │  ├─ /api/v1/*         (WebUI)            │  │
│  │  ├─ HUD + panah + alert   │        │  ├─ /events           (SSE log live)     │  │
│  │  └─ poll sinyal + log     │        │  └─ /  (serve WebUI statis)              │  │
│  └───────────────────────────┘        │                                          │  │
│                                       │  Signal Engine (loop per bar close)      │  │
│                                       │   L0 Data → L1 State → L2 Predictor      │  │
│  ┌───────────────────────────┐        │   → L3 Confidence → L4 Decision → L5 Risk│  │
│  │  ECOSYSTEM 3: WEBUI       │◀──HTTP─│                                          │  │
│  │  webui/ (vanilla)         │──JSON─▶│  Storage: Parquet/DuckDB, model registry,│  │
│  │  HTML + Tailwind lokal    │        │  signals.jsonl, latest JSON (atomic)     │  │
│  │  + JS, dark 2560×1440     │        └──────────────────────────────────────────┘  │
│  └───────────────────────────┘                        │                             │
│                                                       ▼                             │
│                                          ┌──────────────────────────┐               │
│                                          │  MT5 Terminal (Python    │               │
│                                          │  package MetaTrader5):   │               │
│                                          │  copy_rates_*, symbols,  │               │
│                                          │  account info (read-only)│               │
│                                          └──────────────────────────┘               │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

Peran masing-masing:

| Ekosistem | Berkas utama | Tanggung jawab | Tidak melakukan |
|---|---|---|---|
| **EA Connector (MQL5)** | `PES_EA_Connector/Predictive_Engine_Connector.mq5`, `PES_EA_Connector/MQL5_resources/` | Membaca indikator dari chart, data broker/simbol, data akun, posisi; kirim snapshot & heartbeat ke engine; polling sinyal; tampilkan HUD/panah/alert; tulis log lokal. | Tidak membuka order, tidak menghitung prediksi, tidak menyimpan model. |
| **Python Engine** | `StartPredictiveEngine.py`, `core/*.py` | Semua logika data, model, evaluasi, keputusan, risiko, JSON, API, serve WebUI. | Tidak mengubah sistem Windows, tidak butuh admin. |
| **WebUI** | `webui/index.html`, `webui/app.js`, `webui/styles.css`, `webui/vendor/` | Panel kontrol & observasi read-mostly: tampilan sinyal, setting, broker, evaluasi, log. | Tidak menjadi syarat engine berjalan. |

### 5.2 Aliran data end-to-end

```mermaid
flowchart LR
  subgraph MT5["MT5 Terminal (Windows)"]
    T["Chart XAUUSD M15"]
    EA["Predictive_Engine_Connector.mq5"]
    T --> EA
  end

  subgraph ENG["Python Engine - FastAPI 127.0.0.1:8000"]
    API["API Layer + SSE"]
    L0["L0 Data Pipeline"]
    L1["L1 Market State: GARCH | HMM | Kalman"]
    L2["L2 Predictor: Baseline + ML"]
    L3["L3 Confidence: Bayesian + Kalibrasi"]
    L4["L4 Decision Object"]
    L5["L5 Risk: Monte Carlo"]
    DB[("Storage: Parquet / DuckDB / JSONL")]
    API --> L0 --> DB
    DB --> L1 --> L2 --> L3 --> L4 --> L5
  end

  subgraph UI["WebUI (vanilla, 2560x1440)"]
    W["Dashboard Control Panel"]
  end

  EA -- "POST /api/v1/ea/snapshot, heartbeat" --> API
  API -- "GET /api/v1/signal (poll)" --> EA
  API -- "HTTP JSON + SSE" --> W
  W -- "PUT /api/v1/settings" --> API
  L5 -- "signal.json (atomic) + signals.jsonl" --> DB
```

### 5.3 Dua jalur data: Prediksi vs Observasi

Ini adalah aturan pemisahan terpenting agar model tidak menjadi sirkular (memprediksi dari sinyalnya sendiri) dan tidak bocor.

```mermaid
flowchart TB
  subgraph PRED["JALUR PREDIKSI - boleh menjadi fitur model"]
    C1["Candles multi-timeframe (M5, M15, H1, H4, D1)"]
    C2["Indikator berbasis harga dari chart (kandidat fitur, wajib lolos ablation OOS)"]
    C3["Konteks pasar opsional: kalender / makro / OSINT (Fase 7, sebagai blackout flag)"]
  end

  subgraph OBS["JALUR OBSERVASI - TIDAK pernah menjadi fitur latih"]
    O1["Snapshot akun: balance, equity, margin, PnL, drawdown, jumlah posisi"]
    O2["Riwayat deal / order / posisi"]
    O3["Sinyal live yang dikirim ke EA + status diterima/diabaikan/kedaluwarsa"]
    O4["Hasil aktual setelah sinyal (outcome) untuk scoreboard"]
  end

  PRED --> MODEL["Feature Builder -> Model"]
  MODEL --> SIG["Decision Object -> Signal JSON"]
  SIG --> O3
  OBS --> MON["Monitoring, Scoreboard, Drift, Risiko Nyata"]
  SIG --> O4 --> MON
```

| Keluarga data | Jalur | Boleh jadi fitur? | Peran |
|---|---|---|---|
| 1. Chart data (candles) | Prediksi | Ya (utama) | Fitur harga, volatilitas, momentum, multi-timeframe. |
| 2. Indikator chart dari EA Connector | Prediksi (kandidat) + Observasi (mentah) | **Ya, hanya yang berbasis harga dan lolos ablation OOS** | Fitur kandidat (RSI, ATR, MA, MACD, Bollinger, ADX, dst.). |
| 3. Akun MT5 (balance, PnL, DD, riwayat, posisi) | Observasi | **Tidak** | Konteks risiko nyata, evaluasi, ukuran lot (bukan fitur arah). |
| 4. Sinyal live via EA Connector | Observasi | **Tidak** | Aliran sinyal waktu nyata engine→EA, ACK, outcome. |
| 5. Market info (OSINT, kalender MT5, Alpha Vantage) | Prediksi (opsional, Fase 7) | Ya, setelah ablation; utamakan sebagai **blackout flag** | Konteks peristiwa makro berisiko tinggi → `WAIT`. |

### 5.4 Komunikasi EA ↔ Engine

| Arah | Mekanisme | Frekuensi | Isi |
|---|---|---|---|
| EA → Engine | `POST /api/v1/ea/handshake` | Saat EA attach / reconnect | Versi EA, simbol chart, timeframe chart, akun (login ter-hash) |
| EA → Engine | `POST /api/v1/ea/heartbeat` | Setiap 5 detik (dapat diatur) | Waktu terminal UTC, terminal connected, trade allowed, bid/ask, spread terkini |
| EA → Engine | `POST /api/v1/ea/snapshot` | Setiap bar close + tiap 60 detik + saat on-demand | Broker profile, akun, posisi, indikator (nilai bar terakhir), OHLC bar berjalan |
| Engine → EA | `GET /api/v1/signal?symbol=XAUUSD&timeframe=M15` | Tiap 1–5 detik (heartbeat polling EA) | Signal JSON terakhir (atau 409 bila simbol/timeframe tidak cocok dengan chart) |
| EA → Engine | `POST /api/v1/ea/signal-ack` | Saat EA mengolah sinyal | `idempotency_key`, status: `received` / `displayed` / `ignored` / `expired` |
| Engine → disk | Tulis JSON atomik (`tmp` → `os.replace`) | Tiap bar close | Arsip sinyal untuk audit; EA tetap membaca lewat HTTP. |

Catatan operasional:
- EA memakai `WebRequest` ke `http://127.0.0.1:8000`, jadi URL harus didaftarkan satu kali di MT5: *Tools → Options → Expert Advisors → Allow WebRequest for listed URL*. Tanpa itu EA tidak bisa kirim data; dokumen uji manual akan menyebut langkahnya.
- EA **tidak pernah** mengirim permintaan ke host selain `127.0.0.1`.
- Bila simbol chart EA berbeda dengan simbol aktif di engine → engine menjawab `409 Conflict`; EA menampilkan status "symbol mismatch" dan tidak menampilkan sinyal. Ini menegakkan aturan simbol tunggal aktif.
- Sinyal yang sudah lewat `expires_at` dianggap kedaluwarsa: EA tidak menampilkan panah/alert baru, hanya mencatat.

### 5.5 Lapisan hybrid L0–L5

```mermaid
flowchart TB
  L0["L0 DATA - lima sumber -> satu lapisan bersih bertanda waktu UTC + waktu broker"]
  L1["L1 MARKET STATE - GARCH (volatilitas) | HMM (rezim: calm, active, stress) | Kalman (level & slope tren)"]
  L2["L2 PREDICTOR - baseline rule-based (arah kandidat) + ML meta-labeling (probabilitas layak ambil)"]
  L3["L3 CONFIDENCE - Bayesian edge & ketidakpastian | kalibrasi isotonic/Platt | Brier, BSS"]
  L4["L4 DECISION - satu Decision Object -> probabilitas, EV_net, label (trend_regime, direction, action, gate, status)"]
  L5["L5 RISK - Monte Carlo / Expected Shortfall, saran lot, P(DD), uji stres"]
  L0 --> L1 --> L2 --> L3 --> L4 --> L5
```

| Lapisan | Isi | Fase | Status jika belum dibangun |
|---|---|---|---|
| L0 | Ingestion, storage, kualitas data, kalender sesi | Fase 1 | — |
| L1 | EWMA (baseline) → GJR-GARCH; HMM 3 state; Kalman local linear trend | Fase 2 | Volatilitas memakai EWMA sederhana |
| L2 | Baseline template + LightGBM/Logistic meta-labeling | Fase 3–4 | Baseline rule-based saja |
| L3 | Kalibrasi, Brier/BSS, Bayesian uncertainty | Fase 4 | Probabilitas mentah ditandai "uncalibrated" |
| L4 | Decision Object & derivasi label | Fase 1 (kerangka), Fase 5 (lengkap) | Status gating saja |
| L5 | Monte Carlo, saran lot, P(DD), ES | Fase 5 | Tanpa saran lot |
| Opsional | Hawkes (klaster lonjakan dari tick) | Belum dijadwalkan | Tidak dipakai |

Metode yang **tidak** dipakai karena datanya tidak tersedia: Kyle, Order Flow Imbalance (butuh order book asli), Avellaneda–Stoikov (market making), Almgren–Chriss (eksekusi order besar).

### 5.6 Satu siklus bar close

```text
t = close bar M15 (broker time)
│
├─ +2 s   settle delay: tunggu data MT5 stabil, tarik bar terakhir yang sudah closed
├─ +3 s   EA snapshot masuk (indikator, spread, akun) -> merge ke L0
├─ +4 s   cek gating: MARKET_CLOSED? INSUFFICIENT_DATA? WAIT_THROTTLE?
├─ +5 s   L1 update: volatilitas (GARCH), rezim (HMM), tren (Kalman)
├─ +6 s   L2: baseline template -> kandidat arah; ML -> p(layak ambil)
├─ +7 s   L3: kalibrasi + confidence
├─ +8 s   L4: Decision Object; hitung EV_net setelah biaya
├─ +9 s   L5: risiko (Monte Carlo) -> saran lot & gate LONG/SHORT/WAIT
├─ +10 s  tulis JSON atomik (latest + arsip) + append signals.jsonl + SSE event ke WebUI
│
└─ bar berikutnya: EA polling mengambil sinyal (berlaku sampai expires_at = close bar + horizon)
```

---

## 6. Sumber Data (Lima Keluarga)

| # | Sumber | Jalur | Cara masuk | Frekuensi | Penyimpanan | Catatan |
|---|---|---|---|---|---|---|
| 1 | **Chart data** (candles by timeframe + symbol/pair) | Prediksi | Python `MetaTrader5` (`copy_rates_from_pos`) + EA mengirim OHLC bar berjalan | Per bar close + backfill awal | Parquet per simbol/timeframe + indeks DuckDB | Timeframe kerja: M5, M15, H1, H4, D1 (semua di-resolve ke enum MT5). |
| 2 | **Indikator chart** (dari EA Connector) | Kandidat fitur | `POST /api/v1/ea/snapshot` | Per bar close + per 60 s | JSON snapshot + tabel waktu DuckDB | Berbasis harga saja (RSI, ATR, EMA/SMA, MACD, Bollinger, ADX, Stochastic); daftar dapat diatur. |
| 3 | **Informasi akun MT5** (balance, PnL, DD, history, total order/posisi) | Observasi | EA snapshot + Python `account_info()` / `history_deals_get()` | Snapshot per bar + on demand | JSON + DuckDB | Dipakai untuk risiko nyata, scoreboard, estimasi komisi. |
| 4 | **Live signal via EA Connector** | Observasi | Engine → `GET /api/v1/signal`; EA → `POST /api/v1/ea/signal-ack` | Polling EA 1–5 s | `signals.jsonl` + ack log | Satu arah keputusan; ACK untuk audit pengiriman. |
| 5 | **Market info** (OSINT, kalender MT5, Alpha Vantage) | Prediksi (opsional) | Fase 7: EA ekspor kalender MQL5; adapter Alpha Vantage dengan cache; adapter OSINT | Sesuai interval scraping (setting) | DuckDB kalender + cache file | Toggle ON/OFF per sumber + interval; awal sebagai blackout flag. |

Catatan verifikasi yang sudah diketahui:
- Kalender ekonomi MT5 diakses lewat MQL5 (`Calendar*` functions di EA/skrip yang menulis ke file), bukan lewat paket Python `MetaTrader5`.
- Free tier Alpha Vantage punya batas request harian kecil → wajib cache + penjadwalan + backoff.
- OSINT/berita berisik → diperlakukan sebagai fitur yang harus membuktikan nilainya lewat ablation; tidak aktif sebelum Fase 7.

---

## 7. Kontrak Data & Skema

Semua skema diberi versi (`schema_version`, semver) dan divalidasi otomatis dengan JSON Schema pada saat tulis maupun saat test.

### 7.1 Signal JSON v1.0 (keluaran utama)

```json
{
  "schema_version": "1.0.0",
  "id": "XAUUSD-M15-2026-12-21T14:15:00Z-a1b2c3d4",
  "idempotency_key": "XAUUSD|M15|2026-12-21T14:15:00Z|trend_follow@1.0.0|lgbm@0.1.0",
  "symbol": "XAUUSD",
  "broker_symbol": "XAUUSD.m",
  "timeframe": "M15",
  "as_of_bar_open_utc": "2026-12-21T14:00:00Z",
  "as_of_bar_close_utc": "2026-12-21T14:15:00Z",
  "broker_time": "2026-12-21T16:15:00+02:00",
  "generated_utc": "2026-12-21T14:15:06Z",
  "horizon_bars": 4,
  "horizon_minutes": 60,
  "expires_at_utc": "2026-12-21T15:15:00Z",
  "preset": {
    "template_id": "trend_follow",
    "template_version": "1.0.0",
    "model_id": "meta_lgbm_xauusd_m15",
    "model_version": "0.1.0"
  },
  "status": "OK",
  "status_reasons": [],
  "trend_regime": "BULLISH",
  "direction": "UP",
  "probability": { "up": 0.58, "down": 0.30, "neutral": 0.12 },
  "confidence": 0.62,
  "action": "BUY",
  "action_label": "BUY",
  "gate": "LONG",
  "expected_move": { "pips": 18.5, "atr_ratio": 0.42 },
  "ev_net": { "pips": 4.2, "cost_pips": 3.1, "gross_pips": 7.3 },
  "p_tp_before_sl": 0.54,
  "volatility": {
    "forecast_sigma_pips": 24.0,
    "method": "GJR-GARCH(1,1)",
    "annualized_pct": 14.2,
    "horizon_bars": 4
  },
  "regime": { "calm": 0.18, "active": 0.71, "stress": 0.11, "label": "active" },
  "trend": { "kalman_level": 2652.4, "kalman_slope_pips_per_bar": 3.1, "z_score": 0.9 },
  "risk": {
    "suggested_lot": 0.08,
    "risk_pct": 0.5,
    "stop_distance_pips": 70.0,
    "take_profit_pips": 105.0,
    "p_drawdown_breach": 0.04,
    "expected_shortfall_pips": 41.0
  },
  "data_quality": {
    "fresh": true,
    "age_seconds": 6,
    "bars_available": 5000,
    "bars_required": 500,
    "missing": [],
    "spread_pips": 2.4,
    "spread_ok": true,
    "ea_online": true
  },
  "reasons": [
    "Baseline Trend-Follow: arah naik (EMA20 > EMA50, Kalman slope positif)",
    "Meta-label p(layak ambil) = 0.61 di atas threshold 0.55",
    "Rezim aktif (0.71), volatilitas terprediksi 24 pips / 4 bar",
    "EV bersih +4.2 pips setelah biaya 3.1 pips"
  ],
  "data_hash": "sha256:9f2c...",
  "diagnostics": {
    "latency_ms": 412,
    "features_version": "1.2.0",
    "notes": []
  }
}
```

> **Catatan:** semua angka pada contoh di atas adalah ilustrasi bentuk, **bukan hasil nyata**.

Aturan field:
- `probability.up + probability.down + probability.neutral = 1.0` (toleransi floating `1e-6`).
- `as_of_bar_close_utc` = dasar identitas sinyal; `expires_at_utc` = close bar berikutnya × horizon (dapat diatur di template).
- `idempotency_key` unik per bar × template × model; penulisan ulang untuk bar yang sama menimpa file latest, tidak menggandakan baris log.
- Field opsional per fase: `volatility.method`, `regime`, `trend`, `risk`, `ev_net`, `p_tp_before_sl`, `diagnostics` boleh `null` sebelum fasenya dibangun; skema memakai `required` minimal (field inti selalu ada).
- `reasons` wajib tidak kosong saat `status != OK`, dan wajib ada saat `action_label` adalah `BUY`/`SELL`.

### 7.2 Satu Objek Keputusan & Derivasi Empat Keluarga Label

Satu-satunya tempat keputusan dibuat adalah **Decision Object**. Semua label tampilan diturunkan lewat fungsi murni (tanpa cabang lain di UI maupun EA):

| Field Decision Object | Nilai | Arti |
|---|---|---|
| `status` | `OK` · `WAIT_THROTTLE` · `MARKET_CLOSED` · `INSUFFICIENT_DATA` | Gerbang di atas semuanya. |
| `trend_regime` | `BULLISH` · `BEARISH` · `NEUTRAL` | Kondisi tren saat ini (L1 Kalman + baseline multi-timeframe). |
| `direction` | `UP` · `DOWN` · `UNCERTAIN` | Arah prediksi terkalibrasi untuk horizon. |
| `probability` | `{up, down, neutral}` + `confidence` | Probabilitas terkalibrasi dan keyakinan. |
| `action` | `BUY` · `SELL` · `HOLD` | Tindakan direksional saat `status == OK`. |
| `gate` | `LONG` · `SHORT` · `WAIT` | Izin lapisan risiko (L5). |
| `action_label` (turunan) | `BUY` · `SELL` · `HOLD` · `WAIT_THROTTLE` · `MARKET_CLOSED` · `INSUFFICIENT_DATA` | Label tunggal untuk UI/EA. |

Aturan derivasi (deterministik, diuji unit):

```text
1) status != OK                -> action = HOLD, gate = WAIT, action_label = status
2) direction == UNCERTAIN      -> action = HOLD, action_label = HOLD
3) direction == UP & p_up >= theta_dir & ev_net > 0
                               -> action = BUY
4) direction == DOWN & p_down >= theta_dir & ev_net > 0
                               -> action = SELL
5) selain itu                  -> action = HOLD

gate:
   action == BUY  & risk_layer_allow  -> LONG
   action == SELL & risk_layer_allow  -> SHORT
   selain itu                         -> WAIT
```

Dengan aturan ini, kombinasi terlarang seperti `BULLISH` + `SELL` + `LONG` mustahil muncul, dan empat keluarga label di dokumen konsep tetap utuh sebagai field JSON (`trend_regime`, `direction`+`probability`, `action_label`, `gate`).

### 7.3 State machine status gating

```mermaid
stateDiagram-v2
  [*] --> INSUFFICIENT_DATA
  INSUFFICIENT_DATA --> MARKET_CLOSED: data cukup tetapi pasar tutup
  MARKET_CLOSED --> INSUFFICIENT_DATA: pasar buka tetapi data kurang / MT5 diskonek
  INSUFFICIENT_DATA --> OK: bar cukup + MT5 konek + EA online
  OK --> WAIT_THROTTLE: cooldown aktif / spread abnormal / volatilitas di luar batas
  WAIT_THROTTLE --> OK: kondisi normal kembali
  OK --> MARKET_CLOSED: sesi tutup
  MARKET_CLOSED --> OK: sesi buka
  MARKET_CLOSED --> WAIT_THROTTLE: sesi buka tetapi kondisi tidak normal
  WAIT_THROTTLE --> MARKET_CLOSED: sesi tutup
```

Aturan status (dievaluasi berurutan, yang pertama cocok menang):

| Urutan | Status | Kondisi | Sumber kondisi |
|---|---|---|---|
| 1 | `MARKET_CLOSED` | Di luar jam trading simbol menurut profil broker (sesi simbol, hari, weekend, libur yang diketahui) | `broker_profile.sessions`, waktu UTC + offset broker |
| 2 | `INSUFFICIENT_DATA` | Bar tersedia < `bars_required` template; MT5 belum konek; snapshot EA basi; timeframe belum di-backfill | `data_quality` |
| 3 | `WAIT_THROTTLE` | Cooldown pasca sinyal (`cooldown_bars`), spread > `spread_max_pips`, ATR/volatilitas di luar `[vol_min, vol_max]`, blackout flag (Fase 7) | `data_quality`, `volatility`, kalender |
| 4 | `OK` | Semua lolos | — |

### 7.4 EA Snapshot JSON (`ea_snapshot` v1.0)

```json
{
  "schema_version": "1.0.0",
  "ea_version": "1.0.0",
  "sent_utc": "2026-12-21T14:15:03Z",
  "terminal": {
    "company": "Broker Name Ltd",
    "name": "Broker-Terminal",
    "build": 5000,
    "language": "English",
    "connected": true,
    "trade_allowed": true,
    "server_time": "2026-12-21T16:15:03",
    "gmt_offset_minutes": 120,
    "dst_active": false
  },
  "account": {
    "login_hash": "sha256:ab12...",
    "trade_mode": "demo",
    "currency": "USD",
    "leverage": 500,
    "balance": 10000.0,
    "equity": 10012.4,
    "margin": 0.0,
    "free_margin": 10012.4,
    "margin_level": 0.0,
    "profit": 12.4,
    "positions_count": 0,
    "orders_count": 0,
    "drawdown_pct": 0.42
  },
  "symbol": {
    "name": "XAUUSD",
    "path": "Metals\\XAUUSD",
    "digits": 2,
    "point": 0.01,
    "tick_size": 0.01,
    "tick_value": 1.0,
    "contract_size": 100.0,
    "spread_points": 25,
    "spread_float": true,
    "swap_long": -4200.0,
    "swap_short": -600.0,
    "swap_mode": "points",
    "stops_level_points": 0,
    "freeze_level_points": 0,
    "trade_mode": "full",
    "sessions_trade": [
      { "day": 0, "from_min": 60, "to_min": 1439 },
      { "day": 1, "from_min": 0, "to_min": 1439 }
    ]
  },
  "chart": {
    "timeframe": "M15",
    "bid": 2652.40,
    "ask": 2652.65,
    "bar_open_utc": "2026-12-21T14:00:00Z",
    "current_bar": { "o": 2652.1, "h": 2652.8, "l": 2651.9, "c": 2652.4, "tick_volume": 812, "spread": 25 }
  },
  "indicators": [
    { "name": "RSI", "id": "rsi_14", "timeframe": "M15", "buffer": 0, "t": "2026-12-21T14:15:00Z", "v": 58.3 },
    { "name": "ATR", "id": "atr_14", "timeframe": "M15", "buffer": 0, "t": "2026-12-21T14:15:00Z", "v": 2.41 },
    { "name": "EMA", "id": "ema_20", "timeframe": "M15", "buffer": 0, "t": "2026-12-21T14:15:00Z", "v": 2648.7 }
  ],
  "positions": [],
  "commission_estimate": { "known": false, "per_lot_round_turn": null, "source": "no_deal_history" }
}
```

Aturan:
- Semua waktu dikirim dalam UTC; EA memakai `TimeGMT()` untuk konversi dan `TimeTradeServer()` untuk offset broker.
- `login_hash` hanya hash (bukan login/nomor akun/kata sandi). Kata sandi tidak pernah dikirim.
- Indikator yang diekspor diatur di `config/ea_indicators.json` → EA membaca daftar ini via HTTP (`GET /api/v1/ea/config`) atau dari file parameter input EA (tetap otomatis).
- `sessions_trade` dapat kosong (`[]`) untuk simbol tertentu di sebagian broker; engine lalu memakai fallback jadwal sesi forex dari konfigurasi.

### 7.5 Broker Profile (hasil auto-detect + override)

Disimpan di `config/broker_profile.json` (dapat diubah lewat WebUI), dibentuk dari snapshot EA + pengukuran engine:

| Field | Sumber | Metode |
|---|---|---|
| `broker_company`, `terminal_build` | EA `terminal.*` | Otomatis |
| `account_currency`, `leverage`, `trade_mode` | EA `account.*` | Otomatis |
| `gmt_offset_minutes`, `dst_active` | EA `server_time - TimeGMT()` | Otomatis, diperbarui tiap snapshot |
| `symbol.broker_name` | Resolve daftar simbol MT5 | Otomatis (prefix/suffix) |
| `digits`, `point`, `contract_size`, `tick_size`, `tick_value` | EA `symbol.*` | Otomatis |
| `spread_median_pips`, `spread_p95_pips` | Statistik `spread_points` dari heartbeat/snapshot | Dihitung engine, rolling 30 hari |
| `swap_long`, `swap_short`, `stops_level`, `freeze_level` | EA `symbol.*` | Otomatis |
| `sessions_trade` | EA `symbol.sessions_trade` | Otomatis; fallback `config/sessions_default.json` |
| `commission_per_lot_round_turn` | `history_deals_get()` → rata-rata `commission` per lot | Otomatis bila ada deal; sebelum itu `unknown` + override manual |
| `history_quality` | Hitung bar, gap, duplikat dari data yang ditarik | Dihitung engine |
| `overrides` | Input manual WebUI | Manual (menang atas otomatis), dicatat dengan flag `source: "manual"` |

### 7.6 Penyimpanan & Penulisan Atomik

```text
data/                                  (tidak di-commit; dibuat runtime)
├── raw/                               salinan mentah candle (parquet) per simbol/timeframe
├── curated/                           data bersih + indikator + fitur (parquet)
├── db/predictive_engine.duckdb        indeks & tabel query (signals, snapshots, regimes, evaluations)
├── snapshots/ea/YYYY/MM/DD/*.json     arsip snapshot EA (opsional rotasi)
├── signals/
│   ├── latest/XAUUSD_M15.json         sinyal terakhir (atomic write)
│   ├── archive/XAUUSD/M15/YYYY/MM/DD/<id>.json
│   └── signals.jsonl                  log append-only seluruh sinyal
├── models/registry.json               versi model, metrik OOS, data_hash, status rilis
├── evaluations/                       laporan walk-forward (json + csv)
└── logs/engine.log                    log rotasi
```

- **Atomic write:** tulis `*.tmp` di direktori yang sama → `flush` + `fsync` → `os.replace()`.
- **Append-only log:** satu baris JSON per sinyal; baris ditulis setelah file latest sukses.
- **Idempotency:** ditulis ulang untuk `idempotency_key` yang sama → file latest diperbarui, log tidak digandakan.
- **data_hash:** `sha256` atas identitas kumpulan data (simbol, timeframe, jumlah bar, timestamp bar terakhir, versi fitur) — dipakai untuk membuktikan model dilatih pada data yang sama.

### 7.7 Event / Log SSE (`event` v1.0)

```json
{ "ts": "2026-12-21T14:15:06Z", "level": "INFO", "type": "signal.published",
  "symbol": "XAUUSD", "timeframe": "M15", "signal_id": "XAUUSD-M15-2026-12-21T14:15:00Z-a1b2c3d4",
  "message": "action_label=BUY gate=LONG p_up=0.58" }
```

Tipe event: `engine.started`, `engine.stopped`, `bar.closed`, `signal.published`, `status.changed`, `ea.connected`, `ea.disconnected`, `data.warning`, `model.promoted`, `error`.

---

## 8. Metodologi Kuantitatif

### 8.0 Satuan & konvensi

| Istilah | Definisi kerja |
|---|---|
| **Pip** | Untuk XAUUSD (2 digit, point 0.01): 1 pip = 0.10 USD harga (10 point). Engine memakai `pip_size` dari template/simbol; untuk simbol 5 digit, 1 pip = 0.0001. |
| **Bar** | Satu candle time-frame aktif (default M15). Identitas bar = waktu open dalam UTC. |
| **Horizon `h`** | Jumlah bar ke depan (default 4). |
| **Biaya (`cost_pips`)** | Spread efektif + komisi (dikonversi ke pip) + estimasi swap untuk holding melewati rollover. |
| **OOS** | Out-of-sample: data yang tidak pernah dilihat model saat fitting, tanpa tumpang-tindih waktu dengan training. |

### 8.1 Labeling: Triple-Barrier

Label utama adalah hasil **triple-barrier** (López de Prado), bukan sekadar "return positif":

```text
Untuk setiap bar t dengan entry price = close(t) + spread (untuk BUY) / close(t) - spread (untuk SELL):

  TP = entry + k_tp * ATR(t)
  SL = entry - k_sl * ATR(t)
  Horizon = t + h bar

  label(t) = +1  bila TP tersentuh lebih dulu sebelum SL dan sebelum horizon
           = -1  bila SL tersentuh lebih dulu sebelum TP dan sebelum horizon
           =  0  bila horizon tercapai tanpa menyentuh TP/SL (neutral / timeout)

  Jika TP dan SL tersentuh pada bar yang sama -> aturan konservatif: SL menang.
```

| Parameter | Default | Keterangan |
|---|---|---|
| `k_tp` | 1.5 × ATR(14) | Dapat diatur per template. |
| `k_sl` | 1.0 × ATR(14) | |
| `h` | 4 bar | Dari setting horizon. |
| Biaya | spread saat bar + komisi per lot (bila diketahui) | Dihitung di dalam label dan di simulasi PnL. |
| Varian sekunder | `P(TP sebelum SL)` | Dihitung dari model probabilistik pada jalur Monte Carlo / meta-labeling. |

Dua target yang dihasilkan dari labeling:
- **Target arah**: `sign(return h bar)` → untuk model arah (`UP`/`DOWN`/`NEUTRAL`).
- **Target meta-label**: apakah kandidat baseline yang "layak ambil" berakhir di `+1` (TP) atau tidak → target biner 0/1 untuk model meta-labeling.

### 8.2 L1 — Market State

| Model | Output | Peran | Implementasi | Baseline pembanding |
|---|---|---|---|---|
| **EWMA** (RiskMetrics λ=0.94) | σ_t per bar | Baseline volatilitas; dipakai sebelum GARCH siap | numpy/pandas | — |
| **GJR-GARCH(1,1)** | forecast σ untuk `h` bar, parameter (ω, α, γ, β) | Volatilitas ramalan → `volatility.forecast_sigma_pips`, ambang spread/vol, sizing | `arch` (refit rolling, mis. tiap 96 bar, forecast tiap bar) | EWMA harus dikalahkan (QLIKE / MSE) |
| **HMM 3-state** (Gaussian, full covariance pada return & realized vol) | `regime = {calm, active, stress}` (probabilitas + label) | Rezim pasar; memilih perilaku template (mis. mean-reversion hanya saat calm) | `hmmlearn` (fit rolling window, state diurutkan berdasarkan volatilitas) | K-means/quantile threshold volatilitas |
| **Kalman filter** (local linear trend) | `kalman_level`, `kalman_slope_pips_per_bar`, `z_score` | Tren halus, arah baseline, input fitur | numpy (matriks 2×2, implementasi sendiri agar ringan & deterministik) | EMA slope |

Catatan:
- Semua model L1 dilatih **hanya** pada data sampai bar `t` (expanding/rolling window), tidak pernah melihat masa depan.
- HMM diberi batas minimum observasi (mis. 2.000 bar) sebelum output dipakai; di bawah itu `regime = null`.
- Kegagalan fitting (non-konvergensi) tidak menghentikan engine: pakai hasil terakhir yang valid, tandai `diagnostics.notes`.

### 8.3 L2 — Predictor

**Arsitektur: Baseline menentukan arah kandidat → ML memberi meta-label.**

```text
Candles multi-TF + indikator kandidat + L1 state
        │
        ▼
[Baseline Template]  ── aturan deterministik (EMA/Kalman/ATR/rezim) ──▶ kandidat arah ∈ {UP, DOWN, NONE}
        │                                                                      │
        │ jika kandidat ada                                                     │
        ▼                                                                      │
[Feature Builder]  fitur tabular time-aligned (hanya data ≤ t)                  │
        │                                                                      │
        ▼                                                                      │
[Meta-label ML]  LightGBM (fallback: Logistic Regression)  ──▶ p_meta = P(TP sebelum SL | kandidat)
        │
        ▼
[Kalibrasi L3]  isotonic / Platt  ──▶ p_cal terkalibrasi
        │
        ▼
[Probabilitas arah]  p_up, p_down dari baseline + p_meta (lihat 8.4)
```

| Komponen | Isi |
|---|---|
| **Baseline rule-based** (Fase 3) | Aturan deterministik per template. Contoh *Trend-Follow*: `EMA20 > EMA50` pada M15 **dan** `kalman_slope > 0` **dan** `close > EMA200 H1` **dan** `ATR > min` → kandidat `UP`; kebalikannya → `DOWN`; selain itu `NONE`. Keluaran baseline saja sudah menghasilkan JSON sah (dengan `probability` dari frekuensi historis walk-forward + `meta_label: null`). |
| **ML meta-labeling** (Fase 4) | LightGBM classifier kecil (`num_leaves` 15–31, `max_depth` 3–5, `learning_rate` 0.03–0.05, `n_estimators` dibatasi early stopping, regularisasi L1/L2). Kelas 0/1: kandidat baseline menang TP atau tidak. Fallback jika data sedikit: Logistic Regression dengan fitur standar. |
| **Fitur kandidat** | Return log 1/2/4/8/16/96 bar; realized vol rolling (20/50/200); jarak harga ke EMA/SMA (20/50/200) dinormalisasi ATR; RSI(14); MACD histogram; Bollinger %B dan bandwidth; ADX(14); ATR ratio (ATR14/ATR50); Kalman slope & z-score; probabilitas HMM; σ GARCH; jam sesi (sin/cos), menit menuju open/close London/NY; spread relatif. |
| **Indikator dari EA** | Hanya yang **berbasis harga** (RSI, ATR, MA, MACD, BB, ADX, Stoch). Wajib lolos **ablation**: fitur tidak masuk model final jika tidak menambah nilai OOS (Brier/BSS) dibanding tanpa fitur itu. |
| **Transformasi** | Semua fitur terhitung hanya dari bar ≤ `t`; feature versioning (`features_version`); normalisasi statistik (mean/std) dihitung **di dalam fold training**. |
| **Anti-kebocoran** | Purge sebesar `h` bar + embargo (mis. 1–2 hari) antara train dan test di setiap fold walk-forward. |

### 8.4 L3 — Confidence & Kalibrasi

- **Kalibrasi:** isotonic regression (default, butuh ≥ ~500 sampel kalibrasi) atau Platt scaling (logistic) bila data sedikit. Dilatih pada *calibration set* terpisah di dalam walk-forward (bukan data test).
- **Bayesian uncertainty:** aproksimasi bootstrap / Laplace pada model (atau distribusi posterior Wald untuk parameter GARCH) → `confidence` = 1 − ketidakpastian; dilaporkan bersama `probability`.
- **Metrik probabilistik:** Brier score, log-loss, Brier Skill Score (BSS) terhadap base rate, reliability diagram / ECE (Expected Calibration Error).
- **Probabilitas arah:**
  - `p_up = P(UP) = p_meta_cond * w?` — dirumuskan eksplisit per template; bentuk umum:
    `p_up = p_cal(meta=1 | arah=UP)` dinormalisasi terhadap `p_down` dan `p_neutral` dengan prior dari frekuensi baseline (contoh concave: `p_up = p_cal`, `p_down = (1 - p_cal) * q_down`, `p_neutral = (1 - p_cal) * (1 - q_down)`, dengan `q_down` = frekuensi historis lawan-arah from baseline). Implementasi final ditetapkan dan diuji di Fase 4.
  - `direction`: `UP` bila `p_up ≥ θ_dir` dan `p_up > p_down + θ_margin`; `DOWN` simetris; selain itu `UNCERTAIN`.
- **Confidence:** `0..1`, naik saat probabilitas menjauh dari 0.5 dan konsisten dengan kalibrasi historis; `null` sebelum kalibrasi tersedia.

### 8.5 L4 — Decision

- `theta_dir` default 0.55 (dapat diatur per template).
- `EV_net` dihitung sebagai:

```text
EV_net(pips) = p_tp * TP_pips − (1 − p_tp) * SL_pips − cost_pips
```

  dengan `p_tp = p_tp_before_sl` dari L3, `cost_pips` = spread + komisi + estimasi swap.
- Syarat `BUY`/`SELL`: `direction` sesuai **dan** `p_dir ≥ theta_dir` **dan** `EV_net > theta_ev` (default 0 pips) **dan** `status == OK` **dan** `gate` mengizinkan.
- **Cooldown/throttle:** setelah sinyal `BUY`/`SELL`, template dapat memasang `cooldown_bars` untuk mencegah sinyal bertumpuk; spread > `spread_max_pips`; volatilitas di luar `[vol_min_bars, vol_max_bars]` → `WAIT_THROTTLE`.
- **Reasons:** minimal 1 alasan saat `BUY`/`SELL`; algoritma dibatasi 5 alasan teratas (fitur paling berkontribusi via feature importance model + aturan baseline yang aktif).

### 8.6 L5 — Risk Layer (Monte Carlo)

| Komponen | Isi |
|---|---|
| Simulasi | Monte Carlo 2.000–10.000 jalur return `h` bar dari distribusi `t`-Student dengan σ forecast GARCH (atau bootstrap residual empiris); diterapkan pada posisi terbuka & hipotetis. |
| Output | `suggested_lot` (berdasarkan `risk_pct` per trade, mis. 0.5% equity / jarak SL dalam pip), `stop_distance_pips`, `take_profit_pips`, `p_drawdown_breach` (probabilitas DD melewati batas harian/mingguan), `expected_shortfall_pips` (ES 95%). |
| Gate risiko | `LONG`/`SHORT` hanya jika: `suggested_lot ≥ lot_min`, margin cukup, `p_drawdown_breach ≤` batas, tidak sedang melewati `max_positions` (bila pemilik punya posisi nyata — dari observasi akun, **bukan** fitur model). |
| Batas | Arah tidak pernah melonggarkan batas risiko. Bila risiko memblokir → `gate = WAIT` sementara `action` tetap terlihat (audit). |

### 8.7 Template Registry

Template adalah **data konfigurasi** (JSON) di `config/templates/`, dimuat saat start dan dapat dipilih lewat dropdown. Setiap template tervalidasi sendiri (metrik OOS + status rilis).

```json
{
  "id": "trend_follow",
  "version": "1.0.0",
  "name": "Trend Follow",
  "description": "Mengikuti tren multi-timeframe; hanya mengambil sinyal searah tren H1/H4.",
  "default_symbol": "XAUUSD",
  "default_timeframe": "M15",
  "horizon_bars": 4,
  "baseline": {
    "type": "trend_follow",
    "params": { "ema_fast": 20, "ema_slow": 50, "ema_trend_tf": "H1", "ema_trend": 200, "use_kalman": true, "atr_min_ratio": 0.6 }
  },
  "labeling": { "k_tp": 1.5, "k_sl": 1.0, "barrier_atr": 14, "cost_model": "spread_plus_commission" },
  "ml": { "enabled": true, "model": "lightgbm", "calibration": "isotonic", "min_train_bars": 5000 },
  "decision": { "theta_dir": 0.55, "theta_margin": 0.05, "theta_ev_pips": 0.0, "cooldown_bars": 4 },
  "risk": { "risk_pct": 0.5, "max_daily_dd_pct": 2.0, "max_positions": 1, "spread_max_pips": 4.0, "vol_min_ratio": 0.5, "vol_max_ratio": 3.0 },
  "features": { "include_ea_indicators": ["rsi_14", "atr_14", "adx_14"], "include_regime": true },
  "status": "validated | candidate | rejected"
}
```

Perbedaan tiap template hanya di blok `baseline` + `labeling` + `decision` + `risk` + `features`; pipeline-nya sama.

| Template | Baseline (ringkas) | Cocok untuk rezim | Status target |
|---|---|---|---|
| `trend_follow` | EMA20/50 + Kalman slope + filter tren H1 (EMA200) + ATR minimum | active / trending | Fase 3 (default pertama) |
| `vol_regime_only` | Tidak memberi arah; hanya volatilitas + rezim + sizing | semua | Fase 1/3 — *sanity template*, `direction` selalu `UNCERTAIN` |
| `mean_reversion` | RSI ekstrem + jarak ke Bollinger + deviasi Kalman, hanya saat `calm` | calm / ranging | Fase 5 |
| `breakout` | Donchian channel break + ekspansi volatilitas (GARCH naik) | active | Fase 5 |
| `conservative` | Trend-Follow dengan `theta_dir` lebih tinggi (0.62), risk 0.25%, cooldown lebih panjang | semua | Fase 5 |

Aturan template:
- Template baru = file JSON + entri registry; tidak ada perubahan kode bila memakai baseline type yang sudah ada.
- Status `candidate` → `validated` hanya setelah lolos kriteria rilis (Bagian 9.4); status `rejected` tetap tersimpan sebagai catatan.
- Mengganti template di WebUI memicu perhitungan ulang sinyal pada bar berikutnya (dan opsional recompute bar terakhir); model yang dipakai adalah model terdaftar untuk (template, simbol, timeframe) tersebut.

---

## 9. Validasi, Anti-Leakage & Kriteria Rilis

### 9.1 Skema walk-forward

```text
|<----------------------------- data histori (contoh 5 tahun) ----------------------------->|
|<----- 70–80% development (walk-forward) ----->|<------- 20–30% final holdout (beku) ------->|

Walk-forward (expanding atau rolling):
Fold 1: [  TRAIN  ]|purge|embargo|[  TEST  ]
Fold 2: [    TRAIN     ]|purge|embargo|[  TEST  ]
Fold 3: [       TRAIN        ]|purge|embargo|[  TEST  ]
...
 purge   = h bar (horizon) -> label menumpang lintas batas train/test dihapus
 embargo = 1–2 hari (atau 1× horizon mis. 96 bar) -> jeda setelah test sebelum data berikutnya masuk training
```

- Setiap fold: fit scaler, seleksi fitur, fit model, fit kalibrator **hanya di TRAIN**; evaluasi di TEST.
- Holdout final hanya dievaluasi **sekali** saat kandidat model siap promosi.
- Metrik dihitung dari prediksi gabungan seluruh fold TEST (OOS) pada bar yang sama.

### 9.2 Metrik

| Kategori | Metrik | Makna |
|---|---|---|
| Probabilistik | Brier score, log-loss, BSS vs base rate, ECE, reliability curve | Kalibrasi probabilitas |
| Arah | Akurasi bersyarat pada saat `BUY`/`SELL`, win rate | Kualitas sinyal terpilih |
| Trading | Profit factor, Sharpe (per trade / harian), Sortino, max drawdown, rata-rata return per trade, exposure | Nilai ekonomi setelah biaya |
| Volatilitas | QLIKE, MSE vs EWMA | Kualitas GARCH (L1) |
| Rezim | Stabilitas label, durasi rata-rata state, likelihood out-of-sample | Kualitas HMM (L1) |
| Risiko | P(DD melewati batas), ES 95% | Kualitas sizing (L5) |

### 9.3 Biaya

- Spread: dari data spread bar/snapshot (median dan p95 per sesi).
- Komisi: dari `commission_per_lot_round_turn` bila diketahui; bila tidak, dihitung 0 dan ditandai `commission_known: false` di laporan evaluasi (criteria tidak boleh "lulus" dengan asumsi komisi nol bila broker menagih komisi — pemilik dapat mengisi override).
- Swap: untuk posisi yang melewati rollover (hanya jika horizon melewati batas hari broker).

### 9.4 Kriteria rilis model/template (usulan default; dapat diubah pemilik)

Model/template boleh berstatus `validated` dan dipakai sebagai sumber `BUY`/`SELL` hanya bila **semua** terpenuhi pada data OOS (termasuk holdout final):

| # | Kriteria | Ambang default |
|---|---|---|
| 1 | Profit factor setelah biaya | **> 1.20** |
| 2 | Sharpe OOS | **> baseline** (template yang sama tanpa ML) |
| 3 | Max drawdown (simulasi risiko template) | **≤ 10%** (pada risk 0.5%/trade) |
| 4 | Kalibrasi | ECE ≤ 0.05; reliability curve monoton tidak melanggar berat |
| 5 | Brier Skill Score | > 0 (lebih baik dari base rate) |
| 6 | Jumlah sinyal OOS | ≥ 100 trade (agar statistik tidak rapuh) |
| 7 | Konsisten lintas fold | Mayoritas fold tidak negatif (mis. ≥ 60% fold PF > 1) |

Gagal → status `rejected`; engine tetap jalan dengan `vol_regime_only` (tanpa sinyal arah) dan melaporkan alasannya di Evaluasi.

---

## 10. Struktur Backend & Repositori

### 10.1 Struktur repositori

```text
PREDICTIVE-ENGINE-QT/
├── README.md
├── StartPredictiveEngine.py              # Entry point: cek config, start server, start loop, buka browser
├── requirements.txt
├── docs/
│   ├── PREDICTIVE-ENGINE_BLUEPRINT.md    # Dokumen ini
│   └── MANUAL_TEST_WINDOWS.md            # Daftar uji manual pendek di PC pemilik (dibuat di Fase 0/1)
├── core/                                 # Logika besar, satu file per tanggung jawab
│   ├── __init__.py
│   ├── config.py                         # Load/validasi settings, templates, broker profile, lock simbol/timeframe
│   ├── data_feed.py                      # MT5 rates, EA snapshot/handshake, broker profile, kalender (Fase 7)
│   ├── market_state.py                   # EWMA, GJR-GARCH, HMM, Kalman (L1)
│   ├── features.py                       # Feature engineering multi-timeframe + ablation helper (L2)
│   ├── labeling.py                       # Triple-barrier + cost model + outcome evaluator
│   ├── models.py                         # Baseline rules, ML meta-labeling, kalibrasi, model registry (L2/L3)
│   ├── backtest.py                       # Walk-forward purge+embargo, metrik, laporan evaluasi (L4-eval)
│   ├── risk.py                           # Monte Carlo, ES, saran lot, P(DD) (L5)
│   ├── signal_engine.py                  # Orkestrasi per bar close, Decision Object, status gating, JSON atomik, event
│   └── server.py                         # FastAPI: endpoints, SSE, serve webui/ statis
├── config/
│   ├── settings.yaml                     # Default runtime (port, settle delay, log level, dll.)
│   ├── templates/
│   │   ├── trend_follow.json
│   │   ├── vol_regime_only.json
│   │   └── ...                           # mean_reversion, breakout, conservative (Fase 5)
│   ├── ea_indicators.json                # Indikator yang diekspor EA Connector
│   ├── broker_profile.json               # Dibentuk otomatis + override (runtime)
│   └── sessions_default.json             # Fallback jam sesi forex
├── schemas/
│   ├── signal.schema.json                # JSON Schema v1.0
│   ├── ea_snapshot.schema.json
│   ├── broker_profile.schema.json
│   └── event.schema.json
├── webui/
│   ├── index.html                        # Satu halaman, tab Switching di JS (atau beberapa partial HTML)
│   ├── styles.css                        # Token CSS + komponen (1px border, radius 0)
│   ├── app.js                            # State, fetch API, SSE, render
│   ├── vendor/
│   │   ├── tailwind-browser.js           # Tailwind browser build, di-vendor lokal (offline)
│   │   └── icons/                        # Ikon SVG lokal (glyph Lucide disalin)
│   └── assets/                           # Logo/nama aplikasi, favicon
├── PES_EA_Connector/
│   ├── Predictive_Engine_Connector.mq5   # Entry point EA
│   └── MQL5_resources/
│       ├── PES_Http.mqh                  # Wrapper WebRequest + JSON serializer ringan
│       ├── PES_Json.mqh                  # Builder JSON (string/angka/bool/array/objek)
│       ├── PES_Snapshot.mqh              # Kumpulan data terminal/akun/simbol/chart/indikator/posisi
│       ├── PES_Indicators.mqh            # Handle indikator & pembacaan buffer
│       └── PES_Hud.mqh                   # Panel HUD di chart + panah/alerts
├── tests/
│   ├── fixtures/                         # Data sintetis deterministik (candles, snapshot, sinyal)
│   └── test_*.py                         # Unit, kontrak JSON Schema, API
└── data/                                 # Runtime (gitignored)
```

### 10.2 Tanggung jawab modul

| Modul | Kelas utama (contoh) | Tanggung jawab | Fase |
|---|---|---|---|
| `config.py` | `Settings`, `TemplateRegistry`, `ConfigStore` | Baca YAML/JSON, validasi tipe & rentang, nilai default, lock simbol/timeframe aktif, simpan perubahan dari WebUI (atomic). | Fase 0 |
| `data_feed.py` | `MT5Feed`, `EASnapshotStore`, `BrokerProfile`, `DataQuality` | Backfill & incremental rates, auto-resolve simbol broker, parse snapshot EA, statistik spread, kualitas data. | Fase 1 |
| `market_state.py` | `EwmaVol`, `GjrGarch`, `RegimeHmm`, `KalmanTrend`, `MarketStateEngine` | Fit/forecast L1 per bar, serialisasi state untuk JSON. | Fase 2 |
| `features.py` | `FeatureBuilder`, `FeatureSpec` | Bangun fitur multi-timeframe time-aligned; versi fitur; daftar fitur final dari registry. | Fase 3–4 |
| `labeling.py` | `TripleBarrier`, `CostModel`, `OutcomeResolver` | Label triple-barrier, biaya, resolusi outcome untuk scoreboard. | Fase 3 |
| `models.py` | `BaselineRule`, `MetaLabelModel`, `Calibrator`, `ModelRegistry` | Aturan baseline per template, training & inference ML, kalibrasi, registry versi & hash. | Fase 3–4 |
| `backtest.py` | `WalkForward`, `Metrics`, `ReleaseGate` | Split purge/embargo, evaluasi fold, laporan, cek kriteria rilis. | Fase 3 |
| `risk.py` | `MonteCarloRisk`, `PositionSizer` | Simulasi jalur, ES, lot saran, P(DD), gate risiko. | Fase 5 |
| `signal_engine.py` | `SignalEngine`, `DecisionBuilder`, `SignalWriter`, `EventBus` | Scheduler bar close, status gating, Decision Object, derivasi label, JSON atomik, JSONL, SSE event. | Fase 0 (kerangka) → Fase 5 |
| `server.py` | `create_app()`, routers | Endpoint REST, SSE, static files, validasi request. | Fase 0 |
| `StartPredictiveEngine.py` | `main()` | Cek Python/deps/config, start uvicorn thread, start engine loop, buka browser (opsional `--no-browser`), shutdown rapi. | Fase 0 |

Prinsip pemeliharaan: file kecil yang bukan logika besar tidak dibuat terpisah — helper pendek digabung ke modul pemiliknya.

---

## 11. EA Connector (MQL5) — `PES_EA_Connector`

### 11.1 Tanggung jawab

| Fungsi | Detail |
|---|---|
| **Handshake** | Saat `OnInit`/reconnect: kirim versi EA, simbol chart, timeframe chart, login hash, terminal info. |
| **Heartbeat** | Timer 5 detik: kirim status terminal (connected, trade allowed), waktu UTC, bid/ask, spread. |
| **Snapshot** | Per bar close, per 60 detik, dan saat diminta: terminal, akun, simbol, chart, indikator, posisi, estimasi komisi. |
| **Polling sinyal** | Timer 1–5 detik: `GET /api/v1/signal?symbol=<chart symbol base>&timeframe=<TF chart>`. Simpan cache lokal sinyal terakhir. Jika `idempotency_key` baru → tampilkan panah + alert + update HUD; kirim ACK. Jika `409` symbol mismatch → status HUD "symbol mismatch". |
| **HUD** | Panel di chart (pojok kiri atas): status koneksi engine, simbol/timeframe, status, `action_label`, `gate`, `direction`, `p_up / p_down`, `confidence`, `status`, `expires_at` countdown, `reasons` (2–3 baris), waktu sinyal terakhir. |
| **Alert/Notifikasi** | Opsional parameter input: `Alert()` popup, `SendNotification()` (mobile metaquotes ID bila pemilik mengaktifkan), sound. Hanya untuk `BUY`/`SELL` baru (atau sesuai setting). |
| **Log** | Tulis log teks di `MQL5/Files/PredictiveEngine/ea_log_YYYYMMDD.txt` (append). |
| **Mode degradasi** | Bila engine mati: HUD menampilkan "ENGINE OFFLINE", tidak ada panah, lanjut retry tiap 5 detik. EA tetap aman — tidak melakukan apa pun pada trading. |

EA **tidak** memiliki logika trading: tidak ada `OrderSend`, `OrderClose`, `OrderModify` — bukan hanya tidak dipanggil, tetapi tidak ada kode trading sama sekali (hanya fungsi info/read).

### 11.2 Parameter input EA

| Input | Default | Keterangan |
|---|---|---|
| `InpEngineUrl` | `http://127.0.0.1:8000` | Base URL engine (harus didaftarkan di WebRequest whitelist). |
| `InpHeartbeatSeconds` | `5` | Interval heartbeat. |
| `InpPollSeconds` | `2` | Interval polling sinyal. |
| `InpSnapshotSeconds` | `60` | Snapshot berkala di luar bar close. |
| `InpShowHud` | `true` | Tampilkan HUD. |
| `InpHudCorner` | `CORNER_LEFT_UPPER` | Pojok HUD. |
| `InpAlertOnSignal` | `true` | Popup `Alert()` untuk sinyal baru `BUY`/`SELL`. |
| `InpPushNotification` | `false` | `SendNotification()` mobile (butuh MetaQuotes ID di terminal). |
| `InpDrawArrows` | `true` | Gambar panah pada bar sinyal. |
| `InpLogLevel` | `1` | 0=error, 1=info, 2=debug. |

Daftar indikator yang diekspor tidak menjadi input manual berulang: EA mengambil `GET /api/v1/ea/config` saat handshake (berisi daftar indikator); bila gagal, memakai daftar default tertanam.

### 11.3 Data broker yang di-auto-detect

| Data | MQL5 API | Catatan |
|---|---|---|
| Broker company, terminal name, build, language | `TerminalInfoString/Integer` | — |
| Terminal connected, trade allowed, DLL allowed | `TerminalInfoInteger` | — |
| Waktu server & offset GMT/DST | `TimeTradeServer()`, `TimeGMT()` | `gmt_offset_minutes = (server - gmt)/60`; DST aktif dideteksi dari perubahan offset |
| Akun: login (hash), trade mode (demo/real/contest), currency, leverage, balance, equity, margin, free margin, margin level, profit | `AccountInfo*` | Login di-hash (SHA-256 di MQL5) |
| Jumlah posisi & order | `PositionsTotal()`, `OrdersTotal()` | Daftar posisi juga dikirim (ticket, tipe, volume, harga, SL/TP, profit) |
| Simbol: digits, point, tick size/value, contract size, spread (points, float), swap long/short, swap mode, stops level, freeze level, trade mode | `SymbolInfo*` | — |
| Sesi trading simbol | `SymbolInfoSessionTrade(symbol, day, idx, from, to)` | Sebagian broker kosong → fallback jadwal default |
| Komisi | Tidak ada API langsung | Engine menghitung dari `history_deals_get()` (`commission`) bila ada deal; EA mengirim `commission_estimate.known=false` |
| Kualitas history | — | Diukur engine dari data rates (jumlah bar, gap, duplikat) |

Prioritas konfigurasi: **override manual (WebUI) > auto-detect EA > fallback config default**. Setiap field mencatat `source` (`auto` / `manual` / `default`).

### 11.4 Struktur internal EA (file kecil di `MQL5_resources/`)

```mermaid
flowchart LR
  MAIN["Predictive_Engine_Connector.mq5<br/>OnInit | OnTick | OnTimer | OnDeinit"]
  HTTP["PES_Http.mqh<br/>WebRequest wrapper<br/>GET/POST + status"]
  JSON["PES_Json.mqh<br/>JSON builder + escape"]
  SNAP["PES_Snapshot.mqh<br/>terminal/account/symbol/chart/positions"]
  IND["PES_Indicators.mqh<br/>iCustom handles + CopyBuffer"]
  HUD["PES_Hud.mqh<br/>OBJ_RECTANGLE/LABEL + arrows + alerts"]
  MAIN --> HTTP
  MAIN --> SNAP --> JSON
  SNAP --> IND
  MAIN --> HUD
  HTTP --> JSON
  IND --> SNAP
```

Catatan kompilasi: semua file resource `.mqh` diletakkan di `PES_EA_Connector/MQL5_resources/` dan di-`#include` relatif dari `Predictive_Engine_Connector.mq5`; hanya memakai pustaka standar MQL5 (tanpa DLL eksternal, tanpa `#import`).

---

## 12. WebUI Dashboard Control Panel

### 12.1 Design Brief (5 baris)

1. **Untuk siapa:** satu trader teknis (pemilik) di depan monitor 30" 2K, memantau dan mengatur engine di samping terminal MT5.
2. **Satu pekerjaan tiap layar:** Overview = "apa keputusan bar ini dan seberapa layak dipercaya"; Signals = "audit riwayat sinyal"; Settings = "ubah semua parameter tanpa edit kode"; Broker & Data = "apakah data dan broker sehat"; Evaluation = "apakah model lolos bukti"; Logs = "apa yang sedang terjadi".
3. **Mood (3 kata):** presisi, tenang, instrumental.
4. **Arah terpilih:** *native Windows instrument panel* — chrome abu gelap ala aplikasi desktop Windows (menu strip, toolbar, panel dock, status bar), permukaan `#090a0d`, garis 1 px, sudut 0 px, angka tabular monospace, tanpa dekorasi SaaS.
5. **Yang diingat:** **Decision Gauge** — satu blok pusat yang menampilkan `p_up` vs `p_down` dengan pita threshold, status gate, dan label keputusan; berubah dengan sapuan singkat saat bar close baru masuk.

### 12.2 Batasan tampilan (terkunci)

| Aspek | Aturan |
|---|---|
| Tema | Dark mode saja. Background halaman `#090a0d`. |
| Responsive | **Tidak ada.** Layout tetap untuk target 2560×1440 (viewport efektif ≥ 2400×1280). Di layar lebih kecil boleh muncul scroll halaman; tidak ada media query/mobile menu. |
| Border | **Semua pemisah dan kontrol memakai garis 1 px.** Tidak ada shadow tebal, tidak ada gradient dekoratif. |
| Radius | **0 px di semua elemen** (panel, tombol, input, dropdown, modal, badge, scrollbar). |
| Kepadatan | Tinggi baris tabel 28 px; kontrol 28–32 px; padding panel 8–12 px; font data 12–13 px. |
| Gaya | Native Windows software: title bar aplikasi, menu strip (`File · Engine · Data · View · Help`), toolbar ikon + combobox, panel dock dengan title bar sendiri, status bar bawah, tooltip, shortcut keyboard, context menu. Bukan SaaS/CRM generik: tanpa hero, tanpa kartu marketing, tanpa avatar/bulat. |
| Font | UI: `"Segoe UI", Tahoma, sans-serif`; data & angka: `"Cascadia Mono", Consolas, monospace` dengan `font-variant-numeric: tabular-nums`. (Keduanya bawaan Windows; tidak perlu unduh.) |
| Tailwind | Build browser Tailwind di-vendor di `webui/vendor/tailwind-browser.js` dan di-serve dari engine → jalan offline. Bila vendor gagal dimuat, `styles.css` tetap memberi layout dasar (token & grid manual). |
| Ikon | SVG lokal di `webui/vendor/icons/` (gaya outline 1.5 px, ukuran 14/16 px). |
| Aksesibilitas | Kontras teks ≥ 4.5:1; fokus keyboard terlihat (outline 2 px aksen, offset 0); status tidak hanya bergantung pada warna (selalu ada label teks/ikon). |

### 12.3 Design Tokens

Semua warna, ukuran font, spasi, radius, shadow didefinisikan sekali di `webui/styles.css` sebagai CSS variables. Tidak boleh ada hex atau ukuran font lepas di luar token.

```css
:root {
  /* Permukaan */
  --bg:            #090a0d;   /* latar halaman (terkunci oleh pemilik) */
  --surface:       #0e1016;   /* panel */
  --surface-2:     #131720;   /* header panel / baris zebra */
  --surface-3:     #1a1f2b;   /* hover / kontrol aktif */
  --border:        #242a36;   /* stroke 1px standar */
  --border-strong: #343c4d;   /* stroke 1px fokus/terpilih */
  --text:          #e8ebf2;   /* teks utama  (kontras ~15:1 di --bg) */
  --text-muted:    #9aa2b4;   /* teks sekunder (kontras ~7:1 di --surface) */
  --text-dim:      #6b7385;   /* hanya label dekoratif/non-esensial (kontras ~4:1) */

  /* Aksen & semantik */
  --accent:        #38bdf8;   /* aksen utama: pilihan, fokus, link, data netral */
  --accent-bg:     #0b2a3a;   /* latar chip/aksen lembut */
  --up:            #22c55e;   /* BULLISH / UP / BUY / LONG */
  --up-bg:         #0c2a1a;
  --down:          #ef4444;   /* BEARISH / DOWN / SELL / SHORT */
  --down-bg:       #2c1112;
  --warn:          #f59e0b;   /* WAIT / WAIT_THROTTLE / caution */
  --warn-bg:       #2e2108;
  --neutral:       #9aa2b4;   /* NEUTRAL / UNCERTAIN / HOLD */
  --info:          #60a5fa;   /* MARKET_CLOSED */
  --error:         #f87171;   /* error / INSUFFICIENT_DATA */

  /* Tipografi — 6 langkah */
  --font-ui:   "Segoe UI", Tahoma, sans-serif;
  --font-data: "Cascadia Mono", Consolas, monospace;
  --fs-11: 11px;  /* caption, badge, status bar */
  --fs-12: 12px;  /* tabel, label form, log */
  --fs-13: 13px;  /* body, kontrol */
  --fs-14: 14px;  /* subjudul panel */
  --fs-18: 18px;  /* judul panel besar */
  --fs-28: 28px;  /* angka keputusan utama (gauge) */
  --lh-tight: 1.25;
  --lh-body: 1.5;

  /* Spasi — kelipatan 4px */
  --sp-1: 4px;  --sp-2: 8px;  --sp-3: 12px;  --sp-4: 16px;
  --sp-5: 20px; --sp-6: 24px; --sp-8: 32px;

  /* Radius & stroke — terkunci */
  --radius: 0px;
  --stroke: 1px solid var(--border);

  /* Shadow — dua level saja */
  --shadow-0: none;                                /* panel datar */
  --shadow-1: 0 10px 28px rgba(0, 0, 0, 0.65);     /* popover / modal / dropdown */

  /* Dimensi chrome native */
  --h-titlebar: 32px;
  --h-menubar:  26px;
  --h-toolbar:  44px;
  --h-tabstrip: 30px;
  --h-statusbar: 26px;
  --h-row:      28px;
  --h-control:  30px;
  --w-rail:     240px;
}
```

Aturan penggunaan: `--text-dim` tidak dipakai untuk teks esensial (di bawah 4.5:1); angka data selalu `--font-data`; warna semantik hanya untuk sinyal/status, bukan dekorasi; `border-radius: 0 !important` global (scrollbar pun kotak).

### 12.4 Kerangka aplikasi (chrome native)

```text
┌──────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ ▣ PREDICTIVE ENGINE — Quant Signal Machine            [XAUUSD ▾] [M15 ▾] [Trend Follow ▾]   _  □  X      │ 32px titlebar (identitas + konteks aktif + kontrol jendela dekoratif)
├──────────────────────────────────────────────────────────────────────────────────────────────────────────┤
│ File   Engine   Data   View   Help                                                                       │ 26px menu strip
├──────────────────────────────────────────────────────────────────────────────────────────────────────────┤
│ [▶ Start] [■ Stop] │ [⟳ Recompute] [⬇ Export JSON] │ Engine: ● RUNNING   EA: ● ONLINE   MT5: ● CONNECTED │ 44px toolbar
├──────────────────────────────────────────────────────────────────────────────────────────────────────────┤
│ Overview │ Signals │ Settings │ Broker & Data │ Evaluation │ Logs                                         │ 30px tab strip (F1–F6)
├──────────────────────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                                          │
│                                       WORKSPACE (isi tab aktif)                                           │
│                                                                                                          │
├──────────────────────────────────────────────────────────────────────────────────────────────────────────┤
│ ● OK  │ XAUUSD (XAUUSD.m) M15 │ Bar 14:15:00Z │ Status: OK │ EA 3s │ DB 5.2 MB │ v1.0.0 │ 14:15:07Z UTC    │ 26px status bar
└──────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

- Kontrol jendela (`_ □ X`) hanya dekoratif (browser tidak mengizinkan menutup window); menu `File → Exit` menghentikan server via `POST /api/v1/engine/shutdown` (dengan konfirmasi).
- Shortcut: `F1`–`F6` pindah tab, `Ctrl+S` Apply settings, `F5` refresh data, `Ctrl+L` fokus filter log, `Esc` tutup modal/dropdown.

### 12.5 Tab 1 — Overview (Command Center)

Layout grid tetap (3 kolom × 2 baris pada 2560 px):

```text
┌──────────────────────────────┬─────────────────────────────────────────────┬──────────────────────────────┐
│ DECISION  (focal point)      │ PRICE CHART  M15 + penanda sinyal           │ MARKET STATE                 │
│                              │                                             │  Volatility (GJR-GARCH)     │
│   ┌──────────────────────┐   │  ┌───────────────────────────────────────┐  │   σ forecast : 24.0 pips/4b  │
│   │   ║  p_up  0.58 ████ │   │  │                                       │  │   ann. 14.2%  [sparkline]    │
│   │   │  p_dn  0.30 ██   │   │  │   candlestick + marker BUY/SELL       │  │  Regime (HMM)                │
│   │   │  neut  0.12 █    │   │  │   + garis expires_at, garis entry     │  │   calm 18%  active 71%  stress 11% │
│   │   └──────────────────────┘   │  └───────────────────────────────────────┘  │  Trend (Kalman)              │
│   ┌──────────────────────┐   │                                             │   slope +3.1 pips/bar  z 0.9 │
│   │  ACTION  BUY         │   │  [1m] [5m] [15m] [1h] [4h] [D]   TF chart   │  Risk & Sizing (MC)          │
│   │  GATE    LONG        │   │                                             │   lot 0.08 · SL 70p · TP 105p│
│   │  CONF    0.62        │   │                                             │   P(DD breach) 4% · ES 41p   │
│   └──────────────────────┘   │                                             │                              │
│  Direction: UP  Regime trend: BULLISH │                                     │ DATA QUALITY & GATES         │
│  EV_net +4.2 pips (cost 3.1)  │                                             │   fresh ✓  bars 5000/500 ✓   │
│  Reasons:                     │                                             │   spread 2.4p ✓ EA online ✓   │
│   1. EMA20 > EMA50, slope +   │                                             │   gate: OK                   │
│   2. p(layak ambil)=0.61 ≥ .55│                                             │                              │
├──────────────────────────────┴─────────────────────────────────────────────┴──────────────────────────────┤
│ RECENT SIGNALS (8 bar terakhir)                                 │ LIVE EVENTS (SSE)                           │
│ time     │ act  │ gate │ p_up │ dir │ status │ reasons        │ 14:15:06 signal.published BUY p_up 0.58     │
│ 14:15:00 │ BUY  │ LONG │ .58  │ UP  │ OK     │ EMA+slope...   │ 14:15:02 bar.closed XAUUSD M15              │
│ 14:00:00 │ HOLD │ WAIT │ .51  │ UNC │ OK     │ p below theta  │ 14:14:58 ea.heartbeat ok                    │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

Komponen & perilaku:
- **Decision Gauge:** batang probabilitas horizontal (`p_up`, `p_down`, `neutral`) + pita threshold `θ_dir` (garis 1 px putus) + angka monospace besar `28px` untuk `action_label` dan `gate`. Baru berubah saat sinyal baru masuk (transisi width 240 ms ease-out, fallback reduced-motion: langsung).
- **Price chart:** canvas 2D vanilla (candlestick, volume bar, marker sinyal, garis entry/expiry, EMA/Kalman overlay). Zoom/pan mouse ringan; crosshair dengan OHLC readout.
- **Market State:** angka + sparkline SVG (σ GARCH 50 bar), bar rezim, metrik Kalman.
- **Risk & Sizing:** angka saran lot, SL/TP, P(DD), ES; label "saran, bukan instruksi eksekusi".
- **Data Quality & Gates:** daftar cek ✓/✗ dengan alasan; hijau/merah + ikon teks.
- **Recent Signals:** tabel 8 baris; klik baris → buka tab Signals dengan baris terpilih.
- **Live Events:** stream SSE; auto-scroll; maks 200 baris di memori.

### 12.6 Tab 2 — Signals (riwayat & audit)

```text
┌───────────────────────────────────────────────────────────────────────────────┬──────────────────────────────┐
│ Filter: [Symbol ▾][TF ▾][Template ▾][Status ▾][Action ▾][From date] [To date] │ SIGNAL DETAIL               │
│         [Apply] [Reset]     1–50 / 1.284                              [◀ ▶]  │ id XAUUSD-M15-14:15:00Z      │
├─────┬──────────┬──────┬──────┬──────┬────────┬──────┬──────┬─────┬────────┤ P(TP<SL) 0.54 · EV +4.2p      │
│time │ act      │ gate │ dir  │ p_up │ p_down │ conf │status│ out │ mod#   │ [Decision] [Reasons] [JSON]  │
│14:15│ BUY  ●   │ LONG │ UP   │ 0.58 │ 0.30   │ 0.62 │ OK    │ —   │ 0.1.0  │ ┌──────────────────────────┐ │
│14:00│ HOLD     │ WAIT │ UNC  │ 0.51 │ 0.47   │ 0.12 │ OK    │ hit │ 0.1.0  │ │ { ...pretty JSON... }    │ │
│13:45│ SELL     │ SHORT│ DOWN │ 0.28 │ 0.61   │ 0.66 │ OK    │ miss│ 0.1.0  │ │ copy · download            │ │
│...  │          │      │      │      │        │      │       │     │        │ └──────────────────────────┘ │
└─────┴──────────┴──────┴──────┴──────┴────────┴──────┴──────┴─────┴────────┴──────────────────────────────┘
```

- Tabel padat: baris 28 px, zebra `--surface-2`, kolom angka rata kanan, header sticky.
- Kolom **out** (outcome) = hasil aktual setelah horizon (hit/miss/timeout) — diisi engine lewat *outcome resolver* (observasi).
- Pagination server-side (`limit=50&offset=`); filter dikirim ke API.
- Detail panel: tab **Decision** (semua field penting), **Reasons** (daftar alasan + fitur teratas), **JSON** (pretty print, tombol copy — via `navigator.clipboard`).
- Ekspor CSV/JSON sesuai filter (`GET /api/v1/signals/export`).

### 12.7 Tab 3 — Settings / Engine Control

Rail kiri (240 px) berisi seksi; kanan adalah form. Semua kontrol memakai `--radius: 0`, border 1 px.

| Seksi | Kontrol | Default | Validasi inline |
|---|---|---|---|
| **General** | Port server (read-only), settle delay detik, log level, buka browser saat start (checkbox), auto-start engine (switcher) | 8000, 2 s, INFO, on, on | Numerik rentang; perubahan butuh Apply |
| **Symbol & Timeframe** | Symbol (dropdown dari daftar simbol MT5 yang tersedia; mis. XAUUSD, XAUUSD.m), Timeframe (M5, M15, M30, H1, H4, D1), Horizon bars (dropdown 1/2/4/8/16 + custom), Backfill bars | XAUUSD, M15, 4, 30000 | Simbol harus ada di MT5; horizon 1–64; hint "mengganti simbol/timeframe memakai model & validasi masing-masing" |
| **Strategy Template** | Template (dropdown dari registry + badge status `validated/candidate/rejected`), lihat ringkasan parameter template (read-only), tombol "Lihat evaluasi" | trend_follow | Template `rejected` menampilkan peringatan kuning (boleh dipilih untuk riset, bukan sinyal) |
| **Decision Thresholds** | `theta_dir` (0.50–0.95), `theta_margin`, `theta_ev_pips`, `cooldown_bars` | 0.55, 0.05, 0.0, 4 | Rentang & relasi (`p_dn + θ_margin < 1`) |
| **Risk** | Risk % per trade, max daily DD %, max positions, spread max pips, vol min/max ratio, override komisi per lot (opsional) | 0.5, 2.0, 1, 4.0, 0.5/3.0, kosong | Rentang; kosong = auto |
| **Market Data Sources** | Kalender MT5 (switcher ON/OFF + interval detik), Alpha Vantage (switcher + API key tersamar + interval + cache TTL), OSINT (switcher + interval + daftar feed) — semua berlabel "Fase 7 / tidak aktif di versi awal" | OFF, OFF, OFF | Key disimpan terenkripsi sederhana/obfuscated di config lokal, tidak ditampilkan balik |
| **EA Connector** | Heartbeat seconds (read-only dari EA), snapshot interval, info status, tombol "Request snapshot" | — | Status saja |

Perilaku form:
- **Dirty state:** perubahan belum disimpan ditandai di tombol `Apply` (chip `*`), `Ctrl+S` = Apply, `Revert` mengembalikan nilai tersimpan.
- **Validasi inline:** pesan error di bawah field (1 px border kiri `--error` + teks), field tetap berisi nilai yang diketik; tombol Apply nonaktif saat ada error.
- **Apply** → `PUT /api/v1/settings` → engine memvalidasi ulang, menulis config atomik, balas 200 dengan diff; error 422 ditampilkan di banner atas form.
- Setiap perubahan tercatat di log (`settings.changed`).

### 12.8 Tab 4 — Broker & Data

- **Broker Profile** (tabel field | nilai | sumber `AUTO`/`MANUAL`/`DEFAULT` | tombol edit untuk field yang boleh di-override). Field manual diberi tombol "reset ke auto".
- **Spread statistics** (median, p95, chart per jam sesi — SVG 1 px).
- **Sessions** (tabel 7 hari: sesi trade & quote dalam waktu broker + UTC).
- **Symbol contract** (digits, point, contract size, tick value, stops/freeze level, swap).
- **Data Quality** (jumlah bar per timeframe, gap, duplikat, umur data terakhir, status backfill).
- **EA Connection** (online/offline, versi EA, terminal build, waktu handshake terakhir, heartbeat terakhir).

### 12.9 Tab 5 — Evaluation

- **Release Gate Checklist**: daftar kriteria rilis (Bagian 9.4) dengan nilai aktual vs ambang, status ✓/✗, kesimpulan `VALIDATED` / `REJECTED` / `INSUFFICIENT DATA`.
- **Metric tiles** (grid 6): Brier, Log-loss, BSS, ECE, Profit Factor, Sharpe; plus Win rate, Max DD, jumlah trade OOS.
- **Calibration chart**: reliability diagram (SVG: diagonal acuan + kurva model + histogram sampel).
- **Equity curve** simulasi OOS (SVG/canvas, 1 px line).
- **Walk-forward table**: tiap fold (periode train, test, jumlah bar, metrik).
- **Template comparison**: tabel semua template × status × metrik utama.
- **Ablation table**: fitur/kelompok fitur → ΔBSS, ΔPF (menunjukkan apa yang terbukti menambah nilai).
- Tombol "Jalankan evaluasi ulang" (`POST /api/v1/evaluation/run` — heavy, berjalan background, progress bar).

### 12.10 Tab 6 — Logs

- Stream SSE live, filter level (`ERROR`, `WARN`, `INFO`, `DEBUG`), filter teks, tombol Pause/Resume, Clear, auto-scroll.
- Format baris: `HH:MM:SS.mmm LEVEL type message` — monospace 12 px, warna level: error `--error`, warn `--warn`, info `--text`, debug `--text-dim`.
- Batas 2.000 baris di memori; riwayat awal dari `GET /api/v1/logs?limit=500`.

### 12.11 State per layar

| State | Overview / Signals / Broker / Evaluation | Settings | Logs |
|---|---|---|---|
| **Loading** | Skeleton blok ber-border 1 px dengan garis shimmer horizontal (layout sama persis dengan konten final; tanpa layout shift) | Skeleton field + rail | Skeleton 12 baris |
| **Empty** | Panel kosong menampilkan pesan spesifik produk, mis. "Belum ada sinyal. Engine menunggu bar M15 close berikutnya (≈ 3 mnt) atau tekan Recompute." + tombol aksi lanjut | "Belum ada perubahan" | "Belum ada log pada filter ini." |
| **Error** | Banner 1 px `--error`: penyebab singkat + tombol `Retry` (memanggil ulang endpoint) | Error 422 per field + banner | Banner "SSE terputus — mencoba ulang (5 s)" |
| **Stale / disconnected** | Chip kuning "Data basi 45 s" di status bar + overlay tipis di panel data | Read-only saat engine offline | Menunggu koneksi |
| **Long content** | Tabel scroll internal (bukan halaman); angka 1.284.532 dengan pemisah ribuan; teks reasons maks 3 baris + expand | Nilai panjang di input lebar penuh | Virtualisasi sederhana (render 200 baris) |
| **Conflict** | 409 symbol mismatch → banner "Chart EA XAUUSD ≠ engine EURUSD" | — | Event `ea.symbol_mismatch` |

### 12.12 Interaksi & Motion

| Elemen | Hover | Active | Focus-visible | Disabled |
|---|---|---|---|---|
| Tombol | bg `--surface-3`, border `--border-strong` | bg `--surface-2` (tertekan) | outline 2 px `--accent` | teks `--text-dim`, border `--border`, cursor not-allowed |
| Combobox/input | border `--border-strong` | border `--accent` | outline 2 px `--accent` | bg `--surface`, teks `--text-dim` |
| Baris tabel | bg `--surface-3` | bg `--accent-bg` | outline 2 px `--accent` inset | — |
| Tab | bg `--surface-2` | tab aktif: border bawah 2 px `--accent` | outline 2 px `--accent` | — |

- Ukuran target klik desktop 28–32 px (kontrol padat); baris tabel 28 px penuh dapat diklik.
- **Motion:** feedback 120–240 ms; transisi gauge/bar 240 ms ease-out; LED status berkedip satu kali saat event baru (bukan loop). `@media (prefers-reduced-motion: reduce)` → semua transisi 0 ms, tanpa kedip.
- **Signature moment (satu saja):** saat event `signal.published` masuk, gauge mengisi ulang dari tengah ke nilai baru dalam 240 ms dan baris baru muncul di tabel Recent Signals dengan highlight `--accent-bg` selama 1,2 s.

---

## 13. Server API, Keamanan & Lingkungan

### 13.1 Endpoint

| Method | Path | Fungsi | Konsumen |
|---|---|---|---|
| GET | `/api/v1/health` | Cek hidup, versi, uptime | WebUI, launcher |
| GET | `/api/v1/status` | Ringkasan status engine, MT5, EA, simbol/timeframe aktif, kualitas data | WebUI status bar |
| GET | `/api/v1/signal` | Sinyal terakhir untuk `symbol` & `timeframe` (query). 409 bila beda dengan aktif | EA, WebUI |
| GET | `/api/v1/signals` | Riwayat sinyal (filter `symbol, timeframe, template, status, action, from, to, limit, offset`) | WebUI Signals |
| GET | `/api/v1/signals/{id}` | Detail satu sinyal | WebUI detail |
| GET | `/api/v1/signals/export` | Ekspor CSV/JSON sesuai filter | WebUI |
| POST | `/api/v1/engine/recompute` | Hitung ulang bar terakhir | WebUI toolbar |
| POST | `/api/v1/engine/start` / `/stop` | Start/stop loop prediksi | WebUI toolbar |
| POST | `/api/v1/engine/shutdown` | Matikan server dengan rapi | WebUI menu File |
| GET/PUT | `/api/v1/settings` | Baca / ubah settings (validasi, atomic save) | WebUI Settings |
| GET | `/api/v1/templates` | Daftar template + status validasi | WebUI |
| GET | `/api/v1/broker/profile` | Profil broker (auto + override) | WebUI |
| PUT | `/api/v1/broker/overrides` | Set/hapus override manual | WebUI |
| GET | `/api/v1/data/quality` | Ringkasan kualitas data per timeframe | WebUI |
| GET | `/api/v1/market-state/latest` | Output L1 terakhir (vol, regime, trend) | WebUI |
| GET | `/api/v1/chart/candles` | Candle untuk chart (`limit`) | WebUI chart |
| GET | `/api/v1/evaluation/summary` | Ringkasan evaluasi & release gate | WebUI |
| POST | `/api/v1/evaluation/run` | Jalankan walk-forward (background) | WebUI |
| GET | `/api/v1/logs` | Riwayat log | WebUI |
| GET | `/events` | SSE stream event | WebUI |
| POST | `/api/v1/ea/handshake` | EA mendaftar | EA |
| POST | `/api/v1/ea/heartbeat` | Heartbeat EA | EA |
| POST | `/api/v1/ea/snapshot` | Snapshot EA | EA |
| POST | `/api/v1/ea/signal-ack` | ACK sinyal dari EA | EA |
| GET | `/api/v1/ea/config` | Daftar indikator yang diminta | EA |
| GET | `/` | WebUI statis (`webui/`) | Browser |

Standar respons error: `{ "error": { "code": "VALIDATION_ERROR", "message": "...", "fields": {...} } }` dengan status HTTP sesuai (400/404/409/422/500).

### 13.2 Lingkungan jalan & launcher

- **Python 3.13.3** di Windows; virtual environment `.venv/` di direktori proyek.
- `StartPredictiveEngine.py [--no-browser] [--port 8000] [--recompute]`:
  1. Cek versi Python & import dependensi (pesan jelas bila kurang).
  2. Muat + validasi `config/settings.yaml`, templates, schema.
  3. Start uvicorn di `127.0.0.1:<port>` (thread background).
  4. Start `SignalEngine` loop (thread/async task): backfill → tunggu bar close → siklus prediksi.
  5. Buka browser ke `http://127.0.0.1:<port>` via `webbrowser.open` (kecuali `--no-browser`).
  6. `Ctrl+C` → shutdown rapi (tulis state, hentikan loop, tutup socket).
- Engine tidak memerlukan MT5 terminal menyala untuk start: bila `mt5.initialize()` gagal, status `INSUFFICIENT_DATA` dengan alasan "MT5 belum konek", dan retry otomatis setiap 10 detik.

### 13.3 Keamanan & batasan sistem (terkunci)

| Aturan | Implementasi |
|---|---|
| Tidak menyentuh registry Windows | Tidak ada modul `winreg`, tidak ada `reg add`, tidak ada installer/registry script. |
| Tidak menyentuh System32 | Semua tulis-baca hanya di direktori proyek (`./data`, `./config`) dan `%APPDATA%\MetaQuotes\Terminal\...\MQL5\Files\PredictiveEngine\` (log EA) melalui path yang diberikan MT5. |
| Tanpa admin / service / driver | Tidak ada `ctypes` ke API sistem, tidak ada pembuatan service, tidak ada elevasi UAC. |
| Jaringan | Server bind `127.0.0.1` saja. EA hanya ke `127.0.0.1`. Tidak ada telemetry, tidak ada auto-update, tidak ada koneksi keluar — kecuali adapter market info (Fase 7) saat di-toggle ON oleh pemilik (Alpha Vantage / feed OSINT). |
| Kredensial | Tidak menyimpan password MT5. Login akun hanya di-hash (SHA-256) di snapshot. API key (Fase 7) disimpan di config lokal dan tidak pernah dikembalikan ke UI dalam bentuk utuh. |
| Input | Semua request divalidasi Pydantic; tidak ada `eval`/`exec` atas input; path file tidak pernah diambil dari input user. |
| Dependensi | Daftar terkunci di `requirements.txt`; diinstal dari PyPI resmi; tanpa paket yang butuh kompilasi manual. |
| EA | Tanpa DLL import, tanpa `OrderSend`; hanya pustaka standar MQL5. |

### 13.4 Dependensi (dicek 2026-12-21 pada PyPI)

| Paket | Versi terbaru saat cek | Wheel Python 3.13 / Windows | Dipakai untuk | Fase |
|---|---|---|---|---|
| `MetaTrader5` | 5.0.6231 | ya (cp313, Windows) | Rates, symbol info, account info | 1 |
| `numpy` | 2.5.5 | ya | Semua numerik | 0 |
| `pandas` | 3.1.2 | ya | Manipulasi data | 0 |
| `pyarrow` | 27.0.0 | ya | Parquet | 1 |
| `duckdb` | 2.0.1 | ya (cp312-abi3, jalan di 3.13) | Indeks & query | 1 |
| `arch` | 9.0.0 | ya | GJR-GARCH | 2 |
| `hmmlearn` | 0.3.3 | ya | HMM rezim | 2 |
| `scikit-learn` | 1.10.0 | ya | Logistic, isotonic, metrik | 3–4 |
| `lightgbm` | 4.7.0 | ya (py3-none-win_amd64) | Meta-labeling | 4 |
| `fastapi` | 0.168.3 | ya (pure python) | API | 0 |
| `uvicorn` | 0.58.0 | ya (pure python) | Server ASGI | 0 |
| `pydantic` | v2 (terpasang bersama FastAPI) | ya | Validasi model | 0 |
| `PyYAML` | terbaru stabil | ya | `settings.yaml` | 0 |
| `jsonschema` | terbaru stabil | ya | Validasi kontrak JSON | 0 |
| `httpx` | terbaru stabil | ya | Test API | 0 |
| `pytest` | terbaru stabil | ya | Test | 0 |

Catatan: versi di atas adalah versi terbaru pada tanggal cek; `requirements.txt` di Fase 0 akan mengunci versi yang dipasang dan teruji di Python 3.13.3. `MetaTrader5` hanya ada untuk Windows — di cloud Linux pengembangan memakai fixture; `data_feed` punya adapter `MT5Feed` dan `FixtureFeed`.

---

## 14. Rencana Fase & Roadmap

### 14.1 Prinsip fase

- Setiap fase berakhir dengan sesuatu yang **bisa dijalankan dan diuji**, bukan setengah modul.
- WebUI dan EA Connector adalah *thread* yang berjalan di tiap fase (shell di Fase 0, panel baru di tiap fase).
- Urutan mengikuti dokumen konsep: data → keadaan pasar → pemotong cepat → prediktor & keyakinan → keputusan & risiko → uji maju → market info.
- Setelah pemilik bilang **"Gass / Eksekusi"**, pengerjaan dimulai dari Fase 0. Setiap fase berhenti untuk laporan + uji manual singkat di PC pemilik.

### 14.2 Ringkasan fase

| Fase | Nama | Inti | Status akhir (bisa diuji) |
|---|---|---|---|
| **0** | Fondasi & Kontrak | Repo, config, schema, server skeleton, WebUI shell, launcher, EA v0 handshake | Engine start, UI tampil offline, EA connect, test schema hijau |
| **1** | L0 — Data Otomatis | Rates MT5, storage, snapshot EA, broker profile, data quality, gating | JSON sinyal stub tiap bar close (status + data_quality) untuk XAUUSD M15 nyata |
| **2** | L1 — Keadaan Pasar | EWMA, GJR-GARCH, HMM, Kalman | `volatility`, `regime`, `trend` terisi & tervalidasi OOS vs baseline |
| **3** | L2 — Pemotong Cepat | Triple-barrier, baseline Trend-Follow & Vol-only, walk-forward, evaluasi | Laporan backtest OOS + vonis "ada/tidak edge" setelah biaya |
| **4** | L2+L3 — Prediktor & Keyakinan | Fitur multi-TF, ablation, meta-label LightGBM, kalibrasi, Bayesian | Signal JSON v1.0 lengkap dengan probabilitas terkalibrasi |
| **5** | L4+L5 — Keputusan & Risiko | Decision lengkap, EV_net, throttle, Monte Carlo sizing, template lanjutan | Semua status & label berfungsi; saran lot; template dropdown |
| **6** | Uji Maju Demo | Forward test di akun demo, monitoring kalibrasi, scoreboard | Laporan kalibrasi live vs OOS setelah N sinyal |
| **7** | Market Info Opsional | Kalender MT5 (MQL5), Alpha Vantage, OSINT; toggle + interval; blackout | Blackout flag bekerja; ablation menunjukkan dampak |

### 14.3 Detail per fase

#### Fase 0 — Fondasi & Kontrak

| Ekosistem | Deliverable |
|---|---|
| Engine | `StartPredictiveEngine.py`, `core/config.py`, `core/signal_engine.py` (kerangka + scheduler), `core/server.py` (health/status/settings/signal stub), `schemas/*.json`, `config/settings.yaml`, `config/templates/vol_regime_only.json` |
| WebUI | Shell (titlebar/menubar/toolbar/tab/statusbar), token CSS, 6 tab dengan state loading/empty/error |
| EA | `PES_EA_Connector` v0: handshake, heartbeat, snapshot terminal/akun/simbol/chart, HUD basic, polling dengan 409 handling |
| Test | `pytest`: schema signal/ea_snapshot, config validation, API smoke dengan `FixtureFeed` (deterministik) |
| Manual di PC | Instal `.venv` Python 3.13.3, pasang EA di chart XAUUSD M15, whitelist `http://127.0.0.1:8000` |

**Exit criteria:** launch satu perintah → server hidup → WebUI tampil di 2560×1440 → EA online di HUD → snapshot masuk dan tersimpan → test hijau.

#### Fase 1 — L0 Data Otomatis

| Ekosistem | Deliverable |
|---|---|
| Engine | `data_feed.py` (MT5Feed backfill/incremental, auto-resolve simbol + suffix, parquet + duckdb), parser snapshot EA, `BrokerProfile` (auto + override), `DataQuality`, gating `MARKET_CLOSED`/`INSUFFICIENT_DATA`/`OK`, `SignalWriter` atomik + `signals.jsonl`, scheduler bar close per timeframe aktif |
| WebUI | Tab Broker & Data live; status bar realtime; Overview panel Data Quality & Gates; Recent Signals |
| EA | Snapshot lengkap indikator (iCustom standard: RSI, ATR, EMA, MACD, BB, ADX), posisi, `sessions_trade`; ACK sinyal; panah (stub sinyal) |
| Test | Fixture multi-TF sintetis, test gating, test atomic write, test idempotency, test round-trip schema |

**Exit criteria:** data nyata XAUUSD M15 + snapshot EA mengalir tanpa input manual; stub JSON ditulis tiap bar close dengan status akurat; ganti simbol/timeframe di WebUI memicu backfill otomatis.

#### Fase 2 — L1 Keadaan Pasar

| Ekosistem | Deliverable |
|---|---|
| Engine | `market_state.py`: `EwmaVol`, `GjrGarch` (rolling refit + forecast h), `RegimeHmm` (%calm/active/stress), `KalmanTrend` (level, slope, z); tulis ke DuckDB + JSON; evaluasi QLIKE/MSE OOS vs EWMA; likelihood HMM OOS |
| WebUI | Panel Market State: σ forecast + sparkline, probabilitas rezim, Kalman; halaman evaluasi L1 sederhana |
| EA | Tidak ada perubahan besar (snapshot sudah cukup) |
| Test | Unit GARCH pada data sintetis (recovers σ), Kalman linear deterministic, HMM pada 3 regime sintetis; test no-lookahead (fit ≤ t) |

**Exit criteria:** setiap bar close JSON memuat `volatility`, `regime`, `trend`; GARCH ≥ EWMA pada QLIKE OOS (atau dilaporkan bila tidak); HMM stabil.

#### Fase 3 — L2 Pemotong Cepat

| Ekosistem | Deliverable |
|---|---|
| Engine | `labeling.py` (triple-barrier + CostModel), `features.py` v1 (fitur harga inti), baseline `trend_follow` & `vol_regime_only`, `backtest.py` (walk-forward purge+embargo, holdout beku, metrik, ReleaseGate), laporan evaluasi JSON/CSV |
| WebUI | Tab Evaluation: metric tiles, walk-forward table, equity curve, release gate checklist; template dropdown di Settings |
| EA | Panah/alert hanya untuk `BUY`/`SELL` yang lolos gating; HUD menampilkan alasan |
| Test | Test label triple-barrier (kasus TP dulu, SL dulu, sama-sama → SL menang, timeout); test purge/embargo (tidak ada irisan indeks); test metrik vs nilai hitung tangan |

**Exit criteria:** laporan OOS Trend-Follow + Vol-only untuk XAUUSD M15 keluar dan reproducible; keputusan jujur "edge ada / tidak ada" setelah biaya dicatat di registry.

#### Fase 4 — L2+L3 Prediktor & Keyakinan

| Ekosistem | Deliverable |
|---|---|
| Engine | Fitur multi-timeframe + indikator EA, **ablation harness**, meta-labeling LightGBM (+ fallback logistic), kalibrasi isotonic/Platt, Bayesian uncertainty, probabilitas arah ternormalisasi, `reasons` otomatis, model registry + `data_hash`, Signal JSON v1.0 penuh (tanpa risk sizing) |
| WebUI | Overview Decision Gauge final dengan threshold band; Evaluation: calibration chart, ablation table, template comparison; JSON viewer |
| EA | HUD menampilkan `confidence`, `p_up/p_down`, `reasons` |
| Test | Test leakage (fitur tidak memakai bar > t), test kalibrasi sintetis, test schema v1.0, test determinisme training (seed) |

**Exit criteria:** JSON v1.0 tervalidasi schema; kalibrator menunjukkan ECE membaik di calibration set; ML dibandingkan adil terhadap baseline (menang → `validated`, kalah → `rejected` + catatan).

#### Fase 5 — L4+L5 Keputusan & Risiko

| Ekosistem | Deliverable |
|---|---|
| Engine | Aturan derivasi Decision penuh, `EV_net` dengan biaya, cooldown/throttle/spread/vol gates, `risk.py` Monte Carlo (lot, SL/TP, P(DD), ES), gate risiko, templates `mean_reversion`, `breakout`, `conservative`; semua field JSON aktif |
| WebUI | Overview Risk & Sizing, Settings Risk + Market Data (placeholder OFF), Signals outcome column |
| EA | HUD final; alert/push opsional |
| Test | Test derivasi label (tabel kebenaran semua kombinasi), test Monte Carlo (seed → deterministik), test EV vs manual |

**Exit criteria:** seluruh 4 keluarga label dan 6 nilai `action_label` bisa muncul sesuai kondisi; saran lot konsisten dengan risk %; template dapat diganti dari dropdown dan memicu model yang benar.

#### Fase 6 — Uji Maju Demo

| Ekosistem | Deliverable |
|---|---|
| Engine | Outcome resolver (label aktual setelah `expires_at`), scoreboard sinyal vs hasil, laporan drift kalibrasi (rolling Brier vs OOS), event `drift.warning` |
| WebUI | Halaman Evaluasi: Forward vs Backtest, scoreboard, drift |
| EA | Log diterima/kedaluwarsa dari ACK |
| Manual di PC | Jalankan 4–8 minggu atau ≥ 200 sinyal di akun demo; catat hasil |

**Exit criteria:** laporan kalibrasi forward tersedia; bila melenceng dari OOS, model ditandai `under_review` dan tidak dipromosikan.

#### Fase 7 — Market Info Opsional (nanti)

| Ekosistem | Deliverable |
|---|---|
| Engine | Adapter kalender (EA ekspor `Calendar*` MQL5 ke file/HTTP), adapter Alpha Vantage (cache + rate limit + backoff), adapter OSINT (feed terpilih); **blackout flag** (window sebelum/sesudah event high-impact → `WAIT_THROTTLE`); toggle ON/OFF + interval dari settings |
| EA | Fungsi ekspor kalender opsional (dijalankan saat setting aktif; jika MQL5 build tidak mendukung `Calendar*`, fitur ditandai tidak tersedia) |
| WebUI | Panel Market Data Sources aktif; tampilan event mendatang di Overview; API key field tersamar |
| Test | Test cache/backoff mock HTTP; test blackout window; ablation dengan vs tanpa blackout |

**Exit criteria:** toggle ON/OFF bekerja; tidak ada request keluar saat OFF; blackout terbukti tidak merusak metrik OOS (atau dilaporkan sebaliknya).

### 14.4 Roadmap

```mermaid
flowchart LR
  P0["Fase 0<br/>Fondasi & Kontrak"] --> P1["Fase 1<br/>L0 Data Otomatis"] --> P2["Fase 2<br/>L1 Keadaan Pasar"] --> P3["Fase 3<br/>L2 Pemotong Cepat"] --> P4["Fase 4<br/>L2+L3 Prediktor & Keyakinan"] --> P5["Fase 5<br/>L4+L5 Keputusan & Risiko"] --> P6["Fase 6<br/>Uji Maju Demo"] --> P7["Fase 7<br/>Market Info Opsional"]
```

```mermaid
gantt
  title PREDICTIVE ENGINE - Roadmap Fase (estimasi relatif, bukan tanggal)
  dateFormat YYYY-MM-DD
  axisFormat %m-%d
  section Inti Mesin
  Fase 0 Fondasi          :p0, 2027-01-01, 4d
  Fase 1 L0 Data          :p1, after p0, 6d
  Fase 2 L1 Market State  :p2, after p1, 6d
  Fase 3 L2 Pemotong      :p3, after p2, 7d
  Fase 4 L2+L3 Keyakinan  :p4, after p3, 8d
  Fase 5 L4+L5 Keputusan  :p5, after p4, 7d
  section Validasi
  Fase 6 Uji Maju Demo    :p6, after p5, 30d
  Fase 7 Market Info      :p7, after p6, 6d
  section Thread Berjalan
  WebUI + EA (tiap fase)  :active, ui, 2027-01-01, 38d
```

---

## 15. Strategi Pengujian & Verifikasi

### 15.1 Piramida test

| Level | Isi | Alat |
|---|---|---|
| Unit | Labeling, derivasi Decision (tabel kebenaran), gating, metrik, Kalman, config validation, JSON builder EA (logika) | pytest |
| Kontrak | Semua contoh JSON terhadap JSON Schema (signal, snapshot, profile, event); aturan `probability` sum = 1; derivasi label | pytest + jsonschema |
| Integrasi | FastAPI dengan `FixtureFeed`: endpoint, 409 symbol mismatch, PUT settings invalid → 422, SSE format, atomic write, idempotency | pytest + httpx |
| Backtest | Walk-forward pada fixture sintetis deterministik (dengan edge yang ditanam → harus terdeteksi; tanpa edge → harus `rejected`) | pytest |
| Browser | WebUI pada 2560×1440: tab, state loading/empty/error, tidak ada overflow/teks terpotong, fokus keyboard, kontras | browser tool (desktop) |
| Manual di PC pemilik | MT5 nyata + EA nyata | `docs/MANUAL_TEST_WINDOWS.md` |

### 15.2 Batas verifikasi di cloud

- Cloud pengembangan adalah Linux: **MetaTrader5 Python package dan kompilasi EA tidak bisa diuji di sini.** Semua yang bergantung pada MT5 nyata diuji lewat `FixtureFeed` deterministik, lalu diverifikasi pemilik di PC Windows dengan daftar uji manual pendek (langkah + hasil yang diharapkan).
- EA `.mq5` ditulis mengikuti pustaka standar MQL5; kompilasi & attach diuji di MetaEditor PC pemilik (langkah uji disertakan).

### 15.3 Contoh daftar uji manual (ringkas, detail di `docs/MANUAL_TEST_WINDOWS.md`)

| # | Langkah | Hasil yang diharapkan |
|---|---|---|
| 1 | Jalankan `StartPredictiveEngine.py` | Browser terbuka, status Engine RUNNING |
| 2 | Attach EA di chart XAUUSD M15 + whitelist URL | HUD: EA ONLINE, engine CONNECTED |
| 3 | Tunggu 1 bar close | JSON latest terbaru, tab Signals berisi baris baru |
| 4 | Ganti timeframe ke H1 di Settings → Apply | Backfill H1 jalan, label timeframe di titlebar H1 |
| 5 | Attach EA di chart EURUSD saat engine XAUUSD | HUD "symbol mismatch", 409 tercatat di log |
| 6 | Matikan engine lalu nyalakan lagi | EA kembali ONLINE otomatis dalam ≤ 10 s |

---

## 16. Risiko Teknis & Mitigasi

| # | Risiko | Dampak | Mitigasi |
|---|---|---|---|
| R-01 | XAUUSD M15 punya spread lebih lebar & karakter berbeda dari FX mayor; edge tipis bisa habis oleh biaya | Sinyal banyak `HOLD` / `rejected` | Cost model ketat sejak Fase 3; `vol_regime_only` tetap berguna; template lain diuji tanpa ubah pipeline |
| R-02 | Overfitting pada walk-forward / leakage | Backtest bagus, live hancur | Purge + embargo otomatis; holdout beku sekali; test no-lookahead; ablation wajib |
| R-03 | Paket `MetaTrader5` hanya Windows; perbedaan versi 3.13 | Gagal import di PC | Wheel cp313 sudah terverifikasi ada di PyPI; `FixtureFeed` + `/api/v1/status` melaporkan MT5 error jelas; fallback tidak ada (Windows wajib) |
| R-04 | EA `WebRequest` diblokir default di MT5 | EA gagal kirim data | Langkah whitelist di dokumen uji manual; HUD menampilkan kode error retcode |
| R-05 | `SymbolInfoSessionTrade` kosong di sebagian broker | Sesi tidak terdeteksi | Fallback `sessions_default.json` + override manual di WebUI |
| R-06 | Komisi tidak diketahui sebelum ada deal history | EV sedikit terlalu optimis | Ditandai `commission_known=false`; override manual; kriteria rilis tidak "lulus" dengan asumsi komisi nol bila broker berkomisi |
| R-07 | HMM / GARCH gagal konvergen pada window tertentu | Output kosong / crash | Try/except → pakai hasil terakhir valid, `diagnostics.notes`, tanpa stop engine; window minimum |
| R-08 | Tailwind CDN butuh internet | UI tanpa gaya saat offline | Tailwind browser build di-vendor lokal; `styles.css` punya fallback token/grid dasar |
| R-09 | Regime shift (news, krisis) membuat model usang | Kalibrasi melenceng | Drift monitor (Fase 6), status `under_review`, `WAIT_THROTTLE` saat stress/blackout |
| R-10 | Port lokal dipakai aplikasi lain | Server gagal start | Deteksi port terpakai → coba port berikutnya (8001…), tulis URL aktual ke log & browser; EA membaca port dari input |
| R-11 | Dua sumber data tidak sinkron (EA bid vs MT5 bar) | Fitur inconsistent | Semua waktu UTC, bar identity = open time UTC, toleransi selisih 1 bar; validasi freshness |
| R-12 | Data history broker buruk / kurang | `INSUFFICIENT_DATA` | Backfill maksimum yang tersedia; kualitas history dilaporkan di Broker & Data; minimum `bars_required` per template |

---

## 17. Definisi "Berhasil" & Definisi Selesai

### 17.1 Kesuksesan per tahap

| Tahap | Ukuran berhasil |
|---|---|
| Fase 0–1 | Pipeline ujung-ke-ujung berjalan: data MT5 nyata + snapshot EA masuk, JSON sinyal (stub) keluar tiap bar close, tanpa input manual. |
| Fase 2 | Volatilitas & rezim lebih baik dari baseline sederhana pada data OOS; tren Kalman stabil. |
| Fase 3 | Laporan walk-forward reproducible; vonis edge jujur (bisa "tidak ada edge" — itu tetap berhasil). |
| Fase 4–5 | JSON v1.0 lengkap terkalibrasi (ECE ≤ 0,05 atau dilaporkan), semua status/label konsisten, saran lot konsisten dengan risiko. |
| Fase 6 | Di akun demo, kalibrasi forward mendekati kalibrasi OOS; scoreboard jelas. |
| Produk | Pemilik bisa memakai sinyal di PC-nya, memahami kenapa engine bilang `BUY`/`WAIT`/`HOLD`, dan mengatur semuanya dari WebUI. |

### 17.2 Definisi selesai (dari dokumen konsep)

Pipeline berjalan **ujung ke ujung**: data MT5 nyata masuk, JSON prediksi keluar, bisa dipakai pemilik di PC-nya. Evaluasi kualitas, tuning, dan uji maju di demo menyusul setelah itu.

---

## 18. Asumsi & Hal Terbuka

| # | Hal | Asumsi yang dipakai sekarang | Cara mengubah |
|---|---|---|---|
| A-01 | Nama simbol logam di broker punya suffix (`.m`, `m`, `-ECN`) | Di-resolve otomatis dari daftar simbol MT5; nama kanonik `XAUUSD` dipetakan ke simbol broker | Override manual di Broker & Data |
| A-02 | Satu simbol/timeframe aktif pada satu waktu | Satu loop aktif; dropdown mengganti target | (bisa dikembangkan multi-target nanti, di luar scope v1) |
| A-03 | Port default 8000 | Bila terpakai, pindah otomatis ke port bebas berikutnya, ditampilkan di log/status | `--port` atau settings |
| A-04 | Broker memakai waktu server dengan offset tetap terhadap GMT (plus DST) | Dihitung dari `TimeTradeServer - TimeGMT` | Override manual offset |
| A-05 | Jam sesi XAUUSD mengikuti sesi logam broker (bukan 24/5 penuh di semua broker) | Auto-detect via EA, fallback jadwal default forex/XAUUSD | Override di Broker & Data |
| A-06 | Komisi belum diketahui sampai ada deal history | `known=false`; user bisa isi override | Field override komisi |
| A-07 | Sistem nilai default kriteria rilis (Bagian 9.4) disetujui | Dipakai sebagai default template `status` | Edit template / konfigurasi release gate |
| A-08 | Martingale, grid, hedging, atau sinyal intra-bar (bukan bar close) tidak termasuk | Tidak ada di v1 | Perlu perubahan desain baru |
| A-09 | Language MetaEditor Inggris standar untuk nama fungsi | Fungsi baku MQL5 | — |

---

## 19. Glosarium

| Istilah | Arti |
|---|---|
| **Triple-barrier** | Metode labeling dengan dua barrier (TP/SL) + barrier waktu (horizon). |
| **Meta-labeling** | Model ML yang memprediksi apakah kandidat sinyal dari baseline layak diambil (bukan memprediksi arah langsung). |
| **Walk-forward** | Evaluasi bergulir: train di masa lalu, uji di masa depan berikutnya, berulang. |
| **Purge / Embargo** | Pemotongan sampel di sekitar batas train/test agar label yang menumpang tidak bocor. |
| **Brier score / BSS** | Ukuran akurasi probabilistik; BSS membandingkan terhadap base rate. |
| **ECE** | Expected Calibration Error — rata-rata selisih probabilitas prediksi vs frekuensi aktual. |
| **GJR-GARCH** | Varian GARCH asimetris (dampak kejutan negatif berbeda dari positif). |
| **HMM** | Hidden Markov Model — model state rezim tersembunyi. |
| **Kalman filter** | Filter rekursif untuk estimasi level & slope tren yang halus. |
| **QLIKE** | Fungsi kerugian untuk evaluasi forecast volatilitas (robust terhadap outlier). |
| **EV_net** | Expected Value bersih setelah biaya (pips). |
| **ES (Expected Shortfall)** | Rata-rata kerugian pada ekor distribusi (di luar persentil 95%). |
| **ΔBSS / ΔPF (ablation)** | Perubahan metrik ketika satu fitur/kelompok fitur dihilangkan. |
| **Decision Object** | Satu objek keputusan; sumber tunggal semua label. |
| **action_label** | Label 6-nilai turunan: `BUY · SELL · HOLD · WAIT_THROTTLE · MARKET_CLOSED · INSUFFICIENT_DATA`. |
| **Template** | Bundel konfigurasi strategi: baseline + labeling + ML + decision + risk + features. |
| **FixtureFeed** | Adapter data sintetis deterministik untuk test tanpa MT5. |
| **SSE** | Server-Sent Events — stream satu arah server → browser. |

---

## 20. Changelog

| Versi | Tanggal | Perubahan |
|---|---|---|
| 1.0 | 2026-12-21 | Draf final pertama: arsitektur tiga ekosistem, lima keluarga data dengan pemisahan jalur prediksi/observasi, Decision Object tunggal, kontrak JSON v1.0, metodologi L0–L5, template registry, spesifikasi EA Connector, spesifikasi WebUI native Windows dark 2560×1440, API, dependensi Python 3.13, rencana fase 0–7, risiko, asumsi, glosarium. Proyek hanya memiliki satu EA Connector. |
