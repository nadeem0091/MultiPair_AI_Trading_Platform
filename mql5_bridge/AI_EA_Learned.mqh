//+------------------------------------------------------------------+
//| AI_EA_Learned.mqh - settings learned by the platform's EA        |
//| Optimizer (ai_engine/ea_optimizer.py). AUTO-GENERATED: the       |
//| platform overwrites this file and recompiles the EA.             |
//| This default is neutral: identical behaviour to v9.70.          |
//+------------------------------------------------------------------+
#define AIL_VERSION        "L-default"
#define AIL_GENERATED_UTC  "never"

bool   AIL_UseBreakEven     = true;
double AIL_BreakEvenTriggerR = 1.0;
bool   AIL_UsePartial       = true;
double AIL_PartialTriggerR  = 1.5;

// Per-symbol rules. Sessions (UTC) bitmask: 1 = ASIA 00-07, 2 = LONDON 07-12, 4 = NEW_YORK 12-17, 8 = LATE 17-24
#define AIL_N 0
string AIL_Symbols[1]         = {""};
bool   AIL_Blocked[1]         = {false};
int    AIL_BlockedSessions[1] = {0};
double AIL_RiskMult[1]        = {1.0};
double AIL_MaxSpreadPips[1]   = {0.0};
