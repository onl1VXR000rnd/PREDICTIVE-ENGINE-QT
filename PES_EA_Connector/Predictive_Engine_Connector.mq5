//+------------------------------------------------------------------+
//| Predictive_Engine_Connector.mq5                                  |
//| PREDICTIVE ENGINE - EA Connector v0 (sinyal saja, tanpa trading) |
//|                                                                  |
//| EA ini TIDAK membuka, menutup, atau memodifikasi order.          |
//| Tugasnya hanya:                                                  |
//|   1. Handshake + heartbeat + snapshot ke engine lokal.           |
//|   2. Polling sinyal (GET /api/v1/signal), tangani 409/404.       |
//|   3. Kirim ACK sinyal yang ditampilkan.                          |
//|   4. HUD di chart, panah sinyal, alert, dan log teks lokal.      |
//|                                                                  |
//| LANGKAH PASANG (sekali saja):                                    |
//|   Tools > Options > Expert Advisors > Allow WebRequest for      |
//|   listed URL, tambahkan: http://127.0.0.1:8000                   |
//|   Lalu compile dan attach ke chart XAUUSD M15.                   |
//|                                                                  |
//| File resource ada di MQL5_resources/ dan di-include relatif.     |
//| Pustaka standar MQL5 saja (tanpa DLL, tanpa #import).            |
//+------------------------------------------------------------------+
#property copyright "PREDICTIVE ENGINE"
#property link      ""
#property version   "1.10"
#property description "PREDICTIVE ENGINE EA Connector v1.1 - signal display + control channel, never trades."
#property strict

//--- Input EA (sebelum include: dipakai oleh PES_Socket.mqh)
input string InpEngineUrl             = "http://127.0.0.1:8089"; // Base URL engine (daftarkan di WebRequest whitelist)
input int    InpHeartbeatSeconds      = 5;                        // Interval heartbeat (detik)
input int    InpPollSeconds           = 2;                        // Interval polling sinyal (detik)
input int    InpSnapshotSeconds       = 60;                       // Interval snapshot berkala (detik)
input bool   InpUseControlSocket      = true;                     // Kanal kontrol TCP native (127.0.0.1:18089)
input int    InpControlSocketPort     = 18089;                    // Port kanal kontrol (sama dgn settings ea.socket_port, != 8089)
input bool   InpShowHud               = true;                     // Tampilkan HUD di chart
input int    InpHudCorner             = 0;                        // Pojok HUD: 0=kiri-atas, 1=kiri-bawah, 2=kanan-atas, 3=kanan-bawah
input bool   InpAlertOnSignal         = true;                     // Popup Alert() untuk sinyal BUY/SELL baru
input bool   InpPushNotification      = false;                    // SendNotification() ke mobile (butuh MetaQuotes ID)
input bool   InpDrawArrows            = true;                     // Gambar panah untuk sinyal BUY/SELL
input int    InpLogLevel              = 1;                        // Log level: 0=error, 1=info, 2=debug

#include "MQL5_resources/PES_Json.mqh"
#include "MQL5_resources/PES_Http.mqh"
#include "MQL5_resources/PES_Snapshot.mqh"
#include "MQL5_resources/PES_Socket.mqh"
#include "MQL5_resources/PES_Hud.mqh"

//--- State koneksi & sinyal terakhir
bool     g_handshakeOk        = false;
string   g_engineStatus       = "OFFLINE";
string   g_engineHealth       = "";        // OK | DEGRADED | ERROR (dari blok engine)
string   g_engineFeed         = "";        // mt5 | fixture
string   g_engineReasons      = "";        // status_reasons digabung "; "
string   g_lastError          = "";
int      g_contextRev         = 0;         // context_rev terakhir dari engine (anti ping-pong)
string   g_lastCtxSymbol      = "";
string   g_lastCtxTf          = "";
int      g_gmtOffsetMinutes   = 0;
uint     g_tickHandshake      = 0;
uint     g_tickHeartbeat      = 0;
uint     g_tickPoll           = 0;
uint     g_tickSnapshot       = 0;
datetime g_lastBarTime        = 0;

string   g_sigKey             = "";
string   g_sigId              = "";
string   g_sigAction          = "";
string   g_sigGate            = "";
string   g_sigDir             = "";
string   g_sigStatus          = "";
string   g_sigVerdict         = "";
string   g_sigPolicy          = "";
string   g_sigProvisionalLbl  = "";
string   g_sigBlockers        = "";
string   g_sigModelLabel      = "";
string   g_sigReasons         = "";
string   g_sigStatusReasons   = "";
string   g_sigExpires         = "";
double   g_sigPUp             = 0.0;
double   g_sigPDn             = 0.0;
double   g_sigConf            = 0.0;
bool     g_sigHasRisk         = false;
double   g_sigLot             = 0.0;
double   g_sigRiskPct         = 0.0;
double   g_sigSlPips          = 0.0;
double   g_sigTpPips          = 0.0;
double   g_sigPDD             = 0.0;
double   g_sigES              = 0.0;
datetime g_lastSignalUtc      = 0;
bool     g_sigExpiredAck      = false;

//+------------------------------------------------------------------+
//| Helper                                                           |
//+------------------------------------------------------------------+
string PeEngineUrl(const string path)
{
   string base = InpEngineUrl;
   int len = StringLen(base);
   while(len > 0 && StringGetCharacter(base, len - 1) == '/')
   {
      base = StringSubstr(base, 0, len - 1);
      len--;
   }
   return base + path;
}

int PeChartTimeframeValid()
{
   return (StringLen(PeTfToString((ENUM_TIMEFRAMES)_Period)) > 0) ? 1 : 0;
}

string PeTfDisplay(const ENUM_TIMEFRAMES tf)
{
   string tfText = PeTfToString(tf);
   if(StringLen(tfText) > 0)
      return tfText;
   string raw = EnumToString(tf);
   if(StringFind(raw, "PERIOD_", 0) == 0)
      return StringSubstr(raw, 7);
   return raw;
}

ENUM_BASE_CORNER PeCorner()
{
   if(InpHudCorner == 1)
      return CORNER_LEFT_LOWER;
   if(InpHudCorner == 2)
      return CORNER_RIGHT_UPPER;
   if(InpHudCorner == 3)
      return CORNER_RIGHT_LOWER;
   return CORNER_LEFT_UPPER;
}

int PeGmtOffsetMinutes()
{
   long server = (long)TimeTradeServer();
   long gmt = (long)TimeGMT();
   long diff = server - gmt;
   return (int)MathRound((double)diff / 60.0);
}

datetime PeParseIsoUtc(const string iso)
{
   //--- "YYYY-MM-DDTHH:MM:SSZ" -> "YYYY.MM.DD HH:MM:SS" untuk StringToTime
   if(StringLen(iso) < 19)
      return 0;
   string s = iso;
   StringReplace(s, "-", ".");
   StringReplace(s, "T", " ");
   if(StringLen(s) > 19)
      s = StringSubstr(s, 0, 19);
   return StringToTime(s);
}

string PeClip(const string text, const int maxLen)
{
   if(StringLen(text) <= maxLen)
      return text;
   return StringSubstr(text, 0, maxLen - 3) + "...";
}

void PeLog(const int level, const string msg)
{
   if(level > InpLogLevel)
      return;
   string dir = "PredictiveEngine";
   FolderCreate(dir);
   string fname = dir + "\\ea_log_" + TimeToString(TimeGMT(), TIME_DATE) + ".txt";
   int h = FileOpen(fname, FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(h == INVALID_HANDLE)
      return;
   FileSeek(h, 0, SEEK_END);
   string lvl = "INFO";
   if(level == 0)
      lvl = "ERROR";
   else if(level >= 2)
      lvl = "DEBUG";
   FileWriteString(h, TimeToString(TimeGMT(), TIME_DATE | TIME_SECONDS) + " [" + lvl + "] " + msg + "\r\n");
   FileClose(h);
}

void PeMarkOffline(const string reason)
{
   if(g_handshakeOk || g_engineStatus != "OFFLINE")
      PeLog(0, "engine offline: " + reason);
   g_handshakeOk = false;
   g_engineStatus = "OFFLINE";
   g_lastError = reason;
}

//+------------------------------------------------------------------+
//| Status engine (blok "engine" dari heartbeat/handshake/socket)    |
//+------------------------------------------------------------------+
void PeApplyEngineStatus(const string engineObj)
{
   if(StringLen(engineObj) == 0)
      return;
   string health = PeJsonGetString(engineObj, "status", 0);
   if(StringLen(health) == 0)
      return;
   g_engineHealth = health;
   g_engineFeed = PeJsonGetString(engineObj, "feed", 0);
   g_engineReasons = PeJsonGetStringArray(engineObj, "status_reasons", 8);
   string lastErr = PeJsonGetString(engineObj, "last_error", 0);
   if(health == "OK")
      g_engineStatus = "ONLINE";
   else if(health == "DEGRADED")
      g_engineStatus = "SYNCING";
   else if(health == "ERROR")
      g_engineStatus = "ERROR";
   if(StringLen(lastErr) > 0 && health == "ERROR")
      g_lastError = lastErr;
}

//+------------------------------------------------------------------+
//| Sinkronisasi konteks dua arah (Fase 2)                           |
//+------------------------------------------------------------------+
ENUM_TIMEFRAMES PeStringToTf(const string tf)
{
   if(tf == "M5")
      return PERIOD_M5;
   if(tf == "M15")
      return PERIOD_M15;
   if(tf == "M30")
      return PERIOD_M30;
   if(tf == "H1")
      return PERIOD_H1;
   if(tf == "H4")
      return PERIOD_H4;
   if(tf == "D1")
      return PERIOD_D1;
   return PERIOD_CURRENT;
}

void PeSaveContextRev(const int rev)
{
   if(rev <= 0)
      return;
   g_contextRev = rev;
   GlobalVariableSet("PE_CONTEXT_REV", (double)rev);
}

//--- Tandai transisi konteks (chart sedang dipindah oleh engine). Selama transisi,
//--- 409 SYMBOL_MISMATCH ditampilkan sebagai SYNCING, bukan error permanen.
void PeMarkCtxSyncing(const int seconds)
{
   datetime until = TimeGMT() + seconds;
   GlobalVariableSet("PE_CTX_PENDING_UNTIL", (double)until);
   g_engineStatus = "SYNCING";
}

void PeClearCtxSyncing()
{
   GlobalVariableDel("PE_CTX_PENDING_UNTIL");
}

bool PeCtxSyncingActive()
{
   if(!GlobalVariableCheck("PE_CTX_PENDING_UNTIL"))
      return false;
   datetime until = (datetime)GlobalVariableGet("PE_CTX_PENDING_UNTIL");
   if(TimeGMT() > until)
   {
      GlobalVariableDel("PE_CTX_PENDING_UNTIL");
      return false;
   }
   return true;
}

//--- Laporkan konteks chart saat ini ke engine bila berubah (user ganti chart/timeframe).
void PeReportContextObserved()
{
   string brokerSym = _Symbol;
   string tfStr = PeTfToString((ENUM_TIMEFRAMES)_Period);
   if(StringLen(tfStr) == 0)
      return;
   if(brokerSym == g_lastCtxSymbol && tfStr == g_lastCtxTf)
      return;
   g_lastCtxSymbol = brokerSym;
   g_lastCtxTf = tfStr;

   string body = "{";
   body += "\"symbol\":" + PeJStr(brokerSym);
   body += ",\"timeframe\":" + PeJStr(tfStr);
   body += ",\"context_rev\":" + IntegerToString(g_contextRev);
   body += ",\"observed_at\":" + PeJStr(PeIsoUtc(TimeGMT()));
   body += "}";
   string resp = "";
   int lerr = 0;
   int code = PeHttpPost(PeEngineUrl("/api/v1/ea/context"), body, resp, lerr, 2000);
   if(code == 200)
   {
      PeClearCtxSyncing();
      string ctxObj = PeJsonGetObject(resp, "context");
      PeSaveContextRev((int)PeJsonGetNumber(ctxObj, "context_rev", 0.0, 0));
      string accepted = PeJsonGetString(resp, "accepted", 0);
      string reason = PeJsonGetString(resp, "reason", 0);
      if(accepted == "true")
         PeLog(1, "context accepted by engine: " + brokerSym + " " + tfStr + " rev " + IntegerToString(g_contextRev));
      else if(reason == "debounce_echo")
         PeLog(2, "context report ignored (debounce echo)");
   }
   else if(code > 0)
      PeLog(2, "context report HTTP " + IntegerToString(code));
}

//--- Engine meminta pindah konteks (dari WebUI atau chart lain): pindahkan chart.
void PeApplyServerContext(const string ctxJson)
{
   string symbol = PeJsonGetString(ctxJson, "broker_symbol", 0);
   if(StringLen(symbol) == 0)
      symbol = PeJsonGetString(ctxJson, "symbol", 0);
   string tfStr = PeJsonGetString(ctxJson, "timeframe", 0);
   int rev = (int)PeJsonGetNumber(ctxJson, "context_rev", 0.0, 0);
   if(StringLen(symbol) == 0 || StringLen(tfStr) == 0)
      return;
   //--- Simpan context_rev lebih dulu (anti ping-pong): laporan chart setelah
   //--- switch membawa rev yang sama sehingga backend melihat "unchanged".
   PeSaveContextRev(rev);
   ENUM_TIMEFRAMES tf = PeStringToTf(tfStr);
   if(tf == PERIOD_CURRENT)
      return;
   if(symbol == _Symbol && tf == (ENUM_TIMEFRAMES)_Period)
   {
      PeClearCtxSyncing();
      return;
   }
   PeMarkCtxSyncing(30);
   PeUpdateHud();
   PeLog(1, "engine requested context " + symbol + " " + tfStr + " (rev " + IntegerToString(rev) + "); switching chart");
   if(!SymbolSelect(symbol, true))
   {
      PeClearCtxSyncing();
      g_engineStatus = "MISMATCH";
      g_lastError = "broker symbol not available: " + symbol;
      PeUpdateHud();
      PeLog(0, "SymbolSelect failed for " + symbol + ": " + IntegerToString(GetLastError()));
      return;
   }
   if(!ChartSetSymbolPeriod(0, symbol, tf))
   {
      PeClearCtxSyncing();
      g_engineStatus = "MISMATCH";
      g_lastError = "chart switch failed: " + IntegerToString(GetLastError());
      PeUpdateHud();
      PeLog(0, "ChartSetSymbolPeriod failed: " + IntegerToString(GetLastError()));
   }
}

//+------------------------------------------------------------------+
//| Perintah kontrol non-trading (allowlist engine)                  |
//+------------------------------------------------------------------+
void PeSendCommandResult(const string cmdId, const string cmdType, const string status, const string err)
{
   string body = "{";
   body += "\"id\":" + PeJStr(cmdId);
   body += ",\"type\":" + PeJStr(cmdType);
   body += ",\"status\":" + PeJStr(status);
   body += ",\"error\":" + (StringLen(err) > 0 ? PeJStr(err) : "null");
   body += ",\"completed_utc\":" + PeJStr(PeIsoUtc(TimeGMT()));
   body += "}";

   //--- Utamakan kanal socket bila tersambung; selain itu polling HTTP.
   if(g_sockHandle != INVALID_HANDLE && PeSockSendLine(body))
      return;
   string resp = "";
   int lerr = 0;
   int code = PeHttpPost(PeEngineUrl("/api/v1/ea/commands/" + cmdId + "/result"), body, resp, lerr, 2000);
   if(code != 200)
      PeLog(1, "command result failed (" + IntegerToString(cmdId == "" ? 0 : 1) + "): " + PeHttpErrorText(code, lerr));
}

bool PeCmdSyncContext(string &err, const string paramsJson = "")
{
   //--- Bila perintah membawa target symbol/timeframe berbeda, pindahkan chart.
   if(StringLen(paramsJson) > 0)
   {
      string targetSym = PeJsonGetString(paramsJson, "broker_symbol", 0);
      if(StringLen(targetSym) == 0)
         targetSym = PeJsonGetString(paramsJson, "symbol", 0);
      string targetTf = PeJsonGetString(paramsJson, "timeframe", 0);
      ENUM_TIMEFRAMES tf = PeStringToTf(targetTf);
      if(StringLen(targetSym) > 0 && tf != PERIOD_CURRENT && (targetSym != _Symbol || tf != (ENUM_TIMEFRAMES)_Period))
      {
         PeApplyServerContext(paramsJson);
         return true;
      }
   }
   //--- Sinkron ulang konteks: handshake + snapshot dengan chart aktif sekarang.
   if(!PeSendHandshake())
   {
      err = "handshake failed: " + g_lastError;
      return false;
   }
   PeFetchConfig();
   PeSendSnapshot();
   return true;
}

bool PeCmdRecompute(string &err)
{
   string resp = "";
   int lerr = 0;
   int code = PeHttpPost(PeEngineUrl("/api/v1/engine/recompute"), "", resp, lerr, 5000);
   if(code == 200)
      return true;
   if(code == 409)
      err = "context mismatch (409)";
   else
      err = PeHttpErrorText(code, lerr);
   return false;
}

void PeExecuteControlCommand(const string cmdId, const string cmdType, const bool viaSocket, const string paramsJson = "")
{
   if(StringLen(cmdId) == 0 || StringLen(cmdType) == 0)
      return;

   //--- Idempotensi: perintah yang sudah dieksekusi tidak diulang.
   string gvKey = "PE_CMD_DONE_" + cmdId;
   if(GlobalVariableCheck(gvKey))
   {
      PeLog(2, "command " + cmdType + " replay ignored (idempotent)");
      PeSendCommandResult(cmdId, cmdType, "done", "");
      return;
   }

   string err = "";
   bool ok = false;
   if(cmdType == "ping")
      ok = true;
   else if(cmdType == "sync_context")
      ok = PeCmdSyncContext(err, paramsJson);
   else if(cmdType == "recompute")
      ok = PeCmdRecompute(err);
   else
      err = "unknown command type: " + cmdType;

   if(ok)
   {
      GlobalVariableSet(gvKey, 1.0);
      PeLog(1, "command " + cmdType + " done via " + (viaSocket ? "socket" : "http"));
      PeSendCommandResult(cmdId, cmdType, "done", "");
   }
   else
   {
      PeLog(0, "command " + cmdType + " failed: " + err);
      PeSendCommandResult(cmdId, cmdType, "failed", err);
   }
}

//+------------------------------------------------------------------+
//| Fallback polling perintah kontrol lewat HTTP                     |
//+------------------------------------------------------------------+
void PePollCommands()
{
   if(g_sockHandle != INVALID_HANDLE)
      return; // kanal socket aktif; polling tidak perlu
   string body = "{\"ea_id\":" + PeJStr("mt5-" + IntegerToString((int)AccountInfoInteger(ACCOUNT_LOGIN))) + "}";
   string resp = "";
   int lerr = 0;
   int code = PeHttpPost(PeEngineUrl("/api/v1/ea/commands/next"), body, resp, lerr, 2000);
   if(code == 204)
      return; // antrean kosong
   if(code == 200)
   {
      string cmdObj = PeJsonGetObject(resp, "command");
      PeExecuteControlCommand(PeJsonGetString(cmdObj, "command_id", 0), PeJsonGetString(cmdObj, "type", 0), false, PeJsonGetObject(cmdObj, "params"));
      return;
   }
   if(code > 0)
      PeLog(2, "commands/next HTTP " + IntegerToString(code));
}

//+------------------------------------------------------------------+
//| Handshake + config indikator                                     |
//+------------------------------------------------------------------+
bool PeSendHandshake()
{
   string loginHash = PeSha256Hex(IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN)));
   if(StringLen(loginHash) < 10)
      loginHash = "";

   string body = "{";
   body += "\"schema_version\":" + PeJStr(PE_SCHEMA_VERSION);
   body += ",\"ea_version\":" + PeJStr(PE_EA_VERSION);
   body += ",\"symbol\":" + PeJStr(_Symbol);
   body += ",\"timeframe\":" + PeJStr(PeTfToString((ENUM_TIMEFRAMES)_Period));
   if(StringLen(loginHash) > 0)
      body += ",\"account_login_hash\":" + PeJStr(loginHash);
   body += ",\"terminal\":{";
   body += "\"company\":" + PeJStr(TerminalInfoString(TERMINAL_COMPANY));
   body += ",\"name\":" + PeJStr(TerminalInfoString(TERMINAL_NAME));
   body += ",\"build\":" + IntegerToString((int)TerminalInfoInteger(TERMINAL_BUILD));
   body += ",\"language\":" + PeJStr(TerminalInfoString(TERMINAL_LANGUAGE));
   body += "}}";

   string resp = "";
   int lerr = 0;
   int code = PeHttpPost(PeEngineUrl("/api/v1/ea/handshake"), body, resp, lerr, 2500);
   if(code == 200)
   {
      if(!g_handshakeOk)
         PeLog(1, "handshake OK with engine " + InpEngineUrl);
      g_handshakeOk = true;
      g_engineStatus = "ONLINE";
      g_lastError = "";
      PeClearCtxSyncing();
      PeApplyEngineStatus(PeJsonGetObject(resp, "engine"));
      string sockObj = PeJsonGetObject(resp, "socket");
      if(StringLen(sockObj) > 0 && PeJsonGetString(sockObj, "enabled", 0) == "true")
         PeSockSetToken(PeJsonGetString(sockObj, "session_token", 0));
      else
         PeSockSetToken(""); // kanal kontrol socket dimatikan di engine -> pakai HTTP polling
      return true;
   }
   g_lastError = PeHttpErrorText(code, lerr);
   if(code > 0)
      g_lastError += " - " + PeClip(resp, 160);
   PeMarkOffline(g_lastError);
   return false;
}

void PeFetchConfig()
{
   string resp = "";
   int lerr = 0;
   int code = PeHttpGet(PeEngineUrl("/api/v1/ea/config"), resp, lerr, 2500);
   bool ok = (code == 200);
   PeInitIndicators(ok ? resp : "", ok, PeTfToString((ENUM_TIMEFRAMES)_Period));
   if(!ok)
      PeLog(1, "config fetch failed (" + PeHttpErrorText(code, lerr) + "); using embedded default indicator list");
}

//+------------------------------------------------------------------+
//| Heartbeat                                                        |
//+------------------------------------------------------------------+
void PeSendHeartbeat()
{
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   if(bid <= 0 || ask <= 0)
   {
      PeLog(2, "heartbeat skipped: no quote yet");
      return;
   }
   if(ask < bid)
      ask = bid;
   int digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   int spreadPoints = (int)SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);

   string body = "{";
   body += "\"schema_version\":" + PeJStr(PE_SCHEMA_VERSION);
   body += ",\"ea_version\":" + PeJStr(PE_EA_VERSION);
   body += ",\"sent_utc\":" + PeJStr(PeIsoUtc(TimeGMT()));
   body += ",\"connected\":" + PeJBool((bool)TerminalInfoInteger(TERMINAL_CONNECTED));
   body += ",\"trade_allowed\":" + PeJBool((bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED));
   body += ",\"symbol\":" + PeJStr(_Symbol);
   body += ",\"timeframe\":" + PeJStr(PeTfToString((ENUM_TIMEFRAMES)_Period));
   body += ",\"bid\":" + PeJNum(bid, digits);
   body += ",\"ask\":" + PeJNum(ask, digits);
   body += ",\"spread_points\":" + IntegerToString(spreadPoints);
   body += "}";

   string resp = "";
   int lerr = 0;
   int code = PeHttpPost(PeEngineUrl("/api/v1/ea/heartbeat"), body, resp, lerr, 2000);
   if(code == 200)
   {
      PeApplyEngineStatus(PeJsonGetObject(resp, "engine"));
      if(StringLen(g_engineHealth) == 0)
         g_engineStatus = "ONLINE"; // engine lama tanpa blok status
      g_lastError = "";
      if(PeJsonGetString(resp, "request_snapshot", 0) == "true")
         PeSendSnapshot();
      return;
   }
   if(code == 409)
   {
      //--- 409 = chart tidak cocok dengan konteks aktif engine
      if(PeCtxSyncingActive())
      {
         g_engineStatus = "SYNCING";
         g_lastError = "syncing context (" + _Symbol + " " + PeTfToString((ENUM_TIMEFRAMES)_Period) + ")";
         return;
      }
      g_engineStatus = "MISMATCH";
      g_lastError = "chart mismatch: " + (_Symbol + " " + PeTfToString((ENUM_TIMEFRAMES)_Period));
      return;
   }
   g_lastError = PeHttpErrorText(code, lerr);
   PeMarkOffline(g_lastError);
}

//+------------------------------------------------------------------+
//| Snapshot                                                         |
//+------------------------------------------------------------------+
void PeSendSnapshot()
{
   g_gmtOffsetMinutes = PeGmtOffsetMinutes();
   string body = PeBuildSnapshot(PE_EA_VERSION, g_gmtOffsetMinutes);
   string resp = "";
   int lerr = 0;
   int code = PeHttpPost(PeEngineUrl("/api/v1/ea/snapshot"), body, resp, lerr, 3000);
   if(code == 200)
   {
      PeLog(2, "snapshot accepted (" + IntegerToString(StringLen(body)) + " bytes)");
      return;
   }
   if(code == 422)
   {
      PeLog(0, "snapshot rejected (422): " + PeClip(resp, 300));
      g_lastError = "snapshot rejected (422)";
      return;
   }
   g_lastError = PeHttpErrorText(code, lerr);
   PeMarkOffline(g_lastError);
}

//+------------------------------------------------------------------+
//| ACK sinyal                                                       |
//+------------------------------------------------------------------+
void PeSendAck(const string key, const string id, const string status)
{
   string body = "{";
   body += "\"idempotency_key\":" + PeJStr(key);
   if(StringLen(id) > 0)
      body += ",\"signal_id\":" + PeJStr(id);
   body += ",\"status\":" + PeJStr(status);
   body += ",\"sent_utc\":" + PeJStr(PeIsoUtc(TimeGMT()));
   body += "}";
   string resp = "";
   int lerr = 0;
   int code = PeHttpPost(PeEngineUrl("/api/v1/ea/signal-ack"), body, resp, lerr, 2000);
   if(code != 200)
      PeLog(1, "signal-ack failed: " + PeHttpErrorText(code, lerr));
}

//+------------------------------------------------------------------+
//| Polling sinyal + tampilan                                        |
//+------------------------------------------------------------------+
void PeHandleNewSignal()
{
   bool directional = (g_sigAction == "BUY" || g_sigAction == "SELL");
   if(!directional)
      return;
   string tag = g_sigId;
   if(StringLen(tag) > 8)
      tag = StringSubstr(tag, StringLen(tag) - 8);
   if(StringLen(tag) == 0)
      tag = IntegerToString((int)(TimeGMT() % 100000));

   if(InpDrawArrows)
   {
      MqlRates rates[];
      ArraySetAsSeries(rates, true);
      double price = SymbolInfoDouble(_Symbol, SYMBOL_BID);
      datetime barTime = iTime(_Symbol, (ENUM_TIMEFRAMES)_Period, 0);
      if(CopyRates(_Symbol, (ENUM_TIMEFRAMES)_Period, 0, 1, rates) == 1)
      {
         price = (g_sigAction == "BUY") ? rates[0].low - 40 * _Point : rates[0].high + 40 * _Point;
         if(barTime == 0)
            barTime = rates[0].time;
      }
      PeDrawSignalArrow(g_sigAction == "BUY", barTime, price, tag);
   }

   string text = "PREDICTIVE ENGINE: " + g_sigAction + " " + _Symbol + " " +
                 PeTfToString((ENUM_TIMEFRAMES)_Period) + " | gate " + g_sigGate +
                 " | p_up " + DoubleToString(g_sigPUp, 2) + " p_dn " + DoubleToString(g_sigPDn, 2) +
                 " | status " + g_sigStatus;
   if(StringLen(g_sigProvisionalLbl) > 0)
      text += " | " + g_sigProvisionalLbl;
   PeLog(1, text);
   if(InpAlertOnSignal)
      Alert(text);
   if(InpPushNotification)
      SendNotification(text);
}

string PeBlockersToText(const string arrayText)
{
   string items[];
   int count = PeJsonSplitObjectArray(arrayText, items);
   string out = "";
   for(int i = 0; i < count && i < 3; i++)
   {
      string bcode = PeJsonGetString(items[i], "code", 0);
      string bmsg = PeJsonGetString(items[i], "message", 0);
      string piece = (StringLen(bcode) > 0 ? bcode : "-");
      if(StringLen(bmsg) > 0)
         piece += ": " + bmsg;
      if(StringLen(out) > 0)
         out += " | ";
      out += piece;
   }
   return out;
}

void PePollSignal()
{
   string chartTf = PeTfToString((ENUM_TIMEFRAMES)_Period);
   string url = PeEngineUrl("/api/v1/signal?symbol=" + _Symbol + "&timeframe=" + chartTf);
   string resp = "";
   int lerr = 0;
   int code = PeHttpGet(url, resp, lerr, 2000);

   if(code == 200)
   {
      g_engineStatus = "ONLINE";
      g_lastError = "";
      string id = PeJsonGetString(resp, "id", 0);
      string key = PeJsonGetString(resp, "idempotency_key", 0);
      if(StringLen(key) == 0)
         key = id;
      g_sigId = id;
      g_sigAction = PeJsonGetString(resp, "action_label", 0);
      g_sigGate = PeJsonGetString(resp, "gate", 0);
      g_sigDir = PeJsonGetString(resp, "direction", 0);
      g_sigStatus = PeJsonGetString(resp, "status", 0);
      g_sigVerdict = PeJsonGetString(resp, "verdict", 0);
      g_sigPolicy = PeJsonGetString(resp, "signal_policy", 0);
      g_sigProvisionalLbl = PeJsonGetString(resp, "provisional_label", 0);
      g_sigBlockers = PeBlockersToText(PeJsonGetArray(resp, "blockers"));
      string presetObj = PeJsonGetObject(resp, "preset");
      string modelId = PeJsonGetString(presetObj, "model_id", 0);
      string modelVer = PeJsonGetString(presetObj, "model_version", 0);
      if(StringLen(modelId) == 0 || modelId == "stub_rule")
         g_sigModelLabel = "fallback: belum ada laporan validated";
      else
         g_sigModelLabel = modelId + "@" + modelVer;
      g_sigExpires = PeJsonGetString(resp, "expires_at_utc", 0);
      g_sigReasons = PeJsonGetStringArray(resp, "reasons", 2);
      g_sigStatusReasons = PeJsonGetStringArray(resp, "status_reasons", 2);

      string probObj = PeJsonGetObject(resp, "probability");
      g_sigPUp = PeJsonGetNumber(probObj, "up", 0.0, 0);
      g_sigPDn = PeJsonGetNumber(probObj, "down", 0.0, 0);
      g_sigConf = PeJsonGetNumber(resp, "confidence", 0.0, 0);
      string riskObj = PeJsonGetObject(resp, "risk");
      if(StringLen(riskObj) > 0)
      {
         g_sigHasRisk = true;
         g_sigLot = PeJsonGetNumber(riskObj, "suggested_lot", 0.0, 0);
         g_sigRiskPct = PeJsonGetNumber(riskObj, "risk_pct", 0.0, 0);
         g_sigSlPips = PeJsonGetNumber(riskObj, "stop_distance_pips", 0.0, 0);
         g_sigTpPips = PeJsonGetNumber(riskObj, "take_profit_pips", 0.0, 0);
         g_sigPDD = PeJsonGetNumber(riskObj, "p_drawdown_breach", 0.0, 0);
         g_sigES = PeJsonGetNumber(riskObj, "expected_shortfall_pips", 0.0, 0);
      }
      else
      {
         g_sigHasRisk = false;
      }
      g_lastSignalUtc = TimeGMT();

      if(StringLen(key) > 0 && key != g_sigKey)
      {
         g_sigKey = key;
         g_sigExpiredAck = false;
         PeSendAck(key, id, "received");
         PeLog(1, "signal received: " + (StringLen(id) > 0 ? id : key));
         PeHandleNewSignal();
         PeSendAck(key, id, "displayed");
      }
      if(!g_sigExpiredAck && StringLen(key) > 0 && StringLen(g_sigExpires) >= 19)
      {
         datetime expDt = PeParseIsoUtc(g_sigExpires);
         if(expDt > 0 && TimeGMT() > expDt)
         {
            g_sigExpiredAck = true;
            PeSendAck(key, id, "expired");
            PeLog(1, "signal expired: " + (StringLen(id) > 0 ? id : key) + " at " + g_sigExpires);
         }
      }
      return;
   }
   if(code == 409)
   {
      //--- Symbol/timeframe chart tidak cocok dengan konteks aktif engine
      if(PeCtxSyncingActive())
      {
         g_engineStatus = "SYNCING";
         g_sigStatusReasons = "Syncing chart to engine active symbol/timeframe...";
         g_sigAction = "WAIT";
         g_sigGate = "WAIT";
         g_lastError = "syncing context (409)";
         return;
      }
      g_engineStatus = "MISMATCH";
      g_sigStatusReasons = "Chart does not match engine active symbol/timeframe (HTTP 409)";
      g_sigAction = "WAIT";
      g_sigGate = "WAIT";
      g_lastError = "409 symbol/timeframe mismatch";
      return;
   }
   if(code == 404)
   {
      //--- Belum ada sinyal (NO_SIGNAL) -> bukan error koneksi
      g_engineStatus = "ONLINE";
      g_sigAction = "NO SIGNAL YET";
      g_sigGate = "-";
      g_sigDir = "-";
      g_sigStatus = "-";
      g_sigVerdict = "";
      g_sigPolicy = "";
      g_sigProvisionalLbl = "";
      g_sigBlockers = "";
      g_sigReasons = "Waiting for the next bar close or Recompute in the WebUI.";
      g_sigStatusReasons = "";
      g_sigExpires = "";
      g_sigHasRisk = false;
      g_lastError = "";
      return;
   }
   g_lastError = PeHttpErrorText(code, lerr);
   PeMarkOffline(g_lastError);
}

//+------------------------------------------------------------------+
//| HUD                                                              |
//+------------------------------------------------------------------+
void PeUpdateHud()
{
   if(!InpShowHud)
      return;
   string chartTf = PeTfDisplay((ENUM_TIMEFRAMES)_Period);
   string lines[];
   color  colors[];
   ArrayResize(lines, 0);
   ArrayResize(colors, 0);

   string statusLine = "ENGINE  : " + g_engineStatus + "  " + InpEngineUrl;
   if(StringLen(g_engineHealth) > 0)
      statusLine += "  [" + g_engineHealth + (StringLen(g_engineFeed) > 0 ? " feed=" + g_engineFeed : "") + "]";
   color statusColor = clrSilver;
   if(g_engineStatus == "ONLINE")
      statusColor = clrLime;
   else if(g_engineStatus == "SYNCING" || g_engineStatus == "MISMATCH" || g_engineStatus == "TF UNSUPPORTED")
      statusColor = clrOrange;
   else
      statusColor = clrTomato;

   string expiresInfo = "-";
   if(StringLen(g_sigExpires) >= 19)
   {
      datetime expDt = PeParseIsoUtc(g_sigExpires);
      long remain = (long)expDt - (long)TimeGMT();
      if(remain > 0)
         expiresInfo = g_sigExpires + " (" + IntegerToString((int)(remain / 60)) + "m left)";
      else
         expiresInfo = g_sigExpires + " (expired)";
   }

   string actionLine = "SIGNAL  : " + (StringLen(g_sigAction) > 0 ? g_sigAction : "-") +
                       "   GATE " + (StringLen(g_sigGate) > 0 ? g_sigGate : "-") +
                       "   DIR " + (StringLen(g_sigDir) > 0 ? g_sigDir : "-") +
                       (StringLen(g_sigProvisionalLbl) > 0 ? "  [" + g_sigProvisionalLbl + "]" : "");
   color actionColor = clrSilver;
   if(g_sigAction == "BUY")
      actionColor = clrLime;
   else if(g_sigAction == "SELL")
      actionColor = clrTomato;
   else if(g_sigAction == "HOLD" || g_sigAction == "WAIT_THROTTLE" || g_sigAction == "MARKET_CLOSED" || g_sigAction == "INSUFFICIENT_DATA")
      actionColor = clrOrange;

   int n = 0;
   ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
   lines[n] = "PREDICTIVE ENGINE  |  EA CONNECTOR v" + PE_EA_VERSION + "  (signal only)";
   colors[n] = clrAqua; n++;
   ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
   lines[n] = statusLine; colors[n] = statusColor; n++;
   ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
   lines[n] = "CHART   : " + _Symbol + "  " + chartTf + "   GMT" + (g_gmtOffsetMinutes >= 0 ? "+" : "") + IntegerToString(g_gmtOffsetMinutes / 60) + ":" + StringFormat("%02d", MathAbs(g_gmtOffsetMinutes % 60));
   colors[n] = clrSilver; n++;
   ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
   lines[n] = actionLine; colors[n] = actionColor; n++;
   if(StringLen(g_sigProvisionalLbl) > 0)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "LABEL   : " + PeClip(g_sigProvisionalLbl, 74); colors[n] = clrOrange; n++;
   }
   if(StringLen(g_sigVerdict) > 0 || StringLen(g_sigPolicy) > 0)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "VERDICT : " + (StringLen(g_sigVerdict) > 0 ? g_sigVerdict : "-") +
                 "   POLICY " + (StringLen(g_sigPolicy) > 0 ? g_sigPolicy : "-");
      colors[n] = clrSilver; n++;
   }
   if(StringLen(g_sigModelLabel) > 0)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "MODEL   : " + PeClip(g_sigModelLabel, 74); colors[n] = clrSilver; n++;
   }
   if(StringLen(g_sigBlockers) > 0)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "BLOCKER : " + PeClip(g_sigBlockers, 74); colors[n] = clrOrange; n++;
   }
   ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
   lines[n] = "PROB    : UP " + DoubleToString(g_sigPUp, 2) + "  DOWN " + DoubleToString(g_sigPDn, 2) +
              "  CONF " + DoubleToString(g_sigConf * 100.0, 1) + "%  STATUS " + (StringLen(g_sigStatus) > 0 ? g_sigStatus : "-");
   colors[n] = clrSilver; n++;
   ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
   lines[n] = "EXPIRES : " + expiresInfo; colors[n] = clrSilver; n++;
   if(g_sigHasRisk)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "RISK    : LOT " + DoubleToString(g_sigLot, 2) + " (" + DoubleToString(g_sigRiskPct, 2) + "%)  SL " +
                 DoubleToString(g_sigSlPips, 1) + "p  TP " + DoubleToString(g_sigTpPips, 1) + "p";
      colors[n] = clrSilver; n++;
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "      : P(DD) " + DoubleToString(g_sigPDD * 100.0, 1) + "%  ES95 " +
                 DoubleToString(g_sigES, 1) + "p  (advisory)";
      colors[n] = clrSilver; n++;
   }
   if(StringLen(g_sigReasons) > 0)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "REASON  : " + PeClip(g_sigReasons, 74); colors[n] = clrSilver; n++;
   }
   ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
   lines[n] = "CONTROL : " + (PeSockEnabled() ? (g_sockHandle != INVALID_HANDLE ? "socket 127.0.0.1:" + IntegerToString(InpControlSocketPort) : "http polling (socket connecting)") : "http polling (socket off)");
   colors[n] = clrSilver; n++;
   if(StringLen(g_engineReasons) > 0)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "HEALTH  : " + PeClip(g_engineReasons, 74); colors[n] = clrOrange; n++;
   }
   if(StringLen(g_sigStatusReasons) > 0)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "GATE    : " + PeClip(g_sigStatusReasons, 74); colors[n] = clrOrange; n++;
   }
   if(StringLen(g_lastError) > 0)
   {
      ArrayResize(lines, n + 1); ArrayResize(colors, n + 1);
      lines[n] = "ERROR   : " + PeClip(g_lastError, 74); colors[n] = clrTomato; n++;
   }

   PeHudShow(lines, colors, (int)PeCorner());
}

//+------------------------------------------------------------------+
//| Event handler                                                    |
//+------------------------------------------------------------------+
int OnInit()
{
   if(InpHeartbeatSeconds < 1)
      Print("PREDICTIVE ENGINE: InpHeartbeatSeconds < 1, fallback ke 5.");
   g_gmtOffsetMinutes = PeGmtOffsetMinutes();
   g_lastBarTime = iTime(_Symbol, (ENUM_TIMEFRAMES)_Period, 0);
   g_engineStatus = "OFFLINE";
   g_engineHealth = "";
   g_engineFeed = "";
   g_engineReasons = "";
   g_lastError = "";
   g_lastCtxSymbol = "";
   g_lastCtxTf = "";
   if(GlobalVariableCheck("PE_CONTEXT_REV"))
      g_contextRev = (int)GlobalVariableGet("PE_CONTEXT_REV");
   if(PeCtxSyncingActive())
      g_engineStatus = "SYNCING";

   uint nowTick = GetTickCount();
   g_tickHandshake = nowTick;
   g_tickHeartbeat = nowTick;
   g_tickPoll = nowTick;
   g_tickSnapshot = nowTick;

   //--- Timeframe tidak didukung engine: tetap attach dan tampilkan HUD peringatan,
   //--- jangan pernah gagal init (EA akan dibuang dari chart saat timeframe diganti).
   if(!PeChartTimeframeValid())
   {
      g_engineStatus = "TF UNSUPPORTED";
      g_lastError = "Chart timeframe " + PeTfDisplay((ENUM_TIMEFRAMES)_Period) + " is not supported; switch to M5, M15, M30, H1, H4 or D1.";
      EventSetTimer(1);
      PeLog(1, "EA initialized on " + _Symbol + " " + PeTfDisplay((ENUM_TIMEFRAMES)_Period) + " (unsupported timeframe, HUD only)");
      PeUpdateHud();
      return INIT_SUCCEEDED;
   }

   if(PeSendHandshake())
      PeFetchConfig();

   EventSetTimer(1);
   PeLog(1, "EA initialized on " + _Symbol + " " + PeTfToString((ENUM_TIMEFRAMES)_Period));
   PeUpdateHud();
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   PeSockClose("EA deinit");
   PeReleaseIndicators();
   PeHudDelete();
   PeDeleteSignalArrows();
   PeLog(1, "EA deinitialized (reason " + IntegerToString(reason) + ")");
}

void OnTick()
{
   //--- Tidak dipakai: semua aksi berjalan di OnTimer agar beban chart tetap kecil.
}

void OnTimer()
{
   if(!PeChartTimeframeValid())
   {
      PeUpdateHud();
      return;
   }

   uint nowTick = GetTickCount();

   //--- Laporkan perubahan chart/timeframe ke engine (hanya saat berubah).
   PeReportContextObserved();

   //--- Retry handshake tiap 5 detik selama belum tersambung
   if(!g_handshakeOk && (uint)(nowTick - g_tickHandshake) >= 5000)
   {
      g_tickHandshake = nowTick;
      if(PeSendHandshake())
      {
         PeFetchConfig();
         g_tickHeartbeat = nowTick;
         g_tickPoll = nowTick;
         g_tickSnapshot = nowTick;
      }
      PeUpdateHud();
      return;
   }

   if(g_handshakeOk)
   {
      int hbMs = (InpHeartbeatSeconds < 1 ? 5 : InpHeartbeatSeconds) * 1000;
      if((uint)(nowTick - g_tickHeartbeat) >= (uint)hbMs)
      {
         g_tickHeartbeat = nowTick;
         PeSendHeartbeat();
      }
      int pollMs = (InpPollSeconds < 1 ? 2 : InpPollSeconds) * 1000;
      if(g_handshakeOk && (uint)(nowTick - g_tickPoll) >= (uint)pollMs)
      {
         g_tickPoll = nowTick;
         PePollSignal();
         PePollCommands(); // fallback HTTP utk perintah kontrol (tidak jalan saat socket aktif)
      }
      PeSockPoll(); // kanal kontrol TCP (non-blocking; reconnect otomatis tiap 5 dtk)
      int snapMs = (InpSnapshotSeconds < 10 ? 10 : InpSnapshotSeconds) * 1000;
      if(g_handshakeOk && (uint)(nowTick - g_tickSnapshot) >= (uint)snapMs)
      {
         g_tickSnapshot = nowTick;
         PeSendSnapshot();
      }
      //--- Snapshot tambahan tepat setelah bar baru terbentuk (bar lama close)
      if(g_handshakeOk)
      {
         datetime curBar = iTime(_Symbol, (ENUM_TIMEFRAMES)_Period, 0);
         if(curBar > 0 && curBar != g_lastBarTime)
         {
            bool firstSeen = (g_lastBarTime == 0);
            g_lastBarTime = curBar;
            if(!firstSeen)
               PeSendSnapshot();
         }
      }
   }
   PeUpdateHud();
}
//+------------------------------------------------------------------+
