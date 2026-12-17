/*
 * TICK_SCH.Schedule: the messages tick_sch sends. A simulation-clock row fires on the first
 * major frame at or past OffsetMs + k * PeriodMs, at most once per frame; PeriodMs 0 fires
 * on every frame. A host-clock row fires on the same rule in host milliseconds since the
 * schedule went into force, for peers that keep wall time. MsgId 0 marks an unused row.
 * A row with an Arg sends it as the command's one-word payload (a MsgId, as HK's
 * SEND_COMBINED_PKT takes); Arg 0 sends the header alone.
 */
#ifndef TICK_SCH_TBL_H
#define TICK_SCH_TBL_H

#include "common_types.h"

#define TICK_SCH_TBL_NAME "Schedule"
#define TICK_SCH_TBL_FILE "/cf/tick_sch.tbl"

#define TICK_SCH_MAX_ENTRIES 32

/* Longest period and offset a row may hold [ms]: one day. */
#define TICK_SCH_MAX_PERIOD_MS 86400000u

/* Row clocks, and the shortest period and the poll step of a host-clock row [ms]. */
#define TICK_SCH_CLOCK_SIM          0u
#define TICK_SCH_CLOCK_HOST         1u
#define TICK_SCH_HOST_MIN_PERIOD_MS 10u

typedef struct
{
    uint32 MsgId;    /* command MsgId value, function code 0               */
    uint32 PeriodMs; /* time between sends; 0 = every frame (sim only)    */
    uint32 OffsetMs; /* time of the first send                            */
    uint32 Clock;    /* TICK_SCH_CLOCK_SIM or TICK_SCH_CLOCK_HOST          */
    uint32 Arg;      /* payload word; 0 = header only                     */
} TICK_SCH_Entry_t;

typedef struct
{
    TICK_SCH_Entry_t Entries[TICK_SCH_MAX_ENTRIES];
} TICK_SCH_ScheduleTbl_t;

_Static_assert(sizeof(TICK_SCH_ScheduleTbl_t) == 20 * TICK_SCH_MAX_ENTRIES, "schedule table layout");

#endif /* TICK_SCH_TBL_H */
