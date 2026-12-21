//+------------------------------------------------------------------+
//| PES_Http.mqh                                                     |
//| PREDICTIVE ENGINE - EA Connector v0: WebRequest wrapper          |
//| Hanya loopback ke engine lokal. URL HARUS didaftarkan di:        |
//|   Tools > Options > Expert Advisors > Allow WebRequest           |
//|   contoh: http://127.0.0.1:8000                                  |
//+------------------------------------------------------------------+
#property copyright "PREDICTIVE ENGINE"
#property strict

//--- Nilai balik positif = kode status HTTP (200/404/409/...).
//--- Nilai balik negatif = error transport (kode GetLastError disimpan di
//--- variabel keluar lastError). 0 = tidak diharapkan.
int PeHttpRequest(const string method,
                  const string url,
                  const string body,
                  string &response,
                  int &lastError,
                  const int timeoutMs = 2000)
{
   response = "";
   lastError = 0;
   char post[];
   if(method == "POST" && StringLen(body) > 0)
      StringToCharArray(body, post, 0, StringLen(body), CP_UTF8);

   char result[];
   string resultHeaders = "";
   string headers = "Content-Type: application/json\r\nAccept: application/json\r\n";

   ResetLastError();
   int code = WebRequest(method, url, headers, timeoutMs, post, result, resultHeaders);
   if(code == -1)
   {
      lastError = GetLastError();
      return -lastError;
   }
   response = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   return code;
}

int PeHttpGet(const string url, string &response, int &lastError, const int timeoutMs = 2000)
{
   return PeHttpRequest("GET", url, "", response, lastError, timeoutMs);
}

int PeHttpPost(const string url, const string body, string &response, int &lastError, const int timeoutMs = 2000)
{
   return PeHttpRequest("POST", url, body, response, lastError, timeoutMs);
}

//--- Pesan error transport yang ramah untuk HUD/log.
string PeHttpErrorText(const int code, const int lastError)
{
   if(code > 0)
      return "HTTP " + IntegerToString(code);
   if(lastError == 4014 || code == -4014)
      return "WebRequest blocked (4014): add the engine URL to Tools > Options > Expert Advisors > Allow WebRequest";
   if(lastError == 4060 || code == -4060)
      return "connection failed (4060): engine offline?";
   if(lastError == 5200 || code == -5200)
      return "invalid URL (5200)";
   if(lastError == 5201 || code == -5201)
      return "failed to send request (" + IntegerToString(lastError) + ")";
   if(lastError == 5202 || code == -5202)
      return "failed to read response (" + IntegerToString(lastError) + ")";
   if(lastError == 5203 || code == -5203)
      return "request timeout (" + IntegerToString(lastError) + ")";
   return "WebRequest error " + IntegerToString(lastError);
}
