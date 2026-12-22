# Scope Planning — Perbaikan BUG & Anomaly + Pengembangan Ekosistem PREDICTIVE ENGINE

- **Status dokumen:** Draft scope planning — menunggu approval user sebelum implementasi
- **Tanggal forensik:** 2026-12-22 (UTC)
- **Basis kode:** `origin/main` @ `bd6664f` (Phase 7)
- **Cakupan:** Backend Python (FastAPI), EA Connector MQL5, WebUI, dan operasional Windows
- **Prinsip:** memperbaiki akar masalah (bukan gejala), menjaga kompatibilitas endpoint yang sudah ada, dan membuat program lebih fleksibel serta tidak merepotkan user
- **Catatan layout:** WebUI dirancang desktop-only (2560x1440, `--w-min: 2400px`). Verifikasi visual hanya di 2560px dan 1280px; 390px bukan target.

---

## 1. Ringkasan Eksekutif

Log Windows menunjukkan dua bug berbeda yang saling menutupi sehingga engine terlihat "hidup" tetapi tidak pernah menghasilkan sinyal:

1. **Bug numpy truthiness** di `core/mt5_feed.py:336` — `if not raw:` dipanggil pada hasil `copy_rates_from_pos()` yang bertipe `numpy.ndarray`. Python melempar `ValueError: The truth value of an array with more than one element is ambiguous`. Feed MT5 gagal total sebelum bar diproses.
2. **Bug nama file arsip ilegal di Windows** di `core/storage.py:100-117` — nama file arsip memakai `signal_id` yang mengandung karakter `:`. Windows menolak path tersebut dengan `OSError: [Errno 22] Invalid argument`. Karena `write_signal()` menulis latest + archive + JSONL dalam satu blok, kegagalan arsip membatalkan seluruh siklus: sinyal tidak tersimpan di memori (`core/signal_engine.py:1553` baru dijalankan setelah `write_signal` di `:1538`), event tidak dipublikasikan, recompute WebUI gagal HTTP 500, dan EA tetap melihat sinyal lama atau 404.

Setelah kedua bug itu, tersisa beberapa anomali desain yang membuat ekosistem terasa "konservatif" dan menyulitkan user:

- EA hanya bisa **membaca** (HTTP polling 2 detik) — tidak ada push, tidak ada antrean, tidak ada retry, dan tidak bisa menerima perintah trading dari WebUI (BUY/SELL/CLOSE ALL).
- Status `ONLINE` di HUD EA hanya berarti "backend bisa dihubungi", bukan "engine sehat" — error engine tidak terlihat di HUD.
- Sinkronisasi symbol/timeframe bersifat satu arah dan kaku; ganti chart/timeframe memicu `409 MISMATCH` permanen.
- Mode feed (`mt5` vs `fixture`) ditentukan sekali saat start; jika MT5 belum terbuka, engine terjebak di fixture sampai user restart manual.
- Folder hasil ekstrak ZIP (`...-main (14)`) menjebak user — `git pull` di folder lain tidak berpengaruh, tanpa peringatan.
- Shutdown/restart menghasilkan noise `Invalid HTTP request received` karena koneksi SSE diputus paksa.

Rencana perbaikan dibagi menjadi **Fase 0–4** (bug fix → kanal kontrol EA → sinkronisasi konteks dua arah → eksekusi trading → polish & fleksibilitas), dengan pengujian otomatis di backend (cloud) dan verifikasi live di Windows (MT5).

---

## 2. Data Forensik (Verbatim & Terverifikasi)

### 2.1 Cuplikan log server Windows (2026-12-22, 10:47–10:51 UTC)

```text
10:47:04Z INFO  engine.started  PREDICTIVE ENGINE 0.7.0 server listening on http://127.0.0.1:8089/ (phase 6, feed=mt5).
10:47:04Z INFO  engine.started  Engine loop started (v0.7.0, phase 6, feed=mt5).
10:47:04Z INFO  ea.connected    EA Connector connected via handshake: v1.0.0 on XAUUSD/D1.
10:48:29Z WARN  data.warning    Feed fetch failed for XAUUSD/M5: ValueError: The truth value of an array with more than one element is ambiguous. Use a.any() or a.all()
10:48:29Z ERROR error           Unhandled server error: OSError: [Errno 22] Invalid argument: 'C:\\Users\\WORKSTATION\\Documents\\TradingOS-PJK\\PREDICTIVE-ENGINE-QT-main (14)\\PREDICTIVE-ENGINE-QT\\data\\signals\\archive\\XAUUSD\\M5\\2026\\12\\22\\.XAUUSD-M5-2026-12-22T10:45:00Z-7e49c6a7.json.19796.52145e7c.tmp'
10:49:26Z INFO  ea.connected    EA Connector connected via heartbeat: v1.0.0 on XAUUSD/M5.
10:50:41Z INFO  engine.started  Engine loop started (v0.7.0, phase 6, feed=fixture).
10:50:55Z INFO  ea.connected    EA Connector connected via handshake: v1.0.0 on XAUUSD/M5.
10:51:22Z INFO  ea.connected    EA Connector connected via heartbeat: v1.0.0 on XAUUSD/M5.
10:51:38Z INFO  ea.connected    EA Connector connected via handshake: v1.0.0 on XAUUSD/M5.
```

### 2.2 Temuan kode (diverifikasi ulang pada `bd6664f`)

| ID | Lokasi | Fakta | Status |
|----|--------|-------|--------|
| F-1 | `core/mt5_feed.py:336` | `if not raw: break` pada hasil `copy_rates_from_pos()` (numpy array) | **Masih ada** — belum diperbaiki |
| F-2 | `core/storage.py:100-117` | `archive_path` memakai `signal_id` yang berisi `:` (timestamp UTC), lalu `atomic_write_text(archive_path, text)` | **Masih ada** — belum diperbaiki |
| F-3 | `core/signal_engine.py:1538` vs `:1553` | `self.storage.write_signal(signal_doc)` sebelum `self._last_signal = copy.deepcopy(signal_doc)`; exception arsip membatalkan update memori, event `signal.published`, dan `forward_report()` | **Masih ada** |
| F-4 | `core/config.py:53-70` | `atomic_write_text` membuat temp file `.{name}.{pid}.{hex}.tmp` lalu `os.replace`; target path ilegal membuat `open()`/`os.replace()` gagal `Errno 22` | Perilaku wajar; path harus disanitasi |
| F-5 | `core/server.py:491-533`, `core/server.py:582-620` | `sse_stop` diset saat shutdown/restart, tetapi koneksi keep-alive/SSE klien dapat ditutup paksa di sisi uvicorn → log `Invalid HTTP request received` | **Masih ada** (noise) |
| F-6 | `core/server.py:623-675`, `core/signal_engine.py:236-276` | Endpoint EA hanya handshake/heartbeat/snapshot/signal-ack/config; heartbeat response tidak membawa status engine; tidak ada endpoint antrean perintah | **Masih ada** |
| F-7 | `PES_EA_Connector/Predictive_Engine_Connector.mq5:604-645` | Semua aksi EA di `OnTimer()`: handshake tiap 5 dtk bila belum OK, heartbeat, poll sinyal (`PePollSignal` @ `:364`), snapshot; tidak ada socket/push, tidak ada `OrderSend`/`CTrade` | **Masih ada** (desain v0) |
| F-8 | `PES_EA_Connector/Predictive_Engine_Connector.mq5:206, 272, 434` + `PES_Hud.mqh` | `g_engineStatus` hanya `ONLINE`/`MISMATCH`/`OFFLINE`; error engine tidak dibedakan | **Masih ada** |
| F-9 | `core/server.py` feed startup + `StartPredictiveEngine.py` | Feed `auto` memilih `mt5` saat start; jika MT5 belum siap → `fixture` dan tetap begitu sampai restart | **Masih ada** |
| F-10 | `StartPredictiveEngine.py:199` | `webbrowser.open("http://127.0.0.1:8089/")`; tidak ada deteksi apakah folder adalah git checkout | **Masih ada** |
| F-11 | `bd6664f` (sudah di-push) | Fix `MT5Feed.connect()` untuk paket `MetaTrader5` resmi yang tidak punya `is_connected()`; test regresi di `tests/test_data_layer.py` | **Sudah diperbaiki** |
| F-12 | `core/signal_engine.py:258-259`, `core/server.py:344-350` | `chart_symbol_match`/`chart_timeframe_match` dan HTTP 409 `SYMBOL_MISMATCH` | **Masih ada** (akan diganti `SYNCING` saat transisi) |

### 2.3 Peta jalur kegagalan (failure path map)

#### Jalur A — `ValueError` truth value array (feed MT5 mati)

```text
Engine loop (feed=mt5)
  └─ MT5Feed.get_bars(symbol, timeframe, limit)          core/mt5_feed.py:311
       ├─ fn = copy_rates_from_pos(...)                   (paket MetaTrader5 → numpy.ndarray)
       ├─ raw = fn(broker_symbol, tf_const, start_pos, count)
       └─ if not raw: break                               core/mt5_feed.py:336
            └─ bool(ndarray) dengan >1 elemen
                 └─ ValueError: The truth value of an array ...
                      └─ ditangkap engine → event WARN "data.warning"
                           └─ siklus komputasi dibatalkan, tidak ada sinyal baru
```

Dampak: engine tidak pernah memproses bar yang benar-benar datang dari MT5. EA tetap terlihat `ONLINE` karena HTTP backend hidup, memberi kesan seolah-olah semuanya berjalan.

#### Jalur B — `OSError Errno 22` nama file arsip ilegal di Windows

```text
Engine compute_once()
  ├─ validate_document("signal", signal_doc)             core/signal_engine.py:1537
  └─ self.storage.write_signal(signal_doc)               core/signal_engine.py:1538
       └─ Storage.write_signal(doc)                      core/storage.py:94
            ├─ signal_id = "XAUUSD-M5-2026-12-22T10:45:00Z-7e49c6a7"  (mengandung ':')
            ├─ archive_path = .../archive/XAUUSD/M5/2026/12/22/{signal_id}.json
            ├─ atomic_write_text(latest_path, text)      (berhasil)
            ├─ atomic_write_text(archive_path, text)     core/storage.py:116
            │    ├─ tmp = .{name}.{pid}.{hex}.tmp (nama tmp juga mengandung ':')
            │    └─ open(tmp, "w") / os.replace(tmp, archive_path)
            │         └─ Windows: OSError [Errno 22] Invalid argument
            └─ exception naik ke FastAPI → HTTP 500 "Unhandled server error"
  ├─ [TIDAK DIEKSEKUSI] self._last_signal = ...          core/signal_engine.py:1553
  ├─ [TIDAK DIEKSEKUSI] bus.publish("signal.published")
  └─ [TIDAK DIEKSEKUSI] forward_report()
```

Dampak lanjutan:
- WebUI Recompute → HTTP 500.
- `GET /api/v1/signal` bisa mengembalikan sinyal lama (dari memori) atau 404; EA tidak pernah melihat sinyal baru.
- `signals.jsonl` dan indeks idempotency tidak ter-update.
- Bahkan kalau Jalur A diperbaiki, Jalur B langsung mengambil alih sebagai kegagalan berikutnya. Inilah kenapa perbaikan harus dilakukan berurutan (Fase 0).

#### Jalur C — Status EA menyesatkan (ONLINE vs engine error)

```text
EA PeSendHeartbeat()                     Predictive_Engine_Connector.mq5:225
  └─ POST /api/v1/ea/heartbeat → 200
       └─ g_engineStatus = "ONLINE"
            └─ padahal engine bisa gagal di get_bars/write_signal/qc
                 └─ HUD menampilkan ONLINE, user mengira sistem sehat
```

#### Jalur D — Feed terjebak `fixture`

```text
StartPredictiveEngine.py (feed=auto)
  ├─ coba MetaTrader5.initialize() saat startup
  │    └─ MT5 belum terbuka → gagal
  ├─ fallback FixtureFeed (0 bars)
  └─ tidak ada percobaan reconnect otomatis setelah itu
       └─ user harus restart manual atau restart via WebUI agar feed=mt5
```

#### Jalur E — Mismatch chart/timeframe (409) tanpa jalur sinkronisasi

```text
WebUI ubah settings symbol/timeframe (mis. XAUUSD M15)
  └─ engine konteks aktif = XAUUSD/M15
EA di chart XAUUSD H1
  └─ GET /api/v1/signal?symbol=XAUUSD&timeframe=H1
       └─ 409 SYMBOL_MISMATCH (core/server.py:344-350)
            └─ EA: g_engineStatus = "MISMATCH" permanen
               (tidak ada perintah untuk ChartSetSymbolPeriod / sinkronisasi balik)
```

#### Jalur F — Tidak ada jalur perintah trading

```text
WebUI (tidak ada tombol BUY/SELL/CLOSE ALL di kontrak API saat ini)
  └─ tetapi kalaupun ada, backend tidak punya:
       - tabel perintah + idempotency (SQLite belum ada untuk commands)
       - endpoint POST /api/v1/trade/commands
       - kanal push ke EA
       - eksekutor OrderSend/CTrade di EA (EA v0 read-only)
       - event SSE hasil eksekusi ke WebUI
```

#### Jalur G — Noise shutdown/restart SSE

```text
User klik Restart di WebUI / engine shutdown
  ├─ app.state.sse_stop.set()                     core/server.py:525
  ├─ koneksi SSE/keep-alive dari browser & uvicorn ditutup bersamaan
  └─ uvicorn menulis "Invalid HTTP request received" / LocalProtocolError
       └─ bukan kehilangan data, tetapi mengotori log dan membingungkan user
```

#### Jalur H — Folder ekstrak ZIP vs git checkout

```text
Path log: ...\PREDICTIVE-ENGINE-QT-main (14)\PREDICTIVE-ENGINE-QT\
  └─ user menduga menjalankan versi terbaru
  └─ git pull dilakukan di folder lain → tidak ada efek
  └─ tidak ada peringatan saat startup bahwa folder bukan git checkout
```

---

## 3. Prinsip & Keputusan Desain

1. **Perbaikan berurutan, bukan tambal sulam.** Fase 0 menutup kedua bug fatal dan memecah transaksi penulisan sinyal agar kegagalan non-kritis tidak mematikan siklus.
2. **Kompatibilitas mundur.** Semua endpoint EA lama (`/api/v1/ea/handshake`, `/heartbeat`, `/snapshot`, `/signal-ack`, `/config`) dan endpoint WebUI tetap ada. Fitur baru bersifat aditif.
3. **EA sebagai satu-satunya pemilik eksekusi order.** Backend menjadi broker perintah yang idempoten; hanya EA di terminal MT5 yang memanggil `OrderSend`/`CTrade`, sehingga guard, magic number, dan state chart ada di satu tempat.
4. **Kanal kontrol dua arah.**
   - Utamanya: **TCP socket native MQL5** (`SocketCreate`, `SocketConnect`, `SocketSend`, `SocketReceive`, `SocketClose`) ke server baris-JSON di `127.0.0.1:8090` di samping FastAPI (`:8089`). Tidak memerlukan DLL.
   - Fallback opsional: **DLL `ws2_32.dll`** untuk terminal lama yang belum mendukung socket native, diaktifkan lewat input flag. Ini mengadopsi konsep "Allow DLL imports" yang user setujui, tetapi **tidak** menyalin semua trik project lama (tidak ada akses clipboard `user32` / memory `kernel32`, tidak ada injeksi lintas proses). DLL hanya dipakai bila benar-benar diperlukan.
5. **Keamanan & kejelasan.** Semua perintah trading:
   - default `trading.enabled = false` (harus diaktifkan sadar oleh user);
   - batas lot maksimum, guard spread, hanya simbol aktif, konfirmasi untuk CLOSE ALL;
   - berjalan di akun demo dulu sebelum live;
   - punya idempotency key dan masa berlaku (expiry) agar perintah basi tidak dieksekusi.
6. **Fleksibilitas untuk user.** Auto-reconnect feed MT5 tanpa restart, auto-sync symbol/timeframe dua arah, status engine terlihat di HUD EA dan WebUI, deteksi folder non-git, dan pengaturan yang bisa diubah dari WebUI.
7. **Tidak menyentuh area di luar cakupan.** WebUI tetap desktop-only; tidak ada work responsive HP.

---

## 4. Rencana Implementasi per Fase

### Fase 0 — Hotfix Bug Fatal & Stabilitas Penulisan Sinyal (murni Python, bisa diverifikasi penuh di cloud)

**Tujuan:** engine kembali memproses bar MT5 dan selalu berhasil menerbitkan sinyal walaupun arsip bermasalah.

**Perubahan:**

1. **`core/mt5_feed.py:336`**
   - Ganti `if not raw: break` → `if raw is None or len(raw) == 0: break`.
   - Audit seluruh pemakaian truthiness pada nilai numpy/array lain di `core/mt5_feed.py`.
   - Regresi test di `tests/test_data_layer.py`: client palsu mengembalikan objek array-like yang `__bool__`-nya melempar `ValueError` (atau numpy array 2+ elemen); `get_bars()` harus mengembalikan bar, bukan melempar.

2. **`core/storage.py` — sanitasi nama file**
   - Tambah fungsi `_safe_path_component(value: str) -> str` yang mengganti karakter terlarang Windows `< > : " / \ | ? *`, karakter kontrol, dan men-trim titik/spasi di ujung; fallback hash bila kosong.
   - `archive_path` memakai komponen aman (mis. `2026-12-22T10-45-00Z` / `signal_id` yang disanitasi), **tanpa mengubah** `doc["id"]` publik pada JSON.
   - Batas panjang path Windows diperhitungkan (cek panjang total / komponen ≤ 255).
   - Regresi test: setiap komponen path arsip legal di Windows (tidak mengandung `<>:"/\|?*`, tidak berakhir titik/spasi), `id` di JSON tetap mengandung timestamp asli, dan penulisan di direktori normal berhasil.

3. **`core/storage.py` + `core/signal_engine.py` — pecah transaksi penulisan sinyal**
   - Urutan kritis: sanitasi path → tulis `latest` → append `signals.jsonl` → index idempotency.
   - Tulis `archive` dijadikan **best-effort**: bila gagal, jangan melempar keluar; catat event `WARN` `signal.archive_failed` (dengan `signal_id`, error) dan kembalikan hasil dengan `archive_path: None`/status gagal.
   - `write_signal()` mengembalikan metadata yang menandai `archive_written: bool`.
   - Di `signal_engine.py`: setelah penulisan kritis sukses, **selalu** update `_last_signal`, publish `signal.published`, dan jalankan `forward_report()`; kegagalan arsip hanya memicu warning.
   - Regresi test di `tests/test_engine.py` (atau `tests/test_api.py`): simulasikan `atomic_write_text`/filesystem failure khusus untuk path archive; pastikan `compute_once()` tetap sukses, `GET /api/v1/signal` mengembalikan sinyal baru, `signals.jsonl` bertambah, dan event warning tercatat.

4. **Shutdown/restart SSE bersih (prioritas rendah di fase ini)**
   - Saat `sse_stop` diset, generator SSE segera keluar dan mengirim event penutup ringan; tambahkan header/penanganan agar uvicorn tidak mencoba menulis respons 400 ke koneksi yang sudah ditutup.
   - Kalau noise tetap muncul dari sisi uvicorn, dokumentasikan sebagai noise yang diketahui dan tambahkan filter log yang jelas.

5. **Peringatan folder non-git**
   - Saat startup, jika folder kerja tidak memiliki `.git`, catat `WARN` satu kali: "Folder ini bukan checkout git; update `git pull` di folder lain tidak berpengaruh."

**Kriteria selesai Fase 0:**
- Semua test suite lulus (`pytest`).
- Test regresi F-1, F-2, F-3 gagal di kode lama dan lulus di kode baru (dibuktikan saat implementasi).
- Simulasi manual di cloud dengan feed fixture memastikan sinyal tertulis dan bisa dibaca ulang.
- Simulasi path Windows (unit test sanitasi) memastikan tidak ada karakter ilegal.

**Risiko:** rendah; perubahan terlokalisasi di storage, mt5_feed, dan alur publish.

---

### Fase 1 — Kanal Kontrol EA (HTTP command queue + TCP socket native + status engine)

**Tujuan:** EA dan backend bisa saling mengirim pesan secara langsung (push dua arah), dengan fallback HTTP polling agar tetap kompatibel.

**Perubahan backend:**

1. **Model data perintah (SQLite `data/db/commands.sqlite`)**
   - Tabel `commands`: `id` (UUID), `type` (`open_market`, `close_position`, `close_all`, `modify_sl_tp`, `sync_context`, `recompute`), `symbol`, `side`, `volume`, `sl`, `tp`, `params_json`, `idempotency_key` (unik), `status` (`pending` → `delivered` → `executed` / `failed` / `expired` / `rejected`), `attempts`, `created_utc`, `delivered_utc`, `expires_utc`, `result_json`, `retcode`, `ticket`, `fill_price`, `error`.
   - Transaksi tulis sinkron; query daftar memakai `limit`/`offset` dengan batas server.

2. **HTTP API baru**
   - `POST /api/v1/ea/commands/next` (EA polling fallback): EA mengirim `{ea_id, symbol, timeframe, since_utc}` → backend mengembalikan perintah `pending` tertua yang belum expired untuk EA tersebut dan menandainya `delivered`; 204 bila kosong.
   - `POST /api/v1/ea/commands/{command_id}/result`: EA mengirim `{status, retcode, ticket, fill_price, error, executed_utc}`; backend memperbarui baris dan mem-publish SSE `trade.result`.
   - `POST /api/v1/trade/commands`: WebUI mengirim perintah dengan header `Idempotency-Key`; backend menyimpan sekali, mengembalikan `202 Accepted` dengan `{command_id, status}`; replay dengan key sama mengembalikan `200 OK` dengan perintah yang sama (tanpa duplikasi).
   - `GET /api/v1/trade/commands?limit=&offset=&status=`: daftar perintah.
   - `GET /api/v1/trade/commands/{command_id}`: detail status.
   - Penolakan: `403 TRADING_DISABLED` bila `trading.enabled=false`, `422` untuk validasi, `409` untuk konflik state yang relevan.

3. **Status engine di respons EA**
   - Perluas `POST /api/v1/ea/heartbeat` dan `GET /api/v1/signal` (atau respons handshake) dengan blok:
     ```json
     "engine": {"status": "OK|DEGRADED|ERROR", "status_reasons": ["..."], "feed": "mt5|fixture", "last_cycle_utc": "...", "last_error": null}
     ```
   - Handshake response ditambah `context`, `engine`, dan `socket` block (tanpa mengubah field lama).

4. **Server TCP socket baris-JSON (`127.0.0.1:8090`)**
   - Modul baru `core/ea_socket.py` memakai `asyncio.start_server`.
   - Protokol: satu baris JSON per pesan (`\n` sebagai delimiter), autentikasi memakai `session_token` yang dikembalikan handshake; pesan pertama harus `auth`.
   - Pesan server → EA: `command`, `signal`, `context`, `engine_status`, `ping`.
   - Pesan EA → server: `auth`, `hello`, `ack`, `result`, `context`, `pong`.
   - Koneksi putus → EA reconnect dengan backoff eksponensial (1s → 2s → 4s → maks 10s); status socket terlihat di endpoint status.
   - Jika socket tidak tersedia, EA tetap memakai polling HTTP 2 detik (fallback).

**Perubahan EA MQL5:**

1. Tambah modul `PES_EA_Connector/MQL5_resources/PES_Socket.mqh`:
   - `PeSocketConnect()`, `PeSocketSendLine()`, `PeSocketRecvLine()` memakai `SocketCreate/SocketConnect/SocketSend/SocketReceive/SocketClose` native MQL5.
   - Parsing baris JSON dengan `PES_Json.mqh` yang sudah ada.
2. Tambah input:
   - `InpUseSocket = true` (default), `InpSocketPort = 8090`,
   - `InpUseDllSocketFallback = false` (opsional; memakai `ws2_32.dll` hanya jika diminta),
   - tetap mempertahankan input lama.
3. Siklus di `OnTimer()`:
   - jika socket aktif dan tersambung: kirim `ping`/terima pesan tanpa menunggu poll;
   - jika socket gagal: fallback ke heartbeat/poll HTTP yang sekarang;
   - perintah trading (Fase 3) diproses dari pesan `command` atau dari `commands/next`.
4. HUD menampilkan status baru, mis. `ENGINE: ONLINE / ENGINE ERROR / SYNCING / OFFLINE`, plus sumber koneksi (`socket`/`http`).
5. Idempotensi di sisi EA: simpan daftar `command_id` yang sudah diproses di GlobalVariable/file persisten; tolak perintah dengan id yang sudah pernah dieksekusi.

**Pengujian:**
- Integration test Python dengan klien EA palsu (fake HTTP + fake socket) di `tests/test_ea_control.py` (file test baru hanya bila disetujui; alternatif: tambahkan ke `tests/test_api.py`).
- Test socket nyata di localhost: server start di port acak, klien mengirim `auth`, server mengirim `command`, klien mengirim `result`, status baris berubah.
- Test idempotency: pengiriman ulang perintah dengan key sama tidak membuat baris kedua.
- Test expiry: perintah pending melewati `expires_utc` → status `expired`.
- Kompilasi MQL5 dan uji koneksi socket dilakukan di PC Windows.

**Kriteria selesai Fase 1:**
- Endpoint lama tetap lulus test lama.
- Perintah tersimpan idempoten dan statusnya bisa dilacak.
- Socket server lulus test loopback; EA bisa tersambung (diverifikasi user di Windows).
- HUD bisa membedakan engine error dari EA offline.

**Risiko:** menengah; perubahan menyentuh kode EA MQL5 dan server FastAPI. Mitigasi: endpoint lama tidak dihapus, flag socket bisa dimatikan.

---

### Fase 2 — Sinkronisasi Konteks Dua Arah (symbol/timeframe)

**Tujuan:** WebUI, backend, dan chart MT5 selalu memakai konteks yang sama, tanpa `409 MISMATCH` permanen.

**Model konteks:**
```json
{
  "symbol": "XAUUSD",
  "broker_symbol": "XAUUSD",
  "timeframe": "H1",
  "context_rev": 7,
  "updated_by": "webui|ea",
  "updated_utc": "2026-12-22T10:50:00Z"
}
```
- `context_rev` naik setiap perubahan diterima.
- Tersimpan di settings/state; disertakan di handshake response dan event SSE `context.changed`.

**Perubahan backend:**
1. `POST /api/v1/ea/context` (baru): EA mengirim `{symbol, timeframe, context_rev, observed_at}`.
   - Backend menerima jika `context_rev` lebih baru atau jika perubahan berasal dari chart (origin `ea`) dan bukan echo dari push backend dalam jendela debounce (mis. 2 detik).
   - Jika diterima: update settings aktif, naikkan `context_rev`, publish SSE `context.changed`, dan picu recompute bila perlu.
2. Saat WebUI mengubah symbol/timeframe:
   - simpan settings, naikkan `context_rev`, kirim `sync_context` ke EA melalui kanal socket/antrean.
   - UI menampilkan status `SYNCING` selama transisi (bukan error).
3. `GET /api/v1/status` dan SSE menyertakan `context`.
4. `409 SYMBOL_MISMATCH` hanya berlaku sesaat selama transisi; setelah konteks match, kembali normal.

**Perubahan EA:**
1. Saat `OnInit()`/perubahan chart, EA mengirim `context` (dengan `context_rev` terakhir yang diketahui, disimpan di GlobalVariable/file agar selamat saat chart reinit).
2. Saat menerima pesan `context` dari backend:
   - jika `broker_symbol` berbeda dari `_Symbol`, cari simbol broker yang cocok (backend mengirim `broker_symbol` hasil `resolve_symbol`), panggil `SymbolSelect`, lalu `ChartSetSymbolPeriod(0, broker_symbol, timeframe_enum)`.
   - set flag "perubahan berasal dari engine" dan `context_rev` yang diproses agar tidak memantul balik (anti ping-pong).
3. HUD menampilkan konteks aktif dan status `SYNCING` saat transisi.

**Pengujian:**
- Test perubahan dari WebUI: settings berubah, `context_rev` naik, perintah `sync_context` antre, SSE `context.changed` terkirim.
- Test perubahan dari EA: `POST /api/v1/ea/context` memperbarui settings, event terkirim, echo dalam jendela debounce diabaikan.
- Test anti ping-pong: dua perubahan beruntun menghasilkan `context_rev` monoton dan tidak loop.
- Di Windows: uji ganti timeframe dari WebUI → chart MT5 ikut pindah; uji ganti timeframe di MT5 → WebUI ikut berubah.

**Kriteria selesai Fase 2:** tidak ada mismatch permanen; perubahan dua arah tercermin di ketiga komponen.

**Risiko:** menengah–tinggi karena ada risiko loop; mitigasi: revision + origin + debounce + test.

---

### Fase 3 — Eksekusi Trading dari WebUI (BUY / SELL / CLOSE ALL)

**Tujuan:** tombol aksi di WebUI benar-benar dieksekusi oleh EA di MT5, dengan pengaman dan jejak audit.

**Perubahan backend:**
1. Skema commands (sudah ada dari Fase 1) dipakai untuk tipe `open_market`, `close_position`, `close_all`, `modify_sl_tp`.
2. Validasi:
   - `trading.enabled` harus `true` (default `false`);
   - `symbol` harus sama dengan konteks aktif;
   - `volume` ≤ `max_lot` dan kelipatan `volume_step` broker;
   - `sl`/`tp` wajar (opsional);
   - spread ≤ batas (jika tersedia data);
   - `close_all` wajib disertai konfirmasi eksplisit di body (mis. `confirm: true`).
3. Alur status dan SSE:
   - `202` saat diterima → EA mengeksekusi → `POST .../result` → update baris → SSE `trade.result` → WebUI menampilkan hasil.
   - Jika EA offline melewati `expires_utc` (default 10–15 detik) → `expired`; EA menolak perintah basi.
4. Penanganan kegagalan broker (`retcode` tidak sukses) → status `failed`, alasan tersimpan, event warning.

**Perubahan EA:**
1. Tambah modul `PES_EA_Connector/MQL5_resources/PES_Trade.mqh` dengan `CTrade` (`#include <Trade\Trade.mqh>`):
   - `open_market`: cek `TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)`, cek symbol aktif, cek idempotency, kirim `OrderSend`/`CTrade::Buy/Sell` dengan SL/TP dan magic number tetap;
   - `close_position`: tutup berdasarkan ticket atau posisi simbol aktif;
   - `close_all`: tutup semua posisi yang dikelola EA (magic number) — atau semua posisi simbol sesuai keputusan user;
   - `modify_sl_tp`: ubah SL/TP posisi.
2. Simpan `command_id` yang sudah dieksekusi (GlobalVariable + file `PES_state.txt`), sehingga reconnect/restart tidak mengeksekusi ulang.
3. HUD menampilkan hasil eksekusi terakhir dan error trading.

**Perubahan WebUI:**
1. Panel Trading (desktop-only, sesuai gaya UI saat ini): tombol BUY, SELL, CLOSE ALL, input lot (terisi dari saran risk engine), dialog konfirmasi, panel status perintah terakhir.
2. Tombol trading hanya aktif bila `trading.enabled=true`, EA online, dan konteks sinkron.
3. Tampilkan status real-time dari SSE `trade.result`.

**Pengujian:**
- Backend: test validasi (403 saat disabled, 422 lot/spread, 409 konteks), test idempotency, test expiry, test SSE hasil.
- Fake EA: menerima perintah, mengembalikan result, status dan event benar.
- Windows (demo): BUY/SELL/CLOSE ALL dieksekusi di MT5 demo; verifikasi tidak ada double execution saat reconnect.
- Tidak ada test otomatis yang menembak akun live.

**Kriteria selesai Fase 3:** perintah dari WebUI dieksekusi sekali di MT5 demo, statusnya terlihat di WebUI, dan semua guard bekerja.

**Risiko:** tinggi (uang nyata). Mitigasi: default off, demo dulu, magic number, idempotency, expiry, konfirmasi CLOSE ALL.

---

### Fase 4 — Polish, Fleksibilitas & Operasional User

**Tujuan:** mengurangi langkah manual dan membuat kegagalan lebih mudah dipahami.

**Perubahan:**
1. **Auto-reconnect feed MT5:** loop engine mencoba `MetaTrader5.initialize()` secara berkala ketika memakai feed `fixture` karena MT5 belum siap; saat berhasil, berganti ke feed MT5 secara otomatis (dengan event `feed.switched`) tanpa restart server. Bisa dimatikan lewat settings `market_data.auto_reconnect_mt5`.
2. **Health & diagnostik:**
   - endpoint `GET /api/v1/health` / status memuat `feed`, `mt5_connected`, `ea_online`, `ea_engine_status`, `socket_clients`, `last_cycle`, `last_error`;
   - panel diagnostik di WebUI (desktop) yang menampilkan daftar penyebab jika engine tidak sehat (mis. MT5 belum dibuka, EA belum attach, chart mismatch, trading disabled).
3. **Perbaikan shutdown/restart SSE** (kalau belum tuntas di Fase 0) dan pembersihan log noise.
4. **Peringatan folder non-git** + saran perintah update yang benar.
5. **Settings yang fleksibel:**
   - `trading.enabled`, `trading.max_lot`, `trading.command_ttl_seconds`, `ea.use_socket`, `ea.socket_port`, `market_data.auto_reconnect_mt5`;
   - semua dapat diubah dari WebUI (dengan validasi) dan tetap tersimpan di `config/settings.yaml`/local override.
6. **Dokumentasi:**
   - perbarui `docs/MANUAL_TEST_WINDOWS.md` dengan langkah uji Fase 0–4;
   - perbarui `README.md` singkat untuk fitur baru.
7. **Kualitas kode:** request id di log terstruktur, pesan error konsisten `{error:{code,message,fields}}`.

**Kriteria selesai Fase 4:**
- Engine berpindah dari fixture ke MT5 tanpa restart saat MT5 baru dibuka (diuji di Windows).
- WebUI menampilkan diagnostik yang jelas.
- Semua konfigurasi baru terdokumentasi dan tervalidasi.

**Risiko:** rendah–menengah.

---

## 5. Spesifikasi Kontrak API Ringkas

Semua error tetap memakai bentuk:

```json
{"error": {"code": "TRADING_DISABLED", "message": "...", "fields": {}}}
```

### Endpoint baru/berubah

| Method | Path | Tujuan | Status |
|--------|------|--------|--------|
| POST | `/api/v1/trade/commands` | Buat perintah trading (Idempotency-Key) | 202 / 200 replay / 403 / 409 / 422 |
| GET | `/api/v1/trade/commands` | Daftar perintah (`limit`, `offset`, `status`) | 200 |
| GET | `/api/v1/trade/commands/{id}` | Detail perintah | 200 / 404 |
| POST | `/api/v1/ea/commands/next` | EA mengambil perintah tertua | 200 / 204 |
| POST | `/api/v1/ea/commands/{id}/result` | EA melaporkan hasil eksekusi | 200 / 404 / 409 |
| POST | `/api/v1/ea/context` | EA melaporkan konteks chart | 200 / 409 (debounce ditolak) |
| POST | `/api/v1/ea/handshake` | + blok `context`, `engine`, `socket`, `session_token` | 200 |
| POST | `/api/v1/ea/heartbeat` | + blok `engine` | 200 |
| GET | `/api/v1/signal` | + blok `engine` (opsional) | 200 / 404 / 409 |
| GET | `/events` (SSE) | + event `context.changed`, `trade.result`, `feed.switched` | streaming |

### Event SSE baru

- `context.changed` — `{context_rev, symbol, timeframe, updated_by}`
- `trade.result` — `{command_id, type, status, retcode, ticket, fill_price, error}`
- `feed.switched` — `{from, to, reason}`
- `signal.archive_failed` — warning best-effort arsip

### Protokol socket (baris JSON, `\n`)

```text
EA -> server:  {"type":"auth","token":"<session_token>","ea_version":"1.0.0","symbol":"XAUUSD","timeframe":"H1"}
server -> EA:  {"type":"auth_ok","ea_id":"...","context":{...},"engine":{...}}
EA -> server:  {"type":"hello",...}
server -> EA:  {"type":"command","id":"...","cmd":"open_market","symbol":"XAUUSD","side":"buy","volume":0.10,"sl":null,"tp":null,"expires_utc":"..."}
EA -> server:  {"type":"result","id":"...","status":"executed","retcode":10009,"ticket":123456,"fill_price":2650.12}
server -> EA:  {"type":"ping"}  /  EA -> server: {"type":"pong"}
EA -> server:  {"type":"context","symbol":"XAUUSD","timeframe":"H1","context_rev":7}
```

---

## 6. Matriks Pengujian & Verifikasi

| Area | Test otomatis (cloud) | Verifikasi manual (Windows/MT5) |
|------|------------------------|---------------------------------|
| F-1 numpy truthiness | `tests/test_data_layer.py` (baru) | feed MT5 ambil bar tanpa error log |
| F-2 sanitasi path arsip | `tests/test_data_layer.py` atau `tests/test_engine.py` | sinyal baru muncul di `data/signals/archive` |
| F-3 write_signal terpisah | test simulasi kegagalan arsip | recompute WebUI mengembalikan sinyal |
| SSE shutdown | test restart/shutdown ringan | log bersih saat restart |
| Command store + idempotency | test API + fake EA | perintah dieksekusi satu kali |
| Socket server | test loopback lokal | EA tersambung `socket` di HUD |
| Sinkronisasi konteks | test revision/debounce/echo | ganti timeframe dua arah |
| Trading | test validasi & guard | BUY/SELL/CLOSE ALL di akun demo |
| Feed auto-reconnect | test unit deteksi ulang | buka MT5 setelah server start |
| WebUI | `node --check webui/app.js` + cek browser desktop 2560/1280 | tampilan panel baru |

Semua test suite dijalankan dengan `.venv/bin/python -m pytest -q` pada akhir setiap fase.

---

## 7. Rencana Kerja & Urutan Eksekusi

1. **Fase 0** — perbaiki `mt5_feed.py`, `storage.py`, `signal_engine.py`, tambahkan regression test, perbaiki noise SSE, peringatan folder non-git. Commit + push.
2. **Fase 1** — SQLite commands, endpoint perintah, status engine di respons EA, server socket, modul socket MQL5, HUD status. Commit + push.
3. **Fase 2** — model konteks, endpoint context, anti ping-pong, `ChartSetSymbolPeriod`, UI `SYNCING`. Commit + push.
4. **Fase 3** — `PES_Trade.mqh` dengan `CTrade`, guard trading, panel trading WebUI, SSE `trade.result`. Commit + push.
5. **Fase 4** — auto-reconnect feed, diagnostik, settings fleksibel, dokumentasi. Commit + push.

Setiap fase:
- menjalankan seluruh test suite sebelum dan sesudah perubahan;
- memastikan endpoint lama tetap kompatibel;
- memberi catatan "apa yang perlu diuji di Windows" karena kompilasi MQL5 dan eksekusi live tidak bisa dijalankan di cloud.

---

## 8. Keputusan yang Membutuhkan Konfirmasi User (Sebelum Implementasi)

Dokumen ini adalah **scope planning**. Saat user menyetujui isinya, implementasi boleh langsung dimulai dengan asumsi berikut (semuanya dapat diubah sebelum atau saat implementasi):

1. **Cakupan eksekusi trading** — EA mengeksekusi pada simbol aktif saja, dengan magic number tetap, dan `CLOSE ALL` menutup posisi yang dikelola EA (atau seluruh posisi simbol). *Asumsi default:* tutup posisi yang dikelola EA (magic number), bukan posisi manual user.
2. **Default socket** — TCP socket native MQL5 aktif secara default; fallback `ws2_32.dll` opsional lewat input `InpUseDllSocketFallback=false`. *Asumsi default:* socket native dulu; DLL hanya jika terminal lama tidak mendukung.
3. **Default trading** — `trading.enabled=false` sampai diaktifkan di WebUI; pengujian wajib di akun demo. *Asumsi default:* off, demo dulu.
4. **Port socket** — `127.0.0.1:8090` (di luar 8089). *Asumsi default:* 8090.
5. **File test baru** — test untuk kanal kontrol/trading akan ditambahkan ke file test yang sudah ada (mis. `tests/test_api.py`, `tests/test_engine.py`, `tests/test_data_layer.py`) kecuali user setuju membuat file test baru.
6. **Kompatibilitas data lama** — sinyal lama di `data/signals` tidak dimigrasi; perbaikan nama file berlaku untuk sinyal baru.

---

## 9. Lampiran — Referensi Kode

| File | Baris | Peran dalam analisis |
|------|-------|----------------------|
| `core/mt5_feed.py` | 77-121 | `connect()`/`is_connected()` (perbaikan `bd6664f`) |
| `core/mt5_feed.py` | 311-348 | `get_bars()`; bug `if not raw:` di baris 336 |
| `core/storage.py` | 45-70 | _index signal & inisialisasi |
| `core/storage.py` | 94-128 | `write_signal()`; path arsip ilegal di sekitar baris 100-117 |
| `core/config.py` | 53-70 | `atomic_write_text()` |
| `core/signal_engine.py` | 236-276 | handshake/heartbeat EA & flag chart match |
| `core/signal_engine.py` | 1537-1560 | urutan validasi → write_signal → update memori/event |
| `core/server.py` | 334-360 | `GET /api/v1/signal` dan `409 SYMBOL_MISMATCH` |
| `core/server.py` | 491-533 | shutdown/restart & `sse_stop` |
| `core/server.py` | 582-620 | SSE `/events` |
| `core/server.py` | 623-675 | endpoint EA (handshake/heartbeat/snapshot/ack/config) |
| `PES_EA_Connector/Predictive_Engine_Connector.mq5` | 166-213 | `PeMarkOffline`, handshake |
| `PES_EA_Connector/Predictive_Engine_Connector.mq5` | 225-280 | heartbeat & status `ONLINE`/`MISMATCH` |
| `PES_EA_Connector/Predictive_Engine_Connector.mq5` | 364-460 | `PePollSignal()` dan handling 200/409/404 |
| `PES_EA_Connector/Predictive_Engine_Connector.mq5` | 604-645 | `OnTimer()` — seluruh trafik EA |
| `PES_EA_Connector/MQL5_resources/PES_Hud.mqh` | — | tampilan status HUD |
| `StartPredictiveEngine.py` | 199 | auto-open browser |
| `webui/app.js` | 2334-2341 | EventSource SSE |
| `webui/app.js` | 2893-2894 | polling status 5 detik |
| `webui/styles.css` | 75, 125 | `--w-min: 2400px` (desktop-only) |

### Catatan forensic tambahan

- Path log `...\PREDICTIVE-ENGINE-QT-main (14)\...` menunjukkan engine dijalankan dari folder hasil ekstrak ZIP, bukan dari checkout git. Perbaikan harus diuji dari folder yang benar.
- Urutan kejadian di log (10:47 feed=mt5 → 10:48 error array lalu error Errno 22 → 10:50 feed=fixture) konsisten dengan hipotesis: setelah dua kegagalan di atas, engine di-restart dan jatuh ke feed fixture karena MT5 tidak terdeteksi sebagai feed aktif.
- `Parser/handshake` berulang di log (10:47, 10:50, 10:51) adalah perilaku normal EA yang mencoba menyambung ulang setelah engine restart, bukan penyebab bug.
