//+------------------------------------------------------------------+
//| PES_Snapshot.mqh                                                 |
//| PREDICTIVE ENGINE - EA Connector v0: snapshot builder            |
//| Membaca terminal, akun, simbol, chart, indikator, dan posisi.   |
//| Hanya fungsi baca (read-only). Tidak ada kode trading di sini.   |
//+------------------------------------------------------------------+
#property copyright "PREDICTIVE ENGINE"
#property strict

#define PE_EA_VERSION "1.0.0"
#define PE_SCHEMA_VERSION "1.0.0"

struct PeIndicatorSpec
{
   string name;
   string id;
   string timeframe;
   string kind;
   int    buffer;
   int    period;
   int    fast;
   int    slow;
   int    signal;
   double deviation;
};

PeIndicatorSpec  g_peIndSpecs[];
int              g_peIndHandles[];
ENUM_TIMEFRAMES  g_peIndTFs[];

//--- ---------------------------------------------------------------- helpers
string PeIsoUtc(const datetime t)
{
   MqlDateTime d;
   TimeToStruct(t, d);
   return StringFormat("%04d-%02d-%02dT%02d:%02d:%02dZ", d.year, d.month, d.day, d.hour, d.min, d.sec);
}

string PeIsoLocal(const datetime t)
{
   MqlDateTime d;
   TimeToStruct(t, d);
   return StringFormat("%04d-%02d-%02dT%02d:%02d:%02d", d.year, d.month, d.day, d.hour, d.min, d.sec);
}

ENUM_TIMEFRAMES PeTfFromString(const string tf)
{
   if(tf == "M5")  return PERIOD_M5;
   if(tf == "M15") return PERIOD_M15;
   if(tf == "M30") return PERIOD_M30;
   if(tf == "H1")  return PERIOD_H1;
   if(tf == "H4")  return PERIOD_H4;
   if(tf == "D1")  return PERIOD_D1;
   return PERIOD_CURRENT;
}

string PeTfToString(const ENUM_TIMEFRAMES tf)
{
   if(tf == PERIOD_M5)  return "M5";
   if(tf == PERIOD_M15) return "M15";
   if(tf == PERIOD_M30) return "M30";
   if(tf == PERIOD_H1)  return "H1";
   if(tf == PERIOD_H4)  return "H4";
   if(tf == PERIOD_D1)  return "D1";
   return "";
}

//--- SHA-256 hex dari login akun (login asli tidak pernah dikirim).
string PeSha256Hex(const string text)
{
   uchar data[];
   int n = StringToCharArray(text, data, 0, StringLen(text), CP_UTF8);
   if(n > 0 && ArraySize(data) == n + 1 && data[n] == 0)
      ArrayResize(data, n);
   uchar key[1];
   key[0] = 0;
   uchar digest[];
   if(!CryptEncode(CRYPT_HASH_SHA256, data, key, digest))
      return "";
   string hex = "";
   for(int i = 0; i < ArraySize(digest); i++)
      hex += StringFormat("%02x", digest[i]);
   return "sha256:" + hex;
}

//--- Ambil teks array mentah "[...]" untuk field bernama key.
string PeJsonGetArrayRaw(const string json, const string key)
{
   int p = PeFindKey(json, key, 0);
   if(p < 0)
      return "";
   int total = StringLen(json);
   while(p < total)
   {
      ushort c = StringGetCharacter(json, p);
      if(c == ' ' || c == '\t' || c == '\r' || c == '\n')
         p++;
      else
         break;
   }
   if(p >= total || StringGetCharacter(json, p) != '[')
      return "";
   int depth = 0;
   int start = p;
   bool inStr = false;
   while(p < total)
   {
      ushort c = StringGetCharacter(json, p);
      if(inStr)
      {
         if(c == '\\')
            p++;
         else if(c == '"')
            inStr = false;
      }
      else
      {
         if(c == '"')
            inStr = true;
         else if(c == '[')
            depth++;
         else if(c == ']')
         {
            depth--;
            if(depth == 0)
               return StringSubstr(json, start, p - start + 1);
         }
      }
      p++;
   }
   return "";
}

void PeReleaseIndicators()
{
   for(int i = 0; i < ArraySize(g_peIndHandles); i++)
   {
      if(g_peIndHandles[i] != INVALID_HANDLE)
         IndicatorRelease(g_peIndHandles[i]);
   }
   ArrayResize(g_peIndSpecs, 0);
   ArrayResize(g_peIndHandles, 0);
   ArrayResize(g_peIndTFs, 0);
}

int PeCreateHandle(PeIndicatorSpec &spec)
{
   ENUM_TIMEFRAMES tf = g_peIndTFs[ArraySize(g_peIndTFs) - 1];
   string kind = spec.kind;
   StringToLower(kind);
   if(kind == "rsi")
      return iRSI(_Symbol, tf, spec.period, PRICE_CLOSE);
   if(kind == "atr")
      return iATR(_Symbol, tf, spec.period);
   if(kind == "ema")
      return iMA(_Symbol, tf, spec.period, 0, MODE_EMA, PRICE_CLOSE);
   if(kind == "sma")
      return iMA(_Symbol, tf, spec.period, 0, MODE_SMA, PRICE_CLOSE);
   if(kind == "macd")
      return iMACD(_Symbol, tf, spec.fast, spec.slow, spec.signal, PRICE_CLOSE);
   if(kind == "bb" || kind == "bollinger" || kind == "bands")
      return iBands(_Symbol, tf, spec.period, spec.deviation, 0, PRICE_CLOSE);
   if(kind == "adx")
      return iADX(_Symbol, tf, spec.period);
   if(kind == "stoch" || kind == "stochastic")
      return iStochastic(_Symbol, tf, spec.period, spec.fast, spec.slow, MODE_SMA, STO_LOWHIGH);
   return INVALID_HANDLE;
}

void PeAddIndicatorSpec(const string name,
                        const string id,
                        const string timeframe,
                        const string kind,
                        const int buffer,
                        const int period,
                        const int fast,
                        const int slow,
                        const int signalPeriod,
                        const double deviation)
{
   PeIndicatorSpec spec;
   spec.name = name;
   spec.id = id;
   spec.timeframe = timeframe;
   spec.kind = kind;
   spec.buffer = buffer;
   spec.period = period;
   spec.fast = fast;
   spec.slow = slow;
   spec.signal = signalPeriod;
   spec.deviation = deviation;

   int n = ArraySize(g_peIndSpecs);
   ArrayResize(g_peIndSpecs, n + 1);
   g_peIndSpecs[n] = spec;
   ArrayResize(g_peIndTFs, n + 1);
   g_peIndTFs[n] = PeTfFromString(timeframe);
   if(g_peIndTFs[n] == PERIOD_CURRENT)
      g_peIndTFs[n] = _Period;
   ArrayResize(g_peIndHandles, n + 1);
   g_peIndHandles[n] = PeCreateHandle(spec);
}

//--- Daftar indikator default tertanam (dipakai hanya bila GET /api/v1/ea/config gagal).
void PeLoadDefaultIndicators(const string chartTf)
{
   PeAddIndicatorSpec("RSI(14)", "rsi", chartTf, "rsi", 0, 14, 0, 0, 0, 0);
   PeAddIndicatorSpec("ATR(14)", "atr", chartTf, "atr", 0, 14, 0, 0, 0, 0);
   PeAddIndicatorSpec("EMA(50)", "ema_50", chartTf, "ema", 0, 50, 0, 0, 0, 0);
   PeAddIndicatorSpec("SMA(200)", "sma_200", chartTf, "sma", 0, 200, 0, 0, 0, 0);
   PeAddIndicatorSpec("MACD(12,26,9) MAIN", "macd_main", chartTf, "macd", 0, 0, 12, 26, 9, 0);
   PeAddIndicatorSpec("MACD(12,26,9) SIGNAL", "macd_signal", chartTf, "macd", 1, 0, 12, 26, 9, 0);
   PeAddIndicatorSpec("Bollinger(20,2) UPPER", "bb_upper", chartTf, "bb", 1, 20, 0, 0, 0, 2.0);
   PeAddIndicatorSpec("Bollinger(20,2) MIDDLE", "bb_middle", chartTf, "bb", 0, 20, 0, 0, 0, 2.0);
   PeAddIndicatorSpec("Bollinger(20,2) LOWER", "bb_lower", chartTf, "bb", 2, 20, 0, 0, 0, 2.0);
   PeAddIndicatorSpec("ADX(14)", "adx_14", chartTf, "adx", 0, 14, 0, 0, 0, 0);
}

//--- Inisialisasi indikator dari respons GET /api/v1/ea/config.
//--- configOk=false berarti engine tidak terjangkau -> pakai daftar default.
void PeInitIndicators(const string configJson, const bool configOk, const string chartTf)
{
   PeReleaseIndicators();
   if(!configOk)
   {
      PeLoadDefaultIndicators(chartTf);
      return;
   }
   string raw = PeJsonGetArrayRaw(configJson, "indicators");
   string items[];
   int count = PeJsonSplitObjectArray(raw, items);
   for(int i = 0; i < count; i++)
   {
      string item = items[i];
      string id = PeJsonGetString(item, "id", 0);
      string name = PeJsonGetString(item, "name", 0);
      string tf = PeJsonGetString(item, "timeframe", 0);
      string kind = PeJsonGetString(item, "kind", 0);
      if(StringLen(id) == 0)
         continue;
      if(StringLen(name) == 0)
         name = id;
      if(StringLen(tf) == 0)
         tf = chartTf;
      if(StringLen(kind) == 0)
         kind = id;
      int buffer = (int)PeJsonGetNumber(item, "buffer", 0, 0);
      int period = (int)PeJsonGetNumber(item, "period", 14, 0);
      int fast = (int)PeJsonGetNumber(item, "fast", 12, 0);
      int slow = (int)PeJsonGetNumber(item, "slow", 26, 0);
      int sig = (int)PeJsonGetNumber(item, "signal", 9, 0);
      double dev = PeJsonGetNumber(item, "deviation", 2.0, 0);
      PeAddIndicatorSpec(name, id, tf, kind, buffer, period, fast, slow, sig, dev);
   }
}

//--- ------------------------------------------------------------------ snapshot
string PeBuildSnapshot(const string eaVersion, const int gmtOffsetMinutes)
{
   int gmtShift = gmtOffsetMinutes * 60;
   datetime gmtNow = TimeGMT();
   datetime serverNow = TimeTradeServer();
   string chartTf = PeTfToString((ENUM_TIMEFRAMES)_Period);

   string s = "{";
   s += "\"schema_version\":" + PeJStr(PE_SCHEMA_VERSION);
   s += ",\"ea_version\":" + PeJStr(eaVersion);
   s += ",\"sent_utc\":" + PeJStr(PeIsoUtc(gmtNow));

   //--- terminal
   s += ",\"terminal\":{";
   s += "\"company\":" + PeJStr(TerminalInfoString(TERMINAL_COMPANY));
   s += ",\"name\":" + PeJStr(TerminalInfoString(TERMINAL_NAME));
   s += ",\"build\":" + IntegerToString((int)TerminalInfoInteger(TERMINAL_BUILD));
   s += ",\"language\":" + PeJStr(TerminalInfoString(TERMINAL_LANGUAGE));
   s += ",\"connected\":" + PeJBool((bool)TerminalInfoInteger(TERMINAL_CONNECTED));
   s += ",\"trade_allowed\":" + PeJBool((bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED));
   s += ",\"server_time\":" + PeJStr(PeIsoLocal(serverNow));
   s += ",\"gmt_offset_minutes\":" + IntegerToString(gmtOffsetMinutes);
   s += ",\"dst_active\":" + PeJBool(TimeDaylightSavings() != 0);
   s += "}";

   //--- account (login hanya dikirim sebagai hash SHA-256)
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string loginHash = PeSha256Hex(IntegerToString(login));
   if(StringLen(loginHash) < 10)
      loginHash = "sha256:0000000000000000000000000000000000000000000000000000000000000000";
   string tradeMode = "unknown";
   long tm = AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(tm == ACCOUNT_TRADE_MODE_DEMO)
      tradeMode = "demo";
   else if(tm == ACCOUNT_TRADE_MODE_CONTEST)
      tradeMode = "contest";
   else if(tm == ACCOUNT_TRADE_MODE_REAL)
      tradeMode = "real";
   string ccy = AccountInfoString(ACCOUNT_CURRENCY);
   StringToUpper(ccy);
   if(StringLen(ccy) != 3)
      ccy = "USD";
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double ddPct = 0.0;
   if(balance > 0 && equity < balance)
      ddPct = (balance - equity) / balance * 100.0;
   if(ddPct < 0)
      ddPct = 0;
   if(ddPct > 100)
      ddPct = 100;
   double marginLevel = AccountInfoDouble(ACCOUNT_MARGIN_LEVEL);
   if(marginLevel < 0)
      marginLevel = 0;

   s += ",\"account\":{";
   s += "\"login_hash\":" + PeJStr(loginHash);
   s += ",\"trade_mode\":" + PeJStr(tradeMode);
   s += ",\"currency\":" + PeJStr(ccy);
   s += ",\"leverage\":" + IntegerToString((int)AccountInfoInteger(ACCOUNT_LEVERAGE));
   s += ",\"balance\":" + PeJNum(balance, 2);
   s += ",\"equity\":" + PeJNum(equity, 2);
   s += ",\"margin\":" + PeJNum(MathMax(0, AccountInfoDouble(ACCOUNT_MARGIN)), 2);
   s += ",\"free_margin\":" + PeJNum(AccountInfoDouble(ACCOUNT_MARGIN_FREE), 2);
   s += ",\"margin_level\":" + PeJNum(marginLevel, 2);
   s += ",\"profit\":" + PeJNum(AccountInfoDouble(ACCOUNT_PROFIT), 2);
   s += ",\"positions_count\":" + IntegerToString(PositionsTotal());
   s += ",\"orders_count\":" + IntegerToString(OrdersTotal());
   s += ",\"drawdown_pct\":" + PeJNum(ddPct, 2);
   s += "}";

   //--- symbol
   string swapMode = "unknown";
   long sm = SymbolInfoInteger(_Symbol, SYMBOL_SWAP_MODE);
   if(sm == SYMBOL_SWAP_MODE_DISABLED)
      swapMode = "disabled";
   else if(sm == SYMBOL_SWAP_MODE_POINTS)
      swapMode = "points";
   else if(sm == SYMBOL_SWAP_MODE_CURRENCY_SYMBOL)
      swapMode = "base_currency";
   else if(sm == SYMBOL_SWAP_MODE_CURRENCY_MARGIN)
      swapMode = "margin_currency";
   string symTradeMode = "disabled";
   long stm = SymbolInfoInteger(_Symbol, SYMBOL_TRADE_MODE);
   if(stm == SYMBOL_TRADE_MODE_LONGONLY)
      symTradeMode = "long_only";
   else if(stm == SYMBOL_TRADE_MODE_SHORTONLY)
      symTradeMode = "short_only";
   else if(stm == SYMBOL_TRADE_MODE_CLOSEONLY)
      symTradeMode = "close_only";
   else if(stm == SYMBOL_TRADE_MODE_FULL)
      symTradeMode = "full";

   s += ",\"symbol\":{";
   s += "\"name\":" + PeJStr(_Symbol);
   s += ",\"path\":" + PeJStr(SymbolInfoString(_Symbol, SYMBOL_PATH));
   s += ",\"digits\":" + IntegerToString((int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS));
   s += ",\"point\":" + PeJNum(SymbolInfoDouble(_Symbol, SYMBOL_POINT), 10);
   s += ",\"tick_size\":" + PeJNum(SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE), 10);
   s += ",\"tick_value\":" + PeJNum(SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE), 6);
   s += ",\"contract_size\":" + PeJNum(SymbolInfoDouble(_Symbol, SYMBOL_TRADE_CONTRACT_SIZE), 2);
   s += ",\"spread_points\":" + IntegerToString((int)SymbolInfoInteger(_Symbol, SYMBOL_SPREAD));
   s += ",\"spread_float\":" + PeJBool((bool)SymbolInfoInteger(_Symbol, SYMBOL_SPREAD_FLOAT));
   s += ",\"swap_long\":" + PeJNum(SymbolInfoDouble(_Symbol, SYMBOL_SWAP_LONG), 4);
   s += ",\"swap_short\":" + PeJNum(SymbolInfoDouble(_Symbol, SYMBOL_SWAP_SHORT), 4);
   s += ",\"swap_mode\":" + PeJStr(swapMode);
   s += ",\"stops_level_points\":" + IntegerToString((int)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL));
   s += ",\"freeze_level_points\":" + IntegerToString((int)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_FREEZE_LEVEL));
   s += ",\"trade_mode\":" + PeJStr(symTradeMode);
   s += ",\"sessions_trade\":[";
   bool firstSession = true;
   for(int day = 0; day <= 6; day++)
   {
      for(int idx = 0; idx < 8; idx++)
      {
         datetime fromT = 0;
         datetime toT = 0;
         if(!SymbolInfoSessionTrade(_Symbol, (ENUM_DAY_OF_WEEK)day, idx, fromT, toT))
            break;
         int fromMin = (int)(fromT / 60);
         int toMin = (int)(toT / 60);
         if(toMin > 1439)
            toMin = 1439;
         if(fromMin < 0)
            fromMin = 0;
         if(fromMin > 1439)
            fromMin = 1439;
         if(!firstSession)
            s += ",";
         firstSession = false;
         s += "{\"day\":" + IntegerToString(day) + ",\"from_min\":" + IntegerToString(fromMin) + ",\"to_min\":" + IntegerToString(toMin) + "}";
      }
   }
   s += "]}";

   //--- chart
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   datetime barOpenServer = iTime(_Symbol, (ENUM_TIMEFRAMES)_Period, 0);
   datetime barOpenUtc = barOpenServer - gmtShift;
   double o = 0, h = 0, l = 0, c = 0;
   long tickVol = 0;
   int barSpread = 0;
   MqlRates rates[];
   ArraySetAsSeries(rates, true);
   if(CopyRates(_Symbol, (ENUM_TIMEFRAMES)_Period, 0, 1, rates) == 1)
   {
      o = rates[0].open;
      h = rates[0].high;
      l = rates[0].low;
      c = rates[0].close;
      tickVol = (long)rates[0].tick_volume;
      barSpread = (int)rates[0].spread;
   }
   int digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   s += ",\"chart\":{";
   s += "\"timeframe\":" + PeJStr(chartTf);
   s += ",\"bid\":" + PeJNum(bid, digits);
   s += ",\"ask\":" + PeJNum(ask, digits);
   s += ",\"bar_open_utc\":" + PeJStr(PeIsoUtc(barOpenUtc));
   s += ",\"current_bar\":{";
   s += "\"o\":" + PeJNum(o, digits);
   s += ",\"h\":" + PeJNum(h, digits);
   s += ",\"l\":" + PeJNum(l, digits);
   s += ",\"c\":" + PeJNum(c, digits);
   s += ",\"tick_volume\":" + IntegerToString(tickVol);
   s += ",\"spread\":" + IntegerToString(barSpread);
   s += "}}";

   //--- indicators
   s += ",\"indicators\":[";
   bool firstInd = true;
   for(int i = 0; i < ArraySize(g_peIndSpecs); i++)
   {
      int handle = g_peIndHandles[i];
      if(handle == INVALID_HANDLE)
         continue;
      double buf[];
      if(CopyBuffer(handle, g_peIndSpecs[i].buffer, 0, 1, buf) != 1)
         continue;
      if(!MathIsValidNumber(buf[0]))
         continue;
      datetime tServer = iTime(_Symbol, g_peIndTFs[i], 0);
      if(tServer <= 0)
         tServer = serverNow;
      if(!firstInd)
         s += ",";
      firstInd = false;
      s += "{";
      s += "\"name\":" + PeJStr(g_peIndSpecs[i].name);
      s += ",\"id\":" + PeJStr(g_peIndSpecs[i].id);
      s += ",\"timeframe\":" + PeJStr(g_peIndSpecs[i].timeframe);
      s += ",\"buffer\":" + IntegerToString(g_peIndSpecs[i].buffer);
      s += ",\"t\":" + PeJStr(PeIsoUtc(tServer - gmtShift));
      s += ",\"v\":" + PeJNum(buf[0], 6);
      s += "}";
   }
   s += "]";

   //--- positions (daftar baca saja; EA tidak membuka/menutup posisi)
   s += ",\"positions\":[";
   bool firstPos = true;
   for(int i = 0; i < PositionsTotal(); i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      string psym = PositionGetString(POSITION_SYMBOL);
      long ptype = PositionGetInteger(POSITION_TYPE);
      string ptypeStr = (ptype == POSITION_TYPE_BUY) ? "buy" : "sell";
      int pdigits = (int)SymbolInfoInteger(psym, SYMBOL_DIGITS);
      if(pdigits <= 0)
         pdigits = digits;
      datetime openServer = (datetime)PositionGetInteger(POSITION_TIME);
      if(!firstPos)
         s += ",";
      firstPos = false;
      s += "{";
      s += "\"ticket\":" + IntegerToString((long)ticket);
      s += ",\"symbol\":" + PeJStr(psym);
      s += ",\"type\":" + PeJStr(ptypeStr);
      s += ",\"volume\":" + PeJNum(PositionGetDouble(POSITION_VOLUME), 4);
      s += ",\"open_price\":" + PeJNum(PositionGetDouble(POSITION_PRICE_OPEN), pdigits);
      s += ",\"open_time_utc\":" + PeJStr(PeIsoUtc(openServer - gmtShift));
      s += ",\"sl\":" + PeJNum(PositionGetDouble(POSITION_SL), pdigits);
      s += ",\"tp\":" + PeJNum(PositionGetDouble(POSITION_TP), pdigits);
      s += ",\"price_current\":" + PeJNum(PositionGetDouble(POSITION_PRICE_CURRENT), pdigits);
      s += ",\"profit\":" + PeJNum(PositionGetDouble(POSITION_PROFIT), 2);
      s += ",\"swap\":" + PeJNum(PositionGetDouble(POSITION_SWAP), 2);
      s += "}";
   }
   s += "]";

   //--- commission estimate: EA v0 tidak membaca deal history -> known=false
   s += ",\"commission_estimate\":{\"known\":false,\"per_lot_round_turn\":null,\"source\":\"no_deal_history\"}";
   s += "}";
   return s;
}
