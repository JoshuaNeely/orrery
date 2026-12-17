/*
 * TICK_SCH.Schedule: the messages tick_sch sends, timed in simulation milliseconds.
 * Entry e fires on the first major frame at or past OffsetMs + k * PeriodMs, at most once
 * per frame; PeriodMs 0 fires on every frame. MsgId 0 marks an unused row.
 */
#ifndef TICK_SCH_TBL_H
#define TICK_SCH_TBL_H

#include "common_types.h"

#define TICK_SCH_TBL_NAME "Schedule"
#define TICK_SCH_TBL_FILE "/cf/tick_sch.tbl"

#define TICK_SCH_MAX_ENTRIES 32

/* Longest period and offset a row may hold [ms]: one day. */
#define TICK_SCH_MAX_PERIOD_MS 86400000u

typedef struct
{
    uint32 MsgId;    /* command MsgId value, header only, function code 0 */
    uint32 PeriodMs; /* simulation time between sends; 0 = every frame   */
    uint32 OffsetMs; /* simulation time of the first send                */
} TICK_SCH_Entry_t;

typedef struct
{
    TICK_SCH_Entry_t Entries[TICK_SCH_MAX_ENTRIES];
} TICK_SCH_ScheduleTbl_t;

_Static_assert(sizeof(TICK_SCH_ScheduleTbl_t) == 12 * TICK_SCH_MAX_ENTRIES, "schedule table layout");

#endif /* TICK_SCH_TBL_H */
