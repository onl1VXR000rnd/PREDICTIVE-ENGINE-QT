//+------------------------------------------------------------------+
//| PES_Socket.mqh                                                   |
//| PREDICTIVE ENGINE - EA Connector: kanal kontrol TCP native       |
//| JSON-lines di 127.0.0.1:<port> (default 18089), Fase 1.          |
//|                                                                  |
//| Hanya perintah kontrol non-trading (sync_context, recompute,     |
//| ping). EA ini TETAP read-only: tidak ada OrderSend di jalur ini. |
//|                                                                  |
//| Pakai socket bawaan MQL5 (SocketCreate/SocketConnect/...), tanpa |
//| DLL. Alamat host harus diizinkan di terminal:                    |
//|   Tools > Options > Expert Advisors > Allow WebRequest           |
//|   tambahkan: http://127.0.0.1:18089 (host sama, port socket)     |
//|                                                                  |
//| Jika socket gagal, EA tetap bekerja penuh lewat polling HTTP     |
//| (POST /api/v1/ea/commands/next) - kanal ini hanya mempercepat.   |
//+------------------------------------------------------------------+
#property copyright "PREDICTIVE ENGINE"
#property strict

//--- State socket (dideklarasikan di sini, dipakai connector)
int      g_sockHandle         = INVALID_HANDLE;
string   g_sockToken          = "";
string   g_sockBuf            = "";
string   g_sockLastError      = "";
string   g_sockChannel        = "http";   // "socket" | "http" | "off"
uint     g_sockLastConnectTry = 0;
uint     g_sockLastPingTick   = 0;

//+------------------------------------------------------------------+
//| Koneksi + autentikasi                                            |
//+------------------------------------------------------------------+
bool PeSockEnabled()
{
   return (InpUseControlSocket && StringLen(g_sockToken) > 0);
}

void PeSockSetToken(const string token)
{
   if(token == g_sockToken)
      return;
   g_sockToken = token;
   if(StringLen(g_sockToken) == 0)
   {
      PeSockClose("token cleared");
      return;
   }
   //--- token baru (handshake ulang) -> koneksi lama tidak valid
   PeSockClose("token rotated");
   g_sockLastConnectTry = 0; // boleh langsung mencoba konek lagi
}

bool PeSockConnect()
{
   if(!PeSockEnabled())
      return false;
   if(g_sockHandle != INVALID_HANDLE)
      return true;
   uint now = GetTickCount();
   if(g_sockLastConnectTry != 0 && (uint)(now - g_sockLastConnectTry) < 5000)
      return false; // jangan spam konek tiap timer tick
   g_sockLastConnectTry = now;

   int h = SocketCreate();
   if(h == INVALID_HANDLE)
   {
      g_sockLastError = "SocketCreate failed (" + IntegerToString(GetLastError()) + ")";
      PeLog(0, "control socket: " + g_sockLastError);
      return false;
   }
   if(!SocketConnect(h, "127.0.0.1", (uint)InpControlSocketPort, 1000))
   {
      g_sockLastError = "connect failed (" + IntegerToString(GetLastError()) + ")";
      PeLog(2, "control socket 127.0.0.1:" + IntegerToString(InpControlSocketPort) + ": " + g_sockLastError);
      SocketClose(h);
      return false;
   }
   g_sockHandle = h;
   g_sockBuf = "";
   string hello = "{";
   hello += "\"type\":\"auth\"";
   hello += ",\"session_token\":" + PeJStr(g_sockToken);
   hello += ",\"ea_id\":" + PeJStr("mt5-" + IntegerToString((int)AccountInfoInteger(ACCOUNT_LOGIN)));
   hello += ",\"symbol\":" + PeJStr(_Symbol);
   hello += ",\"timeframe\":" + PeJStr(PeTfToString((ENUM_TIMEFRAMES)_Period));
   hello += "}";
   if(!PeSockSendLine(hello))
   {
      PeSockClose("auth send failed");
      return false;
   }
   g_sockLastError = "";
   g_sockChannel = "socket";
   PeLog(1, "control socket connected to 127.0.0.1:" + IntegerToString(InpControlSocketPort));
   return true;
}

void PeSockClose(const string reason)
{
   if(g_sockHandle != INVALID_HANDLE)
   {
      SocketClose(g_sockHandle);
      g_sockHandle = INVALID_HANDLE;
      PeLog(2, "control socket closed: " + reason);
   }
   g_sockBuf = "";
   g_sockChannel = PeSockEnabled() ? "http" : "off";
}

//+------------------------------------------------------------------+
//| Kirim satu baris JSON                                            |
//+------------------------------------------------------------------+
bool PeSockSendLine(const string line)
{
   if(g_sockHandle == INVALID_HANDLE)
      return false;
   uchar payload[];
   string text = line + "\n";
   int len = StringToCharArray(text, payload, 0, StringLen(text), CP_UTF8);
   if(len <= 0)
      return false;
   int sent = SocketSend(g_sockHandle, payload, (uint)len);
   return (sent == len);
}

//+------------------------------------------------------------------+
//| Polling non-blocking: baca pesan dari server                     |
//+------------------------------------------------------------------+
void PeSockPoll()
{
   if(!PeSockEnabled())
   {
      g_sockChannel = StringLen(g_sockToken) == 0 ? "off" : "http";
      return;
   }
   if(g_sockHandle == INVALID_HANDLE)
   {
      PeSockConnect();
      return;
   }
   uint avail = SocketIsReadable(g_sockHandle);
   if(avail == 0)
   {
      //--- keepalive tiap 30 detik; koneksi mati terdeteksi lewat kegagalan kirim
      uint tick = GetTickCount();
      if(g_sockLastPingTick == 0 || (uint)(tick - g_sockLastPingTick) >= 30000)
      {
         g_sockLastPingTick = tick;
         if(!PeSockSendLine("{\"type\":\"pong\"}"))
            PeSockClose("send failed");
      }
      return;
   }
   uchar data[];
   int read = SocketRead(g_sockHandle, data, avail, 200);
   if(read <= 0)
   {
      PeSockClose("read failed");
      return;
   }
   g_sockBuf += CharArrayToString(data, 0, read, CP_UTF8);
   int pos;
   while((pos = StringFind(g_sockBuf, "\n", 0)) >= 0)
   {
      string line = StringSubstr(g_sockBuf, 0, pos);
      g_sockBuf = StringSubstr(g_sockBuf, pos + 1);
      if(StringLen(line) > 0)
         PeSockDispatch(line);
   }
}

//+------------------------------------------------------------------+
//| Dispatcher pesan server                                          |
//+------------------------------------------------------------------+
void PeSockDispatch(const string line)
{
   string type = PeJsonGetString(line, "type", 0);
   if(type == "command")
   {
      string cmdObj = PeJsonGetObject(line, "command");
      string cmdId = PeJsonGetString(cmdObj, "command_id", 0);
      string cmdType = PeJsonGetString(cmdObj, "type", 0);
      string paramsJson = PeJsonGetObject(cmdObj, "params");
      PeExecuteControlCommand(cmdId, cmdType, true, paramsJson);
   }
   else if(type == "engine_status")
   {
      string engineObj = PeJsonGetObject(line, "engine");
      PeApplyEngineStatus(engineObj);
   }
   else if(type == "context")
   {
      PeApplyServerContext(line);
   }
   else if(type == "ping")
   {
      PeSockSendLine("{\"type\":\"pong\"}");
   }
   else if(type == "welcome")
   {
      PeLog(2, "control socket welcome");
   }
   else if(type == "auth_failed")
   {
      PeLog(0, "control socket auth_failed; token akan diambil ulang di handshake berikutnya");
      g_sockToken = "";
      PeSockClose("auth failed");
   }
}
//+------------------------------------------------------------------+
