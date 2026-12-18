/*
 * HS execution counter table: the main task of every app HS monitors, generated into
 * orrery_tables.h, so HS housekeeping reports each one's execution count.
 */
#include "cfe.h"
#include "hs_mission_cfg.h"
#include "hs_tbl.h"
#include "hs_tbldefs.h"
#include "cfe_tbl_filedef.h"
#include "orrery_tables.h"

#define ORRERY_HS_XCT(App)                                                         \
    {                                                                              \
        .ResourceName = App, .NullTerm = 0, .ResourceType = HS_XCTResType_APP_MAIN \
    }

_Static_assert(ORRERY_HS_EXEC_COUNTERS_COUNT <= HS_MAX_EXEC_CNT_SLOTS, "more counters than HS holds");

HS_XCTEntry_t HS_ExeCount_Tbl[HS_MAX_EXEC_CNT_SLOTS] = {ORRERY_HS_EXEC_COUNTERS};

CFE_TBL_FILEDEF(HS_ExeCount_Tbl, HS.ExeCount_Tbl, HS ExeCount Table, hs_xct.tbl)
