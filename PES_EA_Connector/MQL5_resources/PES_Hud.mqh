//+------------------------------------------------------------------+
//| PES_Hud.mqh                                                      |
//| PREDICTIVE ENGINE - EA Connector v0: HUD panel + signal arrows   |
//| Hanya menggambar objek chart. Tidak ada logika trading.          |
//+------------------------------------------------------------------+
#property copyright "PREDICTIVE ENGINE"
#property strict

#define PE_HUD_PREFIX   "PES_HUD_"
#define PE_ARROW_PREFIX "PES_SIG_"

//--- Gambar/refresh panel HUD berupa background + baris teks monospace.
//--- lines & colors adalah array sejajar (satu warna per baris).
void PeHudShow(const string &lines[], const color &colors[], const int corner)
{
   int lineH = 15;
   int boxW = 470;
   int n = ArraySize(lines);
   int boxH = 20 + n * lineH + 4;

   string bg = PE_HUD_PREFIX + "BG";
   if(ObjectFind(0, bg) < 0)
      ObjectCreate(0, bg, OBJ_RECTANGLE_LABEL, 0, 0, 0);
   ObjectSetInteger(0, bg, OBJPROP_CORNER, corner);
   ObjectSetInteger(0, bg, OBJPROP_XDISTANCE, 8);
   ObjectSetInteger(0, bg, OBJPROP_YDISTANCE, 22);
   ObjectSetInteger(0, bg, OBJPROP_XSIZE, boxW);
   ObjectSetInteger(0, bg, OBJPROP_YSIZE, boxH);
   ObjectSetInteger(0, bg, OBJPROP_BGCOLOR, C'16,18,24');
   ObjectSetInteger(0, bg, OBJPROP_COLOR, C'52,58,74');
   ObjectSetInteger(0, bg, OBJPROP_BORDER_TYPE, BORDER_FLAT);
   ObjectSetInteger(0, bg, OBJPROP_BACK, false);
   ObjectSetInteger(0, bg, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, bg, OBJPROP_HIDDEN, true);
   ObjectSetInteger(0, bg, OBJPROP_ZORDER, 0);

   //--- hapus baris lama yang berlebih
   for(int i = n; i < 64; i++)
   {
      string old = PE_HUD_PREFIX + "L" + IntegerToString(i);
      if(ObjectFind(0, old) >= 0)
         ObjectDelete(0, old);
   }

   for(int i = 0; i < n; i++)
   {
      string name = PE_HUD_PREFIX + "L" + IntegerToString(i);
      if(ObjectFind(0, name) < 0)
         ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0);
      ObjectSetInteger(0, name, OBJPROP_CORNER, corner);
      ObjectSetInteger(0, name, OBJPROP_XDISTANCE, 18);
      ObjectSetInteger(0, name, OBJPROP_YDISTANCE, 30 + i * lineH);
      ObjectSetString(0, name, OBJPROP_FONT, "Consolas");
      ObjectSetInteger(0, name, OBJPROP_FONTSIZE, 9);
      ObjectSetInteger(0, name, OBJPROP_COLOR, colors[i]);
      ObjectSetString(0, name, OBJPROP_TEXT, lines[i]);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_BACK, false);
      ObjectSetInteger(0, name, OBJPROP_ZORDER, 1);
   }
   ChartRedraw(0);
}

void PeHudDelete()
{
   ObjectsDeleteAll(0, PE_HUD_PREFIX);
   ChartRedraw(0);
}

//--- Gambar panah untuk sinyal BUY/SELL baru (sekali per id unik).
void PeDrawSignalArrow(const bool isBuy, const datetime barTime, const double price, const string tag)
{
   string name = PE_ARROW_PREFIX + tag;
   if(ObjectFind(0, name) >= 0)
      return;
   ENUM_OBJECT kind = isBuy ? OBJ_ARROW_UP : OBJ_ARROW_DOWN;
   if(!ObjectCreate(0, name, kind, 0, barTime, price))
      return;
   ObjectSetInteger(0, name, OBJPROP_COLOR, isBuy ? clrLime : clrTomato);
   ObjectSetInteger(0, name, OBJPROP_WIDTH, 2);
   ObjectSetInteger(0, name, OBJPROP_ARROWCODE, isBuy ? 233 : 234);
   ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   ChartRedraw(0);
}

void PeDeleteSignalArrows()
{
   ObjectsDeleteAll(0, PE_ARROW_PREFIX);
   ChartRedraw(0);
}
