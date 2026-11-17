//+------------------------------------------------------------------+
//| AI_Route.mqh - routes an uploaded EA's entries to the AI bridge   |
//|                                                                   |
//| Included by the platform into a copy of your EA ("<EA>_AI").      |
//| CTrade and OrderSend are replaced: the EA never trades itself.    |
//| Each entry of a strategy the backtest validated (its magic is in  |
//| AIR_ALLOWED) is written as a request file to                      |
//|   Common\Files\<bridge>\ea_requests\*.json                        |
//| The platform engine sizes it with the account policy, applies the |
//| news filter / kill switch and publishes it to the AI bridge EA,   |
//| which opens it with magic AIR_ROUTED[i] (AI range).               |
//| Exits: the AI bridge EA (SL / TP / its exit policy).              |
//+------------------------------------------------------------------+
#ifndef AI_ROUTE_MQH
#define AI_ROUTE_MQH

// AIR_BRIDGE, AIR_EA, AIR_ALLOWED[], AIR_ROUTED[] are defined by the platform before this include.

int AIR_Index(const ulong magic)
{
   for(int i = 0; i < ArraySize(AIR_ALLOWED); i++)
      if(AIR_ALLOWED[i] == magic) return(i);
   return(-1);
}

bool AIR_HasRoutedPosition(const string symbol, const long routed)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong t = PositionGetTicket(i);
      if(t == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) == symbol && PositionGetInteger(POSITION_MAGIC) == routed) return(true);
   }
   return(false);
}

string AIR_Esc(string s)
{
   StringReplace(s, "\\", "/");
   StringReplace(s, "\"", "'");
   return(s);
}

bool AIR_Emit(const string symbol, const bool buy, const double price, const double sl, const double tp,
              const ulong magic, const string comment)
{
   int idx = AIR_Index(magic);
   if(idx < 0) return(false);                                  // strategy not validated: no entry
   long routed = AIR_ROUTED[idx];
   if(AIR_HasRoutedPosition(symbol, routed)) return(false);    // one AI position per strategy and symbol
   static string   last_key[];
   static datetime last_time[];
   string key = symbol + "|" + (string)magic + "|" + (buy ? "B" : "S");
   for(int k = 0; k < ArraySize(last_key); k++)
      if(last_key[k] == key && TimeCurrent() - last_time[k] < 300) return(true);
   int n = ArraySize(last_key);
   ArrayResize(last_key, n + 1);
   ArrayResize(last_time, n + 1);
   last_key[n] = key;
   last_time[n] = TimeCurrent();

   string id = StringFormat("%s_%I64u_%I64d_%d", symbol, magic, (long)TimeCurrent(), MathRand());
   string fn = AIR_BRIDGE + "\\ea_requests\\" + id + ".json";
   int h = FileOpen(fn, FILE_WRITE | FILE_TXT | FILE_COMMON | FILE_ANSI);
   if(h == INVALID_HANDLE) { Print("AI_Route: cannot write ", fn, " err ", GetLastError()); return(false); }
   FileWriteString(h, StringFormat(
      "{\"ea\":\"%s\",\"symbol\":\"%s\",\"direction\":\"%s\",\"price\":%.6f,\"sl\":%.6f,\"tp\":%.6f,"
      "\"magic\":%I64u,\"routed_magic\":%I64d,\"comment\":\"%s\",\"epoch\":%I64d,\"server_time\":%I64d}",
      AIR_Esc(AIR_EA), symbol, buy ? "BUY" : "SELL", price, sl, tp, magic, routed, AIR_Esc(comment),
      (long)TimeGMT(), (long)TimeCurrent()));
   FileClose(h);
   Print("AI_Route: ", buy ? "BUY " : "SELL ", symbol, " magic ", magic, " -> AI bridge request ", id);
   return(true);
}

class CAIRouteTrade : public CTrade
{
public:
   bool Done(const bool ok)
   {
      m_result.retcode = ok ? TRADE_RETCODE_DONE : TRADE_RETCODE_REJECT;
      m_result.order = 0;
      m_result.deal = 0;
      return(ok);
   }
   bool PositionOpen(const string symbol, const ENUM_ORDER_TYPE order_type, const double volume, const double price,
                     const double sl, const double tp, const string comment = "")
   {
      if(order_type != ORDER_TYPE_BUY && order_type != ORDER_TYPE_SELL) return(Done(false));
      return(Done(AIR_Emit(symbol, order_type == ORDER_TYPE_BUY, price, sl, tp, m_magic, comment)));
   }
   bool Buy(const double volume, const string symbol = NULL, double price = 0.0, const double sl = 0.0,
            const double tp = 0.0, const string comment = "")
   {
      string s = (symbol == NULL || symbol == "") ? _Symbol : symbol;
      if(price == 0.0) price = SymbolInfoDouble(s, SYMBOL_ASK);
      return(PositionOpen(s, ORDER_TYPE_BUY, volume, price, sl, tp, comment));
   }
   bool Sell(const double volume, const string symbol = NULL, double price = 0.0, const double sl = 0.0,
             const double tp = 0.0, const string comment = "")
   {
      string s = (symbol == NULL || symbol == "") ? _Symbol : symbol;
      if(price == 0.0) price = SymbolInfoDouble(s, SYMBOL_BID);
      return(PositionOpen(s, ORDER_TYPE_SELL, volume, price, sl, tp, comment));
   }
   // Exits and pending orders are not routed: the AI bridge EA manages its positions.
   bool PositionClose(const ulong ticket, const ulong deviation = ULONG_MAX) { return(Done(true)); }
   bool PositionClose(const string symbol, const ulong deviation = ULONG_MAX) { return(Done(true)); }
   bool PositionClosePartial(const ulong ticket, const double volume, const ulong deviation = ULONG_MAX) { return(Done(true)); }
   bool PositionModify(const ulong ticket, const double sl, const double tp) { return(Done(true)); }
   bool PositionModify(const string symbol, const double sl, const double tp) { return(Done(true)); }
   bool OrderOpen(const string symbol, const ENUM_ORDER_TYPE order_type, const double volume, const double limit_price,
                  const double price, const double sl, const double tp, ENUM_ORDER_TYPE_TIME type_time = ORDER_TIME_GTC,
                  const datetime expiration = 0, const string comment = "") { return(Done(false)); }
};

bool AIR_OrderSend(MqlTradeRequest &req, MqlTradeResult &res)
{
   bool ok = false;
   if(req.action == TRADE_ACTION_DEAL && req.position == 0 && (req.type == ORDER_TYPE_BUY || req.type == ORDER_TYPE_SELL))
      ok = AIR_Emit(req.symbol, req.type == ORDER_TYPE_BUY, req.price, req.sl, req.tp, req.magic, req.comment);
   else if(req.action == TRADE_ACTION_DEAL || req.action == TRADE_ACTION_SLTP)
      ok = true;                                               // exits / modifications: AI bridge EA's job
   res.retcode = ok ? TRADE_RETCODE_DONE : TRADE_RETCODE_REJECT;
   return(ok);
}

#define CTrade CAIRouteTrade
#define OrderSend AIR_OrderSend
#define OrderSendAsync AIR_OrderSend

#endif
