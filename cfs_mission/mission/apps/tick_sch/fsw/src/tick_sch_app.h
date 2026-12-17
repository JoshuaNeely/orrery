/*
 * tick_sch: the onboard scheduler. Each sensor frame bsk_link publishes is one major frame;
 * on it tick_sch sends every simulation-clock row of TICK_SCH.Schedule that is due, so a
 * paused world sends none of them. Host-clock rows are polled between messages.
 *
 * Commands: TICK_SCH_CMD (FC 0 NOOP, FC 1 RESET_COUNTERS), TICK_SCH_SEND_HK.
 */
#ifndef TICK_SCH_APP_H
#define TICK_SCH_APP_H

#include "cfe.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
#include "tick_sch_tbl.h"

/** Pipe depth: one sensor frame per tick, its own HK request and ground commands. */
#define TICK_SCH_PIPE_DEPTH 16

/* TICK_SCH/HkTlm_Payload; field order mirrors tick_sch.xml. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  ActiveEntries;
    uint8  Spare;
    uint32 MajorFrames;
    uint32 MessagesSent;
    uint32 SendErrors;
    uint32 Restarts;
    double LastSimTimeS;
} __attribute__((packed)) TICK_SCH_HkTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    TICK_SCH_HkTlm_Payload_t  Payload;
} TICK_SCH_HkTlm_t;

_Static_assert(sizeof(TICK_SCH_HkTlm_Payload_t) == 28, "HkTlm payload drift vs tick_sch.xml");

/** One scheduled command: the header and the row's optional payload word. */
typedef struct
{
    CFE_MSG_CommandHeader_t Header;
    uint32                  Arg;
} TICK_SCH_Message_t;

typedef struct
{
    CFE_SB_PipeId_t  Pipe;
    CFE_TBL_Handle_t TblHandle;

    /* The schedule in force and one ready-made message per row. */
    TICK_SCH_ScheduleTbl_t Schedule;
    TICK_SCH_Message_t     Messages[TICK_SCH_MAX_ENTRIES];

    /* Per row: the last period index sent (-1 before the first) and whether a refusal was reported. */
    int64 LastSlot[TICK_SCH_MAX_ENTRIES];
    bool  SendErrorReported[TICK_SCH_MAX_ENTRIES];

    uint64 LastSimTimeMs;
    bool   Started; /* a major frame has run since boot, a restart or a new table */

    uint64 HostEpochMs; /* host monotonic time the schedule went into force */
    bool   HasHostRows;

    TICK_SCH_HkTlm_t HkTlm;
} TICK_SCH_AppData_t;

extern TICK_SCH_AppData_t TICK_SCH_AppData;

void TICK_SCH_AppMain(void);

#endif /* TICK_SCH_APP_H */
