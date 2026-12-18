/*
 * HS application monitor table: one row per app whose registry/apps.toml row names a health
 * action, generated into orrery_tables.h. A restartable app's action is the ES START_APP
 * message action hs_mat.c holds for it.
 */
#include "cfe.h"
#include "hs_mission_cfg.h"
#include "hs_tbl.h"
#include "hs_tbldefs.h"
#include "cfe_tbl_filedef.h"
#include "orrery_tables.h"

#define ORRERY_HS_AMT(App, Cycles, Action)                                                \
    {                                                                                     \
        .AppName = App, .NullTerm = 0, .CycleCount = (Cycles), .ActionType = (Action)     \
    }

/* Message action N is AMT action type HS_AMTActType_LAST_NONMSG + 1 + N. */
#define ORRERY_HS_RESTART_ACTION(Index) (HS_AMTActType_LAST_NONMSG + 1 + (Index))

_Static_assert(ORRERY_HS_APP_MONITORS_COUNT <= HS_MAX_MONITORED_APPS, "more app monitors than HS holds");

HS_AMTEntry_t HS_AppMon_Tbl[HS_MAX_MONITORED_APPS] = {ORRERY_HS_APP_MONITORS};

CFE_TBL_FILEDEF(HS_AppMon_Tbl, HS.AppMon_Tbl, HS AppMon Table, hs_amt.tbl)
