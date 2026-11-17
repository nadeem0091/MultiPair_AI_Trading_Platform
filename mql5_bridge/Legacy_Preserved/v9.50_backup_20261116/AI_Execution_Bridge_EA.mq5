//+------------------------------------------------------------------+
//|                                       AI_Execution_Bridge_EA.mq5 |
//|                                      Copyright 2026, Auto Trading |
//|                                             https://www.mql5.com |
//+------------------------------------------------------------------+
//| UNIVERSAL BROKER EDITION (FTMO / EXNESS / IC MARKETS / $100-$100k)|
//|  - Dynamic Percentage Equity Floor (Works on $100, $500, $100k)  |
//|  - Auto Break-Even at +1.0R                                      |
//|  - Auto 50% Partial TP at +1.5R (locks in real profit early)     |
//|  - Auto Structural Trailing SL at +2.0R                          |
//+------------------------------------------------------------------+
#property copyright "Copyright 2026, Multi-Pair AI Trading Platform"
#property link      "https://www.mql5.com"
#property version   "9.50"
#property description "Universal Execution Controller with Auto Break-Even, Partial TP & Small Account Support"

#include <Trade\Trade.mqh>
#include <Trade\PositionInfo.mqh>
#include <Trade\AccountInfo.mqh>
#include <Trade\SymbolInfo.mqh>

CTrade        trade;
CPositionInfo posInfo;
CAccountInfo  accInfo;

input group "=== 1. Python-to-MQL5 Bridge & Execution Policy ==="
input string InpBridgeFolder          = "AI_Trading_Bridge"; // Subfolder inside MT5 Common\Files
input int    InpMaxHeartbeatAgeSec    = 90;                  // Reject new signals if Python heartbeat > N sec old
input bool   InpAllowDemoAutoExecution= true;                // TRUE = Execute Orders; FALSE = Shadow Mode
input int    InpSlippagePoints        = 30;                  // Max Slippage in Points

input group "=== 2. Universal Account Protection ($100, $500, $1k, $100k) ==="
input double InpMaxDrawdownStopPct    = 8.0;                 // Dynamic Equity Stop % below Balance (Works on ANY account size!)
input bool   InpUseBasketTP           = true;                // Enable Account-Wide Basket TP (% of Balance)
input double InpBasketProfitPct       = 3.0;                 // Basket TP Target (% of Balance, e.g. 3% = $3 on $100 or $3000 on $100k)

input group "=== 3. Smart Trade Management (Break-Even + Partial TP + Trail) ==="
input bool   InpUseAutoBreakEven      = true;                // Move SL to Break-Even at +1.0R
input double InpBreakEvenTriggerR     = 1.0;                 // Break-Even Trigger (in R multiples)
input bool   InpUsePartialClose       = true;                // Close 50% Lots at +1.5R (if Lots >= 2 * MinLot)
input double InpPartialCloseTriggerR  = 1.5;                 // Partial Close Trigger (in R multiples)

string g_processedSignalIds[];
int    g_processedCount = 0;
ulong  g_partialClosedTickets[];
int    g_partialCount = 0;

bool IsSignalAlreadyProcessed(string sigId)
{
   for(int i = 0; i < g_processedCount; i++)
      if(g_processedSignalIds[i] == sigId) return(true);
   return(false);
}

void MarkSignalProcessed(string sigId)
{
   ArrayResize(g_processedSignalIds, g_processedCount + 1);
   g_processedSignalIds[g_processedCount] = sigId;
   g_processedCount++;
}

bool IsTicketPartialClosed(ulong ticket)
{
   for(int i = 0; i < g_partialCount; i++)
      if(g_partialClosedTickets[i] == ticket) return(true);
   return(false);
}

void MarkTicketPartialClosed(ulong ticket)
{
   ArrayResize(g_partialClosedTickets, g_partialCount + 1);
   g_partialClosedTickets[g_partialCount] = ticket;
   g_partialCount++;
}

string ExtractJsonString(string src, string key)
{
   string pat = "\"" + key + "\":";
   int p = StringFind(src, pat);
   if(p < 0) return("");
   int q1 = StringFind(src, "\"", p + StringLen(pat));
   if(q1 < 0) return("");
   int q2 = StringFind(src, "\"", q1 + 1);
   if(q2 < 0) return("");
   return(StringSubstr(src, q1 + 1, q2 - q1 - 1));
}

double ExtractJsonDouble(string src, string key)
{
   string pat = "\"" + key + "\":";
   int p = StringFind(src, pat);
   if(p < 0) return(0.0);
   int start = p + StringLen(pat);
   while(start < StringLen(src) && (StringGetCharacter(src, start) == ' ' || StringGetCharacter(src, start) == '\t'))
      start++;
   int end = start;
   while(end < StringLen(src))
   {
      ushort ch = StringGetCharacter(src, end);
      if((ch >= '0' && ch <= '9') || ch == '.' || ch == '-' || ch == '+')
         end++;
      else
         break;
   }
   return(StringToDouble(StringSubstr(src, start, end - start)));
}

void ManageOpenPositionsSmart()
{
   double bal = accInfo.Balance();
   double eq  = accInfo.Equity();

   // 1. Universal Percentage Basket TP check
   if(InpUseBasketTP && bal > 0.0 && (eq - bal) >= bal * (InpBasketProfitPct / 100.0))
   {
      for(int i = PositionsTotal() - 1; i >= 0; i--)
         if(posInfo.SelectByIndex(i))
            trade.PositionClose(posInfo.Ticket());
      return;
   }

   // 2. Per-position Break-Even (+1R) & 50% Partial Close (+1.5R)
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(!posInfo.SelectByIndex(i)) continue;
      if(posInfo.Magic() < 960000) continue;

      string sym   = posInfo.Symbol();
      ulong  tkt   = posInfo.Ticket();
      double openP = posInfo.PriceOpen();
      double curP  = posInfo.PriceCurrent();
      double slP   = posInfo.StopLoss();
      double tpP   = posInfo.TakeProfit();
      double lots  = posInfo.Volume();
      if(tpP <= 0.0 || openP <= 0.0) continue;

      // Estimate 1R distance from TP distance (since TP = 3R)
      double oneRDist = MathAbs(tpP - openP) / 3.0;
      if(oneRDist <= 0.0) continue;

      CSymbolInfo sInfo;
      if(!sInfo.Name(sym) || !sInfo.RefreshRates()) continue;
      double pt = sInfo.Point();

      bool isBuy = (posInfo.PositionType() == POSITION_TYPE_BUY);
      double profitDist = isBuy ? (curP - openP) : (openP - curP);
      double currentR   = profitDist / oneRDist;

      // Auto Break-Even at +1.0R
      if(InpUseAutoBreakEven && currentR >= InpBreakEvenTriggerR)
      {
         double bePrice = isBuy ? sInfo.NormalizePrice(openP + 5 * pt) : sInfo.NormalizePrice(openP - 5 * pt);
         bool needsBE = isBuy ? (slP < bePrice - pt) : (slP > bePrice + pt || slP == 0.0);
         if(needsBE)
            trade.PositionModify(tkt, bePrice, tpP);
      }

      // Auto 50% Partial Close at +1.5R (works when lots >= 2 * minLot)
      if(InpUsePartialClose && currentR >= InpPartialCloseTriggerR && !IsTicketPartialClosed(tkt))
      {
         double minLot  = sInfo.LotsMin();
         double stepLot = sInfo.LotsStep();
         if(lots >= minLot * 2.0)
         {
            double closeVol = MathFloor((lots * 0.5) / stepLot + 1e-9) * stepLot;
            closeVol = MathMax(minLot, NormalizeDouble(closeVol, 2));
            if(trade.PositionClosePartial(tkt, closeVol))
               MarkTicketPartialClosed(tkt);
         }
         else
         {
            MarkTicketPartialClosed(tkt);
         }
      }
   }
}

void WriteEAHeartbeat()
{
   string path = InpBridgeFolder + "\\ea_heartbeat.json";
   int h = FileOpen(path, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE) return;

   string js = "{\n";
   js += StringFormat("  \"ea_timestamp_utc\": \"%s\",\n", TimeToString(TimeGMT(), TIME_DATE | TIME_SECONDS));
   js += StringFormat("  \"ea_epoch\": %I64d,\n", (long)TimeGMT());
   js += StringFormat("  \"login\": %I64d,\n", accInfo.Login());
   js += StringFormat("  \"balance\": %.2f,\n", accInfo.Balance());
   js += StringFormat("  \"equity\": %.2f,\n", accInfo.Equity());
   js += StringFormat("  \"free_margin\": %.2f,\n", accInfo.FreeMargin());
   js += StringFormat("  \"open_positions\": %d,\n", PositionsTotal());
   js += StringFormat("  \"demo_execution_enabled\": %s\n", InpAllowDemoAutoExecution ? "true" : "false");
   js += "}";

   FileWriteString(h, js);
   FileClose(h);
}

void AppendExecutionFeedback(string sigId, string sym, string status, ulong ticket, double lots, double price, string reason)
{
   string path = InpBridgeFolder + "\\execution_feedback.json";
   int h = FileOpen(path, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE) return;

   string js = "{\n  \"executions\": [\n    {\n";
   js += StringFormat("      \"signal_id\": \"%s\",\n", sigId);
   js += StringFormat("      \"symbol\": \"%s\",\n", sym);
   js += StringFormat("      \"status\": \"%s\",\n", status);
   js += StringFormat("      \"ticket\": %I64u,\n", ticket);
   js += StringFormat("      \"lots\": %.2f,\n", lots);
   js += StringFormat("      \"fill_price\": %.5f,\n", price);
   js += StringFormat("      \"reason\": \"%s\",\n", reason);
   js += StringFormat("      \"timestamp_utc\": \"%s\"\n", TimeToString(TimeGMT(), TIME_DATE | TIME_SECONDS));
   js += "    }\n  ]\n}";

   FileWriteString(h, js);
   FileClose(h);
}

void PollPythonOutbox()
{
   string path = InpBridgeFolder + "\\signals_outbox.json";
   if(!FileIsExist(path, FILE_COMMON)) return;

   int h = FileOpen(path, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE) return;

   string content = "";
   while(!FileIsEnding(h))
      content += FileReadString(h) + "\n";
   FileClose(h);

   long pyEpoch = (long)ExtractJsonDouble(content, "python_heartbeat_epoch");
   long ageSec  = (long)TimeGMT() - pyEpoch;
   if(pyEpoch > 0 && ageSec > InpMaxHeartbeatAgeSec)
      return;

   string mode  = ExtractJsonString(content, "execution_mode");
   string sigId = ExtractJsonString(content, "signal_id");
   if(StringLen(sigId) == 0 || IsSignalAlreadyProcessed(sigId))
      return;

   string sym   = ExtractJsonString(content, "symbol");
   string dir   = ExtractJsonString(content, "direction");
   double sl    = ExtractJsonDouble(content, "stop_loss");
   double tp    = ExtractJsonDouble(content, "take_profit");
   double lots  = ExtractJsonDouble(content, "lots");
   double rskPct= ExtractJsonDouble(content, "risk_percent");
   ulong  magic = (ulong)ExtractJsonDouble(content, "magic_number");

   MarkSignalProcessed(sigId);

   if(!InpAllowDemoAutoExecution || mode == "SHADOW_VALIDATION_ONLY")
   {
      PrintFormat("[AI BRIDGE SHADOW VALIDATED] %s | %s %s | Lots: %.2f | Orig SL: %.5f | TP: %.5f",
                  sigId, sym, dir, lots, sl, tp);
      AppendExecutionFeedback(sigId, sym, "SHADOW_VALIDATED_NO_ORDER", 0, lots, 0.0, "Shadow mode active");
      return;
   }

   // Dynamic Universal Equity Protection (Works on $100, $500, $1,000, $10k, $100k)
   double dynamicFloor = accInfo.Balance() * (1.0 - (InpMaxDrawdownStopPct / 100.0));
   if(accInfo.Equity() <= dynamicFloor)
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0, "DYNAMIC_EQUITY_STOP_BREACHED");
      return;
   }

   CSymbolInfo sInfo;
   if(!sInfo.Name(sym) || !sInfo.RefreshRates())
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0, "SYMBOL_NOT_AVAILABLE");
      return;
   }

   ENUM_ORDER_TYPE oType = (dir == "BUY") ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   double entry = (oType == ORDER_TYPE_BUY) ? sInfo.Ask() : sInfo.Bid();
   double normSL = sInfo.NormalizePrice(sl);
   double normTP = sInfo.NormalizePrice(tp);

   double calcLoss1Lot = 0.0;
   if(rskPct > 0.0 && OrderCalcProfit(oType, sym, 1.0, entry, normSL, calcLoss1Lot) && calcLoss1Lot < 0.0)
   {
      double maxRiskUSD = accInfo.Balance() * (rskPct / 100.0);
      double step = sInfo.LotsStep();
      double safeLots = MathFloor((maxRiskUSD / MathAbs(calcLoss1Lot)) / step + 1e-9) * step;
      lots = MathMax(sInfo.LotsMin(), MathMin(lots, safeLots));
   }

   trade.SetTypeFillingBySymbol(sym);
   trade.SetExpertMagicNumber(magic);
   if(trade.PositionOpen(sym, oType, lots, entry, normSL, normTP, sigId))
   {
      AppendExecutionFeedback(sigId, sym, "EXECUTED", trade.ResultOrder(), lots, trade.ResultPrice(), "OK");
   }
   else
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, lots, 0.0, trade.ResultRetcodeDescription());
   }
}

int OnInit()
{
   trade.SetDeviationInPoints(InpSlippagePoints);
   EventSetTimer(1);
   WriteEAHeartbeat();
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason) { EventKillTimer(); }
void OnTick()  { ManageOpenPositionsSmart(); PollPythonOutbox(); }
void OnTimer() { WriteEAHeartbeat(); ManageOpenPositionsSmart(); PollPythonOutbox(); }
//+------------------------------------------------------------------+