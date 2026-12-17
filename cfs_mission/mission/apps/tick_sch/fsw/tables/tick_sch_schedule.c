/* Default TICK_SCH.Schedule image: the vehicle's rows come from orrery_tables.h (codegen/emit_tables.py). */
#include "cfe.h"
#include "cfe_tbl_filedef.h"
#include "cfe_msgids.h"
#include "orrery_msgids.h"
#include "orrery_tables.h"
#include "tick_sch_tbl.h"

TICK_SCH_ScheduleTbl_t TICK_SCH_Schedule = {.Entries = ORRERY_TICK_SCH_ENTRIES};

CFE_TBL_FILEDEF(TICK_SCH_Schedule, TICK_SCH.Schedule, frame-driven schedule, tick_sch.tbl)
