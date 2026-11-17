//+------------------------------------------------------------------+
//|                                       AI_Execution_Bridge_EA.mq5 |
//|                                      Copyright 2026, Auto Trading |
//|                                             https://www.mql5.com |
//+------------------------------------------------------------------+
//| UNIVERSAL BROKER EDITION (FTMO / EXNESS / IC MARKETS / $100-$100k)|
//|  - Dynamic Percentage Equity Floor (Works on $100, $500, $100k)  |
//|  - Auto Break-Even at +1.0R                                      |
//|  - Auto 50% Partial TP at +1.5R (locks in real profit early)     |
//|                                                                  |
//| v9.60 (Phase 0-A safety hotfix, docs/UPGRADE_AUDIT.md §0):       |
//|  - Processes EVERY queued signal (was: only the first one)       |
//|  - Rejects expired signals and signals with a bad checksum       |
//|  - Processed signal IDs + partial-close state survive restarts   |
//|  - Demo-only guard, never forces min lot above the risk cap      |
//|  - Basket TP only touches AI positions, max spread enforced      |
//|  - Independent daily (Prague midnight) and overall loss floors   |
//|  - Every 0-A behaviour has an input; set it to false for v9.50   |
//| v9.70 (Phase 3.5):                                               |
//|  - KILL_SWITCH.json in the bridge folder blocks new entries even |
//|    if Python is dead; "flatten": true closes all AI positions    |
//|  - Protective stop guarantee: an AI position without SL is given |
//|    its stored SL, else closed immediately                        |
//| v9.80 (self-improvement):                                        |
//|  - AI_EA_Learned.mqh: per-symbol / per-session blocks, risk      |
//|    multipliers, spread caps and BE / partial levels learned by   |
//|    the platform from this EA's and other EAs' results. The       |
//|    platform regenerates the file, recompiles and redeploys.      |
//|  - InpUseLearnedSettings = false restores v9.70 behaviour        |
//+------------------------------------------------------------------+
#property copyright "Copyright 2026, Multi-Pair AI Trading Platform"
#property link      "https://www.mql5.com"
#property version   "9.80"
#property description "Universal Execution Controller with Auto Break-Even, Partial TP, Small Account Support and Phase 0-A safety guards"

#include <Trade\Trade.mqh>
#include <Trade\PositionInfo.mqh>
#include <Trade\AccountInfo.mqh>
#include <Trade\SymbolInfo.mqh>
#include "AI_EA_Learned.mqh"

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

input group "=== 3. Smart Trade Management (Break-Even + Partial TP) ==="
input bool   InpUseAutoBreakEven      = true;                // Move SL to Break-Even at +1.0R
input double InpBreakEvenTriggerR     = 1.0;                 // Break-Even Trigger (in R multiples)
input bool   InpUsePartialClose       = true;                // Close 50% Lots at +1.5R (if Lots >= 2 * MinLot)
input double InpPartialCloseTriggerR  = 1.5;                 // Partial Close Trigger (in R multiples)

input group "=== 4. Phase 0-A Safety (false = old v9.50 behaviour) ==="
input bool   InpProcessAllSignals     = true;   // Process every queued signal (v9.50 read only the first)
input bool   InpHonourExpiry          = true;   // Reject signals past expiry_epoch / expiry_utc
input bool   InpRequireHeartbeat      = true;   // Ignore outbox when python_heartbeat_epoch is missing
input bool   InpVerifyChecksum        = true;   // Reject v2 signals whose checksum does not match
input bool   InpRejectLegacyFormat    = false;  // Reject signals without a checksum (old v1 format)
input bool   InpPersistState          = true;   // Persist processed IDs + partial/R state across restarts
input bool   InpCheckBrokerDuplicates = true;   // Skip signal if a position/deal already carries its ID
input bool   InpRequireDemoAccount    = true;   // Never execute on a REAL account
input bool   InpNeverForceMinLot      = true;   // Reject when min lot exceeds the risk cap (v9.50 forced it)
input bool   InpEnforceMaxSpread      = true;   // Reject when live spread > signal max_spread_pips
input bool   InpBasketTPMagicOnly     = true;   // Basket TP counts/closes AI magic positions only
input bool   InpUseStoredRiskDistance = true;   // 1R = original SL distance (v9.50 assumed TP/3)
input int    InpMaxPositionsPerSymbol = 1;      // Max open AI positions per symbol (0 = no limit)
input int    InpMaxConcurrentAI       = 5;      // Max open AI positions in total (0 = no limit)
input double InpInitialCapital        = 0.0;    // Account initial capital for floors (0 = floors off; set 100000 for FTMO 100k)
input double InpDailyLossStopPct      = 3.8;    // Block entries when today's loss >= X% of initial capital (Prague midnight)
input double InpOverallLossStopPct    = 8.0;    // Block entries when equity <= initial capital * (1 - X%)
input long   InpMagicMin              = 960000; // AI magic range (inclusive)
input long   InpMagicMax              = 969999;

input group "=== 5. Phase 3.5 Kill Switch & Stop Guarantee ==="
input bool   InpHonourKillSwitch      = true;   // KILL_SWITCH.json blocks entries / flattens
input bool   InpGuaranteeStops        = true;   // AI position without SL -> restore SL or close it
input int    InpStopGraceSec          = 5;      // seconds a new position may run without SL before action

input group "=== 6. Self-Improvement (v9.80) ==="
input bool   InpUseLearnedSettings    = true;   // Apply AI_EA_Learned.mqh (false = v9.70 behaviour)

string g_processedSignalIds[];
int    g_processedCount = 0;
ulong  g_partialClosedTickets[];
int    g_partialCount = 0;

//+------------------------------------------------------------------+
//| Small helpers                                                    |
//+------------------------------------------------------------------+
bool IsAIMagic(long magic) { return(magic >= InpMagicMin && magic <= InpMagicMax); }

//+------------------------------------------------------------------+
//| Learned settings (AI_EA_Learned.mqh)                             |
//+------------------------------------------------------------------+
int AILIndex(string sym)
{
   if(!InpUseLearnedSettings) return(-1);
   // Rules are keyed by the 6-letter pair, so broker suffixes (EURUSDm, EURUSD.r) match too
   string key = StringSubstr(sym, 0, 6);
   StringToUpper(key);
   for(int i = 0; i < AIL_N; i++)
      if(AIL_Symbols[i] == key) return(i);
   return(-1);
}
int SessionBitUTC()
{
   MqlDateTime t; TimeToStruct(TimeGMT(), t);
   if(t.hour < 7)  return(1);
   if(t.hour < 12) return(2);
   if(t.hour < 17) return(4);
   return(8);
}
string LearnedBlockReason(string sym)
{
   int i = AILIndex(sym);
   if(i < 0) return("");
   if(AIL_Blocked[i]) return(StringFormat("LEARNED_BLOCK_SYMBOL (%s)", AIL_VERSION));
   if((AIL_BlockedSessions[i] & SessionBitUTC()) != 0)
      return(StringFormat("LEARNED_BLOCK_SESSION (bit %d, %s)", SessionBitUTC(), AIL_VERSION));
   return("");
}
double LearnedRiskMult(string sym) { int i = AILIndex(sym); return(i < 0 ? 1.0 : MathMax(0.0, AIL_RiskMult[i])); }
double LearnedMaxSpread(string sym) { int i = AILIndex(sym); return(i < 0 ? 0.0 : AIL_MaxSpreadPips[i]); }
bool   UseBE()      { return(InpUseLearnedSettings ? AIL_UseBreakEven : InpUseAutoBreakEven); }
double BETriggerR() { return(InpUseLearnedSettings ? AIL_BreakEvenTriggerR : InpBreakEvenTriggerR); }
bool   UsePartial() { return(InpUseLearnedSettings ? AIL_UsePartial : InpUsePartialClose); }
double PartialTriggerR() { return(InpUseLearnedSettings ? AIL_PartialTriggerR : InpPartialCloseTriggerR); }

string ProcessedIdsPath() { return(InpBridgeFolder + "\\ea_processed_ids.txt"); }

bool IsSignalAlreadyProcessed(string sigId)
{
   for(int i = 0; i < g_processedCount; i++)
      if(g_processedSignalIds[i] == sigId) return(true);
   return(false);
}

void RememberSignalId(string sigId)
{
   ArrayResize(g_processedSignalIds, g_processedCount + 1);
   g_processedSignalIds[g_processedCount] = sigId;
   g_processedCount++;
}

void MarkSignalProcessed(string sigId)
{
   RememberSignalId(sigId);
   if(!InpPersistState) return;
   int h = FileOpen(ProcessedIdsPath(), FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ);
   if(h == INVALID_HANDLE) { PrintFormat("[AI BRIDGE] WARNING: cannot persist processed ID %s (err %d)", sigId, GetLastError()); return; }
   FileSeek(h, 0, SEEK_END);
   FileWriteString(h, sigId + "\r\n");
   FileClose(h);
}

void LoadProcessedIds()
{
   if(!InpPersistState || !FileIsExist(ProcessedIdsPath(), FILE_COMMON)) return;
   int h = FileOpen(ProcessedIdsPath(), FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ);
   if(h == INVALID_HANDLE) return;
   while(!FileIsEnding(h))
   {
      string line = FileReadString(h);
      StringTrimLeft(line); StringTrimRight(line);
      if(StringLen(line) > 0) RememberSignalId(line);
   }
   FileClose(h);
   PrintFormat("[AI BRIDGE] Loaded %d processed signal IDs from %s", g_processedCount, ProcessedIdsPath());
}

bool IsTicketPartialClosed(ulong ticket)
{
   if(InpPersistState) return(GlobalVariableCheck("AIB_P_" + IntegerToString((long)ticket)));
   for(int i = 0; i < g_partialCount; i++)
      if(g_partialClosedTickets[i] == ticket) return(true);
   return(false);
}

void MarkTicketPartialClosed(ulong ticket)
{
   if(InpPersistState) { GlobalVariableSet("AIB_P_" + IntegerToString((long)ticket), 1.0); return; }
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

bool JsonHasKey(string src, string key) { return(StringFind(src, "\"" + key + "\":") >= 0); }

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

string Sha256Hex(string text)
{
   uchar data[], key[], hash[];
   int n = StringToCharArray(text, data, 0, StringLen(text), CP_UTF8);
   ArrayResize(data, n);
   if(CryptEncode(CRYPT_HASH_SHA256, data, key, hash) <= 0) return("");
   string hex = "";
   for(int i = 0; i < ArraySize(hash); i++) hex += StringFormat("%02x", hash[i]);
   return(hex);
}

// Signal expiry as UTC epoch: v2 "expiry_epoch", else legacy ISO "expiry_utc" (always +00:00 from Python).
long SignalExpiryEpoch(string chunk)
{
   if(JsonHasKey(chunk, "expiry_epoch")) return((long)ExtractJsonDouble(chunk, "expiry_epoch"));
   string iso = ExtractJsonString(chunk, "expiry_utc");
   if(StringLen(iso) < 19) return(0);
   string s = StringSubstr(iso, 0, 19);
   StringReplace(s, "-", ".");
   StringReplace(s, "T", " ");
   return((long)StringToTime(s));
}

//+------------------------------------------------------------------+
//| Prague (CE(S)T) day boundary, EU DST rule, computed from UTC      |
//+------------------------------------------------------------------+
datetime LastSundayUtc0100(int year, int month)
{
   MqlDateTime t; ZeroMemory(t);
   t.year = (month == 12) ? year + 1 : year;
   t.mon  = (month == 12) ? 1 : month + 1;
   t.day  = 1;
   datetime lastDay = StructToTime(t) - 86400;          // last day of `month`, 00:00
   MqlDateTime l; TimeToStruct(lastDay, l);
   return(lastDay - l.day_of_week * 86400 + 3600);       // back to Sunday, 01:00 UTC
}

int PragueOffsetSec(datetime utc)
{
   MqlDateTime t; TimeToStruct(utc, t);
   datetime dstStart = LastSundayUtc0100(t.year, 3);
   datetime dstEnd   = LastSundayUtc0100(t.year, 10);
   return((utc >= dstStart && utc < dstEnd) ? 7200 : 3600);
}

datetime PragueMidnightUtc(datetime nowUtc)
{
   datetime local = nowUtc + PragueOffsetSec(nowUtc);
   MqlDateTime l; TimeToStruct(local, l);
   l.hour = 0; l.min = 0; l.sec = 0;
   datetime localMidnight = StructToTime(l);
   // DST switches happen at 01:00 UTC, never at local midnight, so the offset 2h before midnight is valid.
   return(localMidnight - PragueOffsetSec(localMidnight - 7200));
}

// Balance at Prague midnight = current balance minus today's closed trading P/L.
double DayStartBalance()
{
   datetime midnightUtc = PragueMidnightUtc(TimeGMT());
   long serverOffset = (long)MathRound((double)(TimeTradeServer() - TimeGMT()) / 1800.0) * 1800;
   datetime fromServer = (datetime)(midnightUtc + serverOffset);
   if(!HistorySelect(fromServer, TimeTradeServer() + 86400)) return(accInfo.Balance());
   double todayPnl = 0.0;
   for(int i = HistoryDealsTotal() - 1; i >= 0; i--)
   {
      ulong t = HistoryDealGetTicket(i);
      long type = HistoryDealGetInteger(t, DEAL_TYPE);
      if(type != DEAL_TYPE_BUY && type != DEAL_TYPE_SELL) continue;
      todayPnl += HistoryDealGetDouble(t, DEAL_PROFIT) + HistoryDealGetDouble(t, DEAL_COMMISSION)
                + HistoryDealGetDouble(t, DEAL_SWAP) + HistoryDealGetDouble(t, DEAL_FEE);
   }
   return(accInfo.Balance() - todayPnl);
}

// Returns "" when entries are allowed, else the blocking reason.
string FloorGuardReason()
{
   if(InpInitialCapital <= 0.0) return("");
   double eq = accInfo.Equity();
   double overallFloor = InpInitialCapital * (1.0 - InpOverallLossStopPct / 100.0);
   if(eq <= overallFloor)
      return(StringFormat("OVERALL_LOSS_FLOOR (equity %.2f <= %.2f)", eq, overallFloor));
   double dayStart = DayStartBalance();
   double dailyLoss = dayStart - eq;
   double dailyLimit = InpInitialCapital * InpDailyLossStopPct / 100.0;
   if(dailyLoss >= dailyLimit)
      return(StringFormat("DAILY_LOSS_FLOOR (loss %.2f >= %.2f, day start %.2f)", dailyLoss, dailyLimit, dayStart));
   return("");
}

bool IsSignalOnBroker(string sigId)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(!posInfo.SelectByIndex(i)) continue;
      string c = posInfo.Comment();
      if(StringLen(c) >= 20 && StringSubstr(sigId, 0, StringLen(c)) == c) return(true);
   }
   if(HistorySelect(TimeTradeServer() - 7 * 86400, TimeTradeServer() + 86400))
   {
      for(int j = HistoryDealsTotal() - 1; j >= 0; j--)
      {
         ulong t = HistoryDealGetTicket(j);
         if(HistoryDealGetInteger(t, DEAL_ENTRY) != DEAL_ENTRY_IN) continue;
         string c = HistoryDealGetString(t, DEAL_COMMENT);
         if(StringLen(c) >= 20 && StringSubstr(sigId, 0, StringLen(c)) == c) return(true);
      }
   }
   return(false);
}

int CountAIPositions(string sym)
{
   int n = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(!posInfo.SelectByIndex(i) || !IsAIMagic(posInfo.Magic())) continue;
      if(sym == "" || posInfo.Symbol() == sym) n++;
   }
   return(n);
}

double OneRDistance(ulong tkt, double openP, double slP, double tpP, bool isBuy, double pt)
{
   if(!InpUseStoredRiskDistance) return(MathAbs(tpP - openP) / 3.0);
   string key = "AIB_R_" + IntegerToString((long)tkt);
   if(GlobalVariableCheck(key)) return(GlobalVariableGet(key));
   bool slOnLossSide = isBuy ? (slP > 0.0 && slP < openP - 10 * pt) : (slP > 0.0 && slP > openP + 10 * pt);
   double r = slOnLossSide ? MathAbs(openP - slP) : MathAbs(tpP - openP) / 3.0;  // TP/3 only if SL already moved
   if(r > 0.0) GlobalVariableSet(key, r);
   return(r);
}

//+------------------------------------------------------------------+
//| Kill switch & stop guarantee (v9.70)                             |
//+------------------------------------------------------------------+
// 0 = off, 1 = block entries, 2 = block + flatten. Unreadable file -> block (fail safe).
int KillSwitchState()
{
   if(!InpHonourKillSwitch) return(0);
   string path = InpBridgeFolder + "\\KILL_SWITCH.json";
   if(!FileIsExist(path, FILE_COMMON)) return(0);
   int h = FileOpen(path, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE) return(1);
   string c = "";
   while(!FileIsEnding(h)) c += FileReadString(h);
   FileClose(h);
   StringReplace(c, " ", "");
   if(StringFind(c, "\"block_entries\":false") >= 0) return(0);
   if(StringFind(c, "\"flatten\":true") >= 0) return(2);
   return(1);
}

void FlattenAIPositions(string why)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
      if(posInfo.SelectByIndex(i) && IsAIMagic(posInfo.Magic()))
      {
         ulong t = posInfo.Ticket();
         if(trade.PositionClose(t)) PrintFormat("[AI BRIDGE] FLATTENED %I64u (%s)", t, why);
      }
}

void EnforceProtectiveStops()
{
   if(!InpGuaranteeStops) return;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(!posInfo.SelectByIndex(i) || !IsAIMagic(posInfo.Magic())) continue;
      if(posInfo.StopLoss() > 0.0) continue;
      if((long)(TimeCurrent() - posInfo.Time()) < InpStopGraceSec) continue;
      ulong t = posInfo.Ticket();
      string key = "AIB_R_" + IntegerToString((long)t);
      bool restored = false;
      if(GlobalVariableCheck(key))
      {
         double r = GlobalVariableGet(key);
         bool isBuy = (posInfo.PositionType() == POSITION_TYPE_BUY);
         CSymbolInfo si;
         if(si.Name(posInfo.Symbol()))
         {
            double sl = si.NormalizePrice(isBuy ? posInfo.PriceOpen() - r : posInfo.PriceOpen() + r);
            restored = trade.PositionModify(t, sl, posInfo.TakeProfit());
         }
      }
      if(!restored)
      {
         string sym = posInfo.Symbol();
         double vol = posInfo.Volume();
         bool closed = trade.PositionClose(t);
         AppendExecutionFeedback("UNPROTECTED_" + IntegerToString((long)t), sym,
                                 closed ? "CLOSED_UNPROTECTED" : "UNPROTECTED_CLOSE_FAILED", t, vol, 0.0,
                                 "position had no stop loss");
      }
   }
}

//+------------------------------------------------------------------+
//| Position management                                              |
//+------------------------------------------------------------------+
void ManageOpenPositionsSmart()
{
   double bal = accInfo.Balance();
   double eq  = accInfo.Equity();

   // 1. Universal Percentage Basket TP check
   if(InpUseBasketTP && bal > 0.0)
   {
      if(InpBasketTPMagicOnly)
      {
         double aiPnl = 0.0;
         for(int k = PositionsTotal() - 1; k >= 0; k--)
            if(posInfo.SelectByIndex(k) && IsAIMagic(posInfo.Magic()))
               aiPnl += posInfo.Profit() + posInfo.Swap() + posInfo.Commission();
         if(aiPnl >= bal * (InpBasketProfitPct / 100.0))
         {
            for(int i = PositionsTotal() - 1; i >= 0; i--)
               if(posInfo.SelectByIndex(i) && IsAIMagic(posInfo.Magic()))
                  trade.PositionClose(posInfo.Ticket());
            return;
         }
      }
      else if((eq - bal) >= bal * (InpBasketProfitPct / 100.0))
      {
         for(int i = PositionsTotal() - 1; i >= 0; i--)
            if(posInfo.SelectByIndex(i))
               trade.PositionClose(posInfo.Ticket());
         return;
      }
   }

   // 2. Per-position Break-Even (+1R) & 50% Partial Close (+1.5R)
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(!posInfo.SelectByIndex(i)) continue;
      if(!IsAIMagic(posInfo.Magic())) continue;

      string sym   = posInfo.Symbol();
      ulong  tkt   = posInfo.Ticket();
      double openP = posInfo.PriceOpen();
      double curP  = posInfo.PriceCurrent();
      double slP   = posInfo.StopLoss();
      double tpP   = posInfo.TakeProfit();
      double lots  = posInfo.Volume();
      if(tpP <= 0.0 || openP <= 0.0) continue;

      CSymbolInfo sInfo;
      if(!sInfo.Name(sym) || !sInfo.RefreshRates()) continue;
      double pt = sInfo.Point();

      bool isBuy = (posInfo.PositionType() == POSITION_TYPE_BUY);
      double oneRDist = OneRDistance(tkt, openP, slP, tpP, isBuy, pt);
      if(oneRDist <= 0.0) continue;

      double profitDist = isBuy ? (curP - openP) : (openP - curP);
      double currentR   = profitDist / oneRDist;

      // Auto Break-Even at +1.0R
      if(UseBE() && currentR >= BETriggerR())
      {
         double bePrice = isBuy ? sInfo.NormalizePrice(openP + 5 * pt) : sInfo.NormalizePrice(openP - 5 * pt);
         bool needsBE = isBuy ? (slP < bePrice - pt) : (slP > bePrice + pt || slP == 0.0);
         if(needsBE)
            trade.PositionModify(tkt, bePrice, tpP);
      }

      // Auto 50% Partial Close at +1.5R (works when lots >= 2 * minLot)
      if(UsePartial() && currentR >= PartialTriggerR() && !IsTicketPartialClosed(tkt))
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

//+------------------------------------------------------------------+
//| Bridge files                                                     |
//+------------------------------------------------------------------+
void WriteEAHeartbeat()
{
   string path = InpBridgeFolder + "\\ea_heartbeat.json";
   string tmp  = path + ".tmp";
   int h = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE) return;

   bool isDemo = (AccountInfoInteger(ACCOUNT_TRADE_MODE) != ACCOUNT_TRADE_MODE_REAL);
   string js = "{\n";
   js += StringFormat("  \"ea_timestamp_utc\": \"%s\",\n", TimeToString(TimeGMT(), TIME_DATE | TIME_SECONDS));
   js += StringFormat("  \"ea_epoch\": %I64d,\n", (long)TimeGMT());
   js += "  \"ea_version\": \"9.80-learn\",\n";
   js += "  \"learned_version\": \"" + AIL_VERSION + "\",\n";
   js += StringFormat("  \"learned_enabled\": %s,\n", InpUseLearnedSettings ? "true" : "false");
   js += StringFormat("  \"kill_switch\": %d,\n", KillSwitchState());
   js += StringFormat("  \"login\": %I64d,\n", accInfo.Login());
   js += StringFormat("  \"is_demo\": %s,\n", isDemo ? "true" : "false");
   js += StringFormat("  \"balance\": %.2f,\n", accInfo.Balance());
   js += StringFormat("  \"equity\": %.2f,\n", accInfo.Equity());
   js += StringFormat("  \"free_margin\": %.2f,\n", accInfo.FreeMargin());
   js += StringFormat("  \"open_positions\": %d,\n", PositionsTotal());
   js += StringFormat("  \"open_ai_positions\": %d,\n", CountAIPositions(""));
   js += StringFormat("  \"floor_guard\": \"%s\",\n", FloorGuardReason());
   js += StringFormat("  \"processed_signal_ids\": %d,\n", g_processedCount);
   js += StringFormat("  \"demo_execution_enabled\": %s\n", InpAllowDemoAutoExecution ? "true" : "false");
   js += "}";

   FileWriteString(h, js);
   FileClose(h);
   if(!FileMove(tmp, FILE_COMMON, path, FILE_COMMON | FILE_REWRITE))
      FileDelete(tmp, FILE_COMMON);
}

void AppendExecutionFeedback(string sigId, string sym, string status, ulong ticket, double lots, double price, string reason)
{
   StringReplace(reason, "\"", "'");
   string entry = "{";
   entry += StringFormat("\"signal_id\": \"%s\", ", sigId);
   entry += StringFormat("\"symbol\": \"%s\", ", sym);
   entry += StringFormat("\"status\": \"%s\", ", status);
   entry += StringFormat("\"ticket\": %I64u, ", ticket);
   entry += StringFormat("\"lots\": %.2f, ", lots);
   entry += StringFormat("\"fill_price\": %.5f, ", price);
   entry += StringFormat("\"reason\": \"%s\", ", reason);
   entry += StringFormat("\"timestamp_utc\": \"%s\"", TimeToString(TimeGMT(), TIME_DATE | TIME_SECONDS));
   entry += "}";

   // Latest result (v1 format, kept for compatibility)
   string path = InpBridgeFolder + "\\execution_feedback.json";
   int h = FileOpen(path, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h != INVALID_HANDLE)
   {
      FileWriteString(h, "{\n  \"executions\": [\n    " + entry + "\n  ]\n}");
      FileClose(h);
   }

   // Full history, one JSON object per line
   int hl = FileOpen(InpBridgeFolder + "\\execution_feedback.jsonl",
                     FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ);
   if(hl != INVALID_HANDLE)
   {
      FileSeek(hl, 0, SEEK_END);
      FileWriteString(hl, entry + "\r\n");
      FileClose(hl);
   }
   PrintFormat("[AI BRIDGE] %s %s %s lots=%.2f reason=%s", status, sigId, sym, lots, reason);
}

//+------------------------------------------------------------------+
//| One signal                                                       |
//+------------------------------------------------------------------+
void ProcessSignalChunk(string chunk, string mode)
{
   string sigId = ExtractJsonString(chunk, "signal_id");
   if(StringLen(sigId) == 0 || IsSignalAlreadyProcessed(sigId))
      return;

   string sym   = ExtractJsonString(chunk, "symbol");
   string dir   = ExtractJsonString(chunk, "direction");
   double sl    = ExtractJsonDouble(chunk, "stop_loss");
   double tp    = ExtractJsonDouble(chunk, "take_profit");
   double lots  = ExtractJsonDouble(chunk, "lots");
   double rskPct= ExtractJsonDouble(chunk, "risk_percent");
   double maxSp = ExtractJsonDouble(chunk, "max_spread_pips");
   ulong  magic = (ulong)ExtractJsonDouble(chunk, "magic_number");

   MarkSignalProcessed(sigId);

   // --- integrity: checksum (v2) or legacy format ---
   bool hasChecksum = JsonHasKey(chunk, "checksum");
   if(!hasChecksum && InpRejectLegacyFormat)
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, lots, 0.0, "LEGACY_FORMAT_REJECTED");
      return;
   }
   if(hasChecksum && InpVerifyChecksum)
   {
      long expEpoch = (long)ExtractJsonDouble(chunk, "expiry_epoch");
      string canon = sigId + "|" + sym + "|" + dir + "|" + DoubleToString(lots, 2) + "|"
                   + DoubleToString(sl, 6) + "|" + DoubleToString(tp, 6) + "|" + IntegerToString(expEpoch);
      if(Sha256Hex(canon) != ExtractJsonString(chunk, "checksum"))
      {
         AppendExecutionFeedback(sigId, sym, "REJECTED", 0, lots, 0.0, "CHECKSUM_MISMATCH");
         return;
      }
   }

   // --- expiry ---
   if(InpHonourExpiry)
   {
      long exp = SignalExpiryEpoch(chunk);
      long now = (long)TimeGMT();
      if(exp <= 0 || now > exp)
      {
         AppendExecutionFeedback(sigId, sym, "EXPIRED", 0, lots, 0.0,
                                 StringFormat("SIGNAL_EXPIRED (now %I64d > expiry %I64d)", now, exp));
         return;
      }
   }

   if(KillSwitchState() > 0)
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, lots, 0.0, "KILL_SWITCH_ENGAGED");
      return;
   }

   string learnedReason = LearnedBlockReason(sym);
   if(learnedReason != "")
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, lots, 0.0, learnedReason);
      return;
   }
   double riskMult = LearnedRiskMult(sym);
   if(riskMult != 1.0)
   {
      lots   = lots * riskMult;
      rskPct = rskPct * riskMult;
   }
   double learnedSpread = LearnedMaxSpread(sym);
   if(learnedSpread > 0.0)
      maxSp = (maxSp > 0.0) ? MathMin(maxSp, learnedSpread) : learnedSpread;

   if(!InpAllowDemoAutoExecution || mode == "SHADOW_VALIDATION_ONLY")
   {
      PrintFormat("[AI BRIDGE SHADOW VALIDATED] %s | %s %s | Lots: %.2f | Orig SL: %.5f | TP: %.5f",
                  sigId, sym, dir, lots, sl, tp);
      AppendExecutionFeedback(sigId, sym, "SHADOW_VALIDATED_NO_ORDER", 0, lots, 0.0, "Shadow mode active");
      return;
   }

   if(InpRequireDemoAccount && AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_REAL)
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0, "REAL_ACCOUNT_BLOCKED_BY_InpRequireDemoAccount");
      return;
   }

   // Dynamic Universal Equity Protection (Works on $100, $500, $1,000, $10k, $100k)
   double dynamicFloor = accInfo.Balance() * (1.0 - (InpMaxDrawdownStopPct / 100.0));
   if(accInfo.Equity() <= dynamicFloor)
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0, "DYNAMIC_EQUITY_STOP_BREACHED");
      return;
   }

   string floorReason = FloorGuardReason();
   if(floorReason != "")
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0, floorReason);
      return;
   }

   if(InpCheckBrokerDuplicates && IsSignalOnBroker(sigId))
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0, "DUPLICATE_ALREADY_ON_BROKER");
      return;
   }

   if(InpMaxPositionsPerSymbol > 0 && CountAIPositions(sym) >= InpMaxPositionsPerSymbol)
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0,
                              StringFormat("MAX_POSITIONS_PER_SYMBOL (%d)", InpMaxPositionsPerSymbol));
      return;
   }
   if(InpMaxConcurrentAI > 0 && CountAIPositions("") >= InpMaxConcurrentAI)
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0,
                              StringFormat("MAX_CONCURRENT_AI_POSITIONS (%d)", InpMaxConcurrentAI));
      return;
   }

   CSymbolInfo sInfo;
   if(!sInfo.Name(sym) || !sInfo.RefreshRates())
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0, "SYMBOL_NOT_AVAILABLE");
      return;
   }

   if(InpEnforceMaxSpread && maxSp > 0.0)
   {
      int dg = sInfo.Digits();
      double pip = (dg == 3 || dg == 5) ? sInfo.Point() * 10.0 : sInfo.Point();
      double spreadPips = (sInfo.Ask() - sInfo.Bid()) / pip;
      if(spreadPips > maxSp)
      {
         AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0,
                                 StringFormat("SPREAD_TOO_WIDE (%.2f > %.2f pips)", spreadPips, maxSp));
         return;
      }
   }

   ENUM_ORDER_TYPE oType = (dir == "BUY") ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   double entry = (oType == ORDER_TYPE_BUY) ? sInfo.Ask() : sInfo.Bid();
   double normSL = sInfo.NormalizePrice(sl);
   double normTP = sInfo.NormalizePrice(tp);
   double step = sInfo.LotsStep();

   double calcLoss1Lot = 0.0;
   if(rskPct > 0.0 && OrderCalcProfit(oType, sym, 1.0, entry, normSL, calcLoss1Lot) && calcLoss1Lot < 0.0)
   {
      double maxRiskUSD = accInfo.Balance() * (rskPct / 100.0);
      double safeLots = MathFloor((maxRiskUSD / MathAbs(calcLoss1Lot)) / step + 1e-9) * step;
      if(InpNeverForceMinLot)
      {
         if(safeLots < sInfo.LotsMin() - 1e-9)
         {
            AppendExecutionFeedback(sigId, sym, "REJECTED", 0, 0.0, 0.0,
                                    StringFormat("MIN_LOT_EXCEEDS_RISK (min %.2f > safe %.2f)", sInfo.LotsMin(), safeLots));
            return;
         }
         lots = MathMin(lots, safeLots);
      }
      else
         lots = MathMax(sInfo.LotsMin(), MathMin(lots, safeLots));
   }
   if(InpNeverForceMinLot)
   {
      lots = NormalizeDouble(MathFloor(lots / step + 1e-9) * step, 2);
      lots = MathMin(lots, sInfo.LotsMax());
      if(lots < sInfo.LotsMin() - 1e-9)
      {
         AppendExecutionFeedback(sigId, sym, "REJECTED", 0, lots, 0.0, "LOTS_BELOW_MIN_AFTER_ROUNDING");
         return;
      }
   }

   trade.SetTypeFillingBySymbol(sym);
   trade.SetExpertMagicNumber(magic);
   if(trade.PositionOpen(sym, oType, lots, entry, normSL, normTP, sigId))
   {
      ulong ticket = trade.ResultOrder();
      double fill = trade.ResultPrice() > 0.0 ? trade.ResultPrice() : entry;
      if(InpUseStoredRiskDistance && normSL > 0.0)
         GlobalVariableSet("AIB_R_" + IntegerToString((long)ticket), MathAbs(fill - normSL));
      AppendExecutionFeedback(sigId, sym, "EXECUTED", ticket, lots, fill, "OK");
   }
   else
   {
      AppendExecutionFeedback(sigId, sym, "REJECTED", 0, lots, 0.0, trade.ResultRetcodeDescription());
   }
}

//+------------------------------------------------------------------+
//| Outbox polling                                                   |
//+------------------------------------------------------------------+
void PollPythonOutbox()
{
   string path = InpBridgeFolder + "\\signals_outbox.json";
   if(!FileIsExist(path, FILE_COMMON)) return;

   int h = FileOpen(path, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE) return;

   string content = "";
   while(!FileIsEnding(h))
      content += FileReadString(h) + "\n";
   FileClose(h);

   long pyEpoch = (long)ExtractJsonDouble(content, "python_heartbeat_epoch");
   if(InpRequireHeartbeat && pyEpoch <= 0)
      return;
   long ageSec  = (long)TimeGMT() - pyEpoch;
   if(pyEpoch > 0 && ageSec > InpMaxHeartbeatAgeSec)
      return;

   string mode = ExtractJsonString(content, "execution_mode");
   string pat  = "\"signal_id\":";

   if(!InpProcessAllSignals)
   {
      // v9.50 behaviour: only the first signal in the file
      int p0 = StringFind(content, pat);
      if(p0 >= 0) ProcessSignalChunk(StringSubstr(content, p0), mode);
      return;
   }

   // Each signal object starts with "signal_id" (first field of the packet); a chunk runs to the next one.
   int pos = StringFind(content, pat);
   while(pos >= 0)
   {
      int next = StringFind(content, pat, pos + StringLen(pat));
      string chunk = (next >= 0) ? StringSubstr(content, pos, next - pos) : StringSubstr(content, pos);
      ProcessSignalChunk(chunk, mode);
      pos = next;
   }
}

int OnInit()
{
   trade.SetDeviationInPoints(InpSlippagePoints);
   LoadProcessedIds();
   if(InpInitialCapital <= 0.0)
      Print("[AI BRIDGE] WARNING: InpInitialCapital = 0, so the daily/overall loss floors are OFF. Set it (e.g. 100000).");
   EventSetTimer(1);
   WriteEAHeartbeat();
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason) { EventKillTimer(); }
void SafetyLoop()
{
   if(KillSwitchState() == 2) FlattenAIPositions("KILL_SWITCH flatten");
   EnforceProtectiveStops();
}

void OnTick()  { SafetyLoop(); ManageOpenPositionsSmart(); PollPythonOutbox(); }
void OnTimer() { WriteEAHeartbeat(); SafetyLoop(); ManageOpenPositionsSmart(); PollPythonOutbox(); }
//+------------------------------------------------------------------+
