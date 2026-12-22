//+------------------------------------------------------------------+
//| PES_Json.mqh                                                     |
//| PREDICTIVE ENGINE - EA Connector v0: JSON builder + mini reader  |
//| Pustaka standar MQL5 saja (tanpa DLL, tanpa #import).            |
//+------------------------------------------------------------------+
#property copyright "PREDICTIVE ENGINE"
#property strict

//--- Escape satu string agar aman dimasukkan ke dalam tanda kutip JSON.
string PeJsonEscape(const string text)
{
   string out = "";
   int len = StringLen(text);
   for(int i = 0; i < len; i++)
   {
      ushort c = StringGetCharacter(text, i);
      if(c == '"')
         out += "\\\"";
      else if(c == '\\')
         out += "\\\\";
      else if(c == '\n')
         out += "\\n";
      else if(c == '\r')
         out += "\\r";
      else if(c == '\t')
         out += "\\t";
      else if(c < 32)
         out += " ";
      else
         out += ShortToString(c);
   }
   return out;
}

//--- String JSON dengan tanda kutip dan escape.
string PeJStr(const string value)
{
   return "\"" + PeJsonEscape(value) + "\"";
}

string PeJBool(const bool value)
{
   return value ? "true" : "false";
}

//--- Angka JSON dengan jumlah desimal tertentu; nilai non-finite diganti 0.
string PeJNum(const double value, const int digits)
{
   if(!MathIsValidNumber(value))
      return "0";
   return DoubleToString(value, digits);
}

//--- Cari posisi setelah titik dua milik key `"key":` mulai dari fromPos.
//--- Mengembalikan -1 bila key tidak ditemukan. Pencocokan harus utuh
//--- (dengan tanda kutip penutup) agar "status" tidak cocok dengan "status_reasons".
int PeFindKey(const string json, const string key, const int fromPos)
{
   string needle = "\"" + key + "\"";
   int nlen = StringLen(needle);
   int total = StringLen(json);
   int pos = fromPos;
   while(pos < total)
   {
      int hit = StringFind(json, needle, pos);
      if(hit < 0)
         return -1;
      int p = hit + nlen;
      while(p < total)
      {
         ushort c = StringGetCharacter(json, p);
         if(c == ' ' || c == '\t' || c == '\r' || c == '\n')
            p++;
         else
            break;
      }
      if(p < total && StringGetCharacter(json, p) == ':')
         return p + 1;
      pos = hit + nlen;
   }
   return -1;
}

//--- Baca string JSON yang dimulai dari pos (mencari kutip pembuka dulu).
//--- endPos menerima posisi setelah kutip penutup.
string PeReadJsonString(const string json, int pos, int &endPos)
{
   int total = StringLen(json);
   while(pos < total && StringGetCharacter(json, pos) != '"')
      pos++;
   if(pos >= total)
   {
      endPos = total;
      return "";
   }
   pos++;
   string out = "";
   while(pos < total)
   {
      ushort c = StringGetCharacter(json, pos);
      if(c == '"')
      {
         endPos = pos + 1;
         return out;
      }
      if(c == '\\' && pos + 1 < total)
      {
         ushort n = StringGetCharacter(json, pos + 1);
         if(n == 'n')
            out += "\n";
         else if(n == 't')
            out += "\t";
         else if(n == 'r')
            out += "\r";
         else
            out += ShortToString(n);
         pos += 2;
         continue;
      }
      out += ShortToString(c);
      pos++;
   }
   endPos = total;
   return out;
}

//--- Baca literal JSON (angka / true / false / null) mulai dari pos.
string PeReadJsonLiteral(const string json, int pos, int &endPos)
{
   int total = StringLen(json);
   while(pos < total)
   {
      ushort c = StringGetCharacter(json, pos);
      if(c == ' ' || c == '\t' || c == '\r' || c == '\n')
         pos++;
      else
         break;
   }
   int start = pos;
   while(pos < total)
   {
      ushort c = StringGetCharacter(json, pos);
      if(c == ',' || c == '}' || c == ']' || c == ' ' || c == '\t' || c == '\r' || c == '\n')
         break;
      pos++;
   }
   endPos = pos;
   return StringSubstr(json, start, pos - start);
}

//--- Ambil nilai string field bernama key. Mengembalikan "" bila tidak ada.
string PeJsonGetString(const string json, const string key, const int fromPos)
{
   int p = PeFindKey(json, key, fromPos);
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
   if(p >= total)
      return "";
   if(StringGetCharacter(json, p) == '"')
   {
      int endPos = p;
      return PeReadJsonString(json, p, endPos);
   }
   int endPos = p;
   return PeReadJsonLiteral(json, p, endPos);
}

//--- Ambil nilai numerik field bernama key. Mengembalikan defaultValue bila tidak ada.
double PeJsonGetNumber(const string json, const string key, const double defaultValue, const int fromPos)
{
   int p = PeFindKey(json, key, fromPos);
   if(p < 0)
      return defaultValue;
   int endPos = p;
   string lit = PeReadJsonLiteral(json, p, endPos);
   if(StringLen(lit) == 0 || lit == "null")
      return defaultValue;
   return StringToDouble(lit);
}

//--- Ringkas array string (mis. reasons) menjadi "a | b | c" maksimal maxItems.
string PeJsonGetStringArray(const string json, const string key, const int maxItems)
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
   p++;
   string out = "";
   int count = 0;
   int depth = 0;
   while(p < total && count < maxItems)
   {
      ushort c = StringGetCharacter(json, p);
      if(c == '"' && depth == 0)
      {
         int endPos = p;
         string item = PeReadJsonString(json, p, endPos);
         if(StringLen(item) > 0)
         {
            if(StringLen(out) > 0)
               out += " | ";
            out += item;
         }
         count++;
         p = endPos;
         continue;
      }
      if(c == '{' || c == '[')
         depth++;
      else if(c == '}' || c == ']')
      {
         if(depth == 0)
            break;
         depth--;
      }
      p++;
   }
   return out;
}

//--- Ambil objek JSON mentah (termasuk kurung kurawal) untuk field bernama key.
string PeJsonGetObject(const string json, const string key)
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
   if(p >= total || StringGetCharacter(json, p) != '{')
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
         else if(c == '{')
            depth++;
         else if(c == '}')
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

//--- Ambil array JSON mentah (termasuk kurung siku) untuk field bernama key.
string PeJsonGetArray(const string json, const string key)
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

//--- Pecah array of objects menjadi potongan "{...}" (top-level).
int PeJsonSplitObjectArray(const string arrayText, string &items[])
{
   ArrayResize(items, 0);
   if(StringLen(arrayText) == 0)
      return 0;
   int total = StringLen(arrayText);
   int p = StringFind(arrayText, "[");
   if(p < 0)
      return 0;
   p++;
   int depth = 0;
   int start = -1;
   bool inStr = false;
   while(p < total)
   {
      ushort c = StringGetCharacter(arrayText, p);
      if(inStr)
      {
         if(c == '\\')
            p++;
         else if(c == '"')
            inStr = false;
         p++;
         continue;
      }
      if(c == '"')
         inStr = true;
      else if(c == '{')
      {
         if(depth == 0)
            start = p;
         depth++;
      }
      else if(c == '}')
      {
         depth--;
         if(depth == 0 && start >= 0)
         {
            int n = ArraySize(items);
            ArrayResize(items, n + 1);
            items[n] = StringSubstr(arrayText, start, p - start + 1);
            start = -1;
         }
      }
      else if(c == ']' && depth == 0)
         break;
      p++;
   }
   return ArraySize(items);
}
