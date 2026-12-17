/*
 * tick_sch: sends the TICK_SCH.Schedule messages that are due (see tick_sch_app.h).
 * Simulation-clock rows take their time from the major frame, so they replay identically
 * at any pace and hold still while the world is paused.
 */
#include "tick_sch_app.h"

#include <string.h>
#include <time.h>

#include "tick_sch_events.h"
#include "tick_sch_version.h"

TICK_SCH_AppData_t TICK_SCH_AppData;

/* --------------------------------------------------------------------------
 */

/** Refuse a row with a MsgId the bus cannot route, an unknown clock, or a period or offset
 * past a day; a host-clock row needs a period of at least TICK_SCH_HOST_MIN_PERIOD_MS. */
static int32 TICK_SCH_ValidateTable(void *TblPtr)
{
    const TICK_SCH_ScheduleTbl_t *Tbl = (const TICK_SCH_ScheduleTbl_t *)TblPtr;

    for (uint32 Row = 0; Row < TICK_SCH_MAX_ENTRIES; ++Row)
    {
        const TICK_SCH_Entry_t *Entry = &Tbl->Entries[Row];

        if (Entry->MsgId == 0)
        {
            continue;
        }
        if (!CFE_SB_IsValidMsgId(CFE_SB_ValueToMsgId(Entry->MsgId)))
        {
            CFE_EVS_SendEvent(TICK_SCH_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "schedule refused: row %lu MsgId 0x%04lX is not a valid MsgId", (unsigned long)Row,
                              (unsigned long)Entry->MsgId);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
        if (Entry->PeriodMs > TICK_SCH_MAX_PERIOD_MS || Entry->OffsetMs > TICK_SCH_MAX_PERIOD_MS)
        {
            CFE_EVS_SendEvent(TICK_SCH_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "schedule refused: row %lu period %lu ms or offset %lu ms past %lu ms",
                              (unsigned long)Row, (unsigned long)Entry->PeriodMs, (unsigned long)Entry->OffsetMs,
                              (unsigned long)TICK_SCH_MAX_PERIOD_MS);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
        if (Entry->Clock != TICK_SCH_CLOCK_SIM &&
            (Entry->Clock != TICK_SCH_CLOCK_HOST || Entry->PeriodMs < TICK_SCH_HOST_MIN_PERIOD_MS))
        {
            CFE_EVS_SendEvent(TICK_SCH_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "schedule refused: row %lu clock %lu with period %lu ms (host rows need %u ms)",
                              (unsigned long)Row, (unsigned long)Entry->Clock, (unsigned long)Entry->PeriodMs,
                              (unsigned int)TICK_SCH_HOST_MIN_PERIOD_MS);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
    }
    return CFE_SUCCESS;
}

/** Host monotonic time [ms]. */
static uint64 TICK_SCH_HostMs(void)
{
    struct timespec Now;

    clock_gettime(CLOCK_MONOTONIC, &Now);
    return (uint64)Now.tv_sec * 1000u + (uint64)Now.tv_nsec / 1000000u;
}

/** Forget what each simulation-clock row last sent; the next frame sends every row that is due. */
static void TICK_SCH_Restart(void)
{
    for (uint32 Row = 0; Row < TICK_SCH_MAX_ENTRIES; ++Row)
    {
        if (TICK_SCH_AppData.Schedule.Entries[Row].Clock == TICK_SCH_CLOCK_SIM)
        {
            TICK_SCH_AppData.LastSlot[Row] = -1;
        }
    }
    TICK_SCH_AppData.Started = false;
}

/** Copy the active table and build one message per row. */
static void TICK_SCH_Install(const TICK_SCH_ScheduleTbl_t *Tbl)
{
    uint8 Active = 0;

    memcpy(&TICK_SCH_AppData.Schedule, Tbl, sizeof(TICK_SCH_AppData.Schedule));
    TICK_SCH_AppData.HasHostRows = false;
    memset(TICK_SCH_AppData.Messages, 0, sizeof(TICK_SCH_AppData.Messages));
    memset(TICK_SCH_AppData.SendErrorReported, 0, sizeof(TICK_SCH_AppData.SendErrorReported));
    for (uint32 Row = 0; Row < TICK_SCH_MAX_ENTRIES; ++Row)
    {
        const TICK_SCH_Entry_t *Entry = &Tbl->Entries[Row];

        if (Entry->MsgId == 0)
        {
            continue;
        }
        CFE_MSG_Init(CFE_MSG_PTR(TICK_SCH_AppData.Messages[Row].Header), CFE_SB_ValueToMsgId(Entry->MsgId),
                     Entry->Arg != 0 ? sizeof(TICK_SCH_AppData.Messages[Row]) : sizeof(CFE_MSG_CommandHeader_t));
        CFE_MSG_SetFcnCode(CFE_MSG_PTR(TICK_SCH_AppData.Messages[Row].Header), 0);
        TICK_SCH_AppData.Messages[Row].Arg = Entry->Arg;
        TICK_SCH_AppData.HasHostRows |= Entry->Clock == TICK_SCH_CLOCK_HOST;
        Active++;
    }
    for (uint32 Row = 0; Row < TICK_SCH_MAX_ENTRIES; ++Row)
    {
        TICK_SCH_AppData.LastSlot[Row] = -1;
    }
    TICK_SCH_AppData.HostEpochMs                 = TICK_SCH_HostMs();
    TICK_SCH_AppData.HkTlm.Payload.ActiveEntries = Active;
    TICK_SCH_Restart();
}

/** Serve table services; a newly committed schedule is in force from this frame. */
static void TICK_SCH_ManageTable(bool Boot)
{
    void         *TblPtr = NULL;
    CFE_Status_t Status;

    CFE_TBL_Manage(TICK_SCH_AppData.TblHandle);
    Status = CFE_TBL_GetAddress(&TblPtr, TICK_SCH_AppData.TblHandle);
    if (Status == CFE_TBL_INFO_UPDATED || (Boot && Status == CFE_SUCCESS))
    {
        TICK_SCH_Install((const TICK_SCH_ScheduleTbl_t *)TblPtr);
        CFE_EVS_SendEvent(TICK_SCH_TBL_UPDATE_EID, CFE_EVS_EventType_INFORMATION,
                          "schedule in force: %u messages", (unsigned int)TICK_SCH_AppData.HkTlm.Payload.ActiveEntries);
    }
    else if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(TICK_SCH_TBL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "schedule address unavailable: 0x%08X; the last good copy runs", (unsigned int)Status);
    }
    if (TblPtr != NULL)
    {
        CFE_TBL_ReleaseAddress(TICK_SCH_AppData.TblHandle);
    }
}

/* --------------------------------------------------------------------------
 */

/** Send every row on \p Clock that is due at \p NowMs. */
static void TICK_SCH_SendDue(uint32 Clock, uint64 NowMs)
{
    for (uint32 Row = 0; Row < TICK_SCH_MAX_ENTRIES; ++Row)
    {
        const TICK_SCH_Entry_t *Entry = &TICK_SCH_AppData.Schedule.Entries[Row];
        int64                   Slot;
        CFE_Status_t            Status;

        if (Entry->MsgId == 0 || Entry->Clock != Clock || NowMs < Entry->OffsetMs)
        {
            continue;
        }
        if (Entry->PeriodMs != 0)
        {
            Slot = (int64)((NowMs - Entry->OffsetMs) / Entry->PeriodMs);
            if (Slot <= TICK_SCH_AppData.LastSlot[Row])
            {
                continue;
            }
            TICK_SCH_AppData.LastSlot[Row] = Slot;
        }

        Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(TICK_SCH_AppData.Messages[Row].Header), true);
        if (Status == CFE_SUCCESS)
        {
            TICK_SCH_AppData.HkTlm.Payload.MessagesSent++;
        }
        else
        {
            TICK_SCH_AppData.HkTlm.Payload.SendErrors++;
            if (!TICK_SCH_AppData.SendErrorReported[Row])
            {
                TICK_SCH_AppData.SendErrorReported[Row] = true;
                CFE_EVS_SendEvent(TICK_SCH_SEND_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "row %lu MsgId 0x%04lX refused by the bus: 0x%08X", (unsigned long)Row,
                                  (unsigned long)Entry->MsgId, (unsigned int)Status);
            }
        }
    }
}

/** Run one major frame: send every row that is due at this frame's sim time. */
static void TICK_SCH_MajorFrame(const BskSensorFrame_Payload_t *Frame)
{
    uint64 NowMs;

    if (!(Frame->SimTimeS >= 0.0 && Frame->SimTimeS < (double)UINT32_MAX))
    {
        return;
    }
    NowMs = (uint64)(Frame->SimTimeS * 1000.0 + 0.5);

    TICK_SCH_ManageTable(false);
    if (TICK_SCH_AppData.Started && NowMs < TICK_SCH_AppData.LastSimTimeMs)
    {
        TICK_SCH_Restart();
        TICK_SCH_AppData.HkTlm.Payload.Restarts++;
        CFE_EVS_SendEvent(TICK_SCH_RESTART_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "sim time stepped back to %.3f s: schedule restarted", Frame->SimTimeS);
    }
    TICK_SCH_AppData.Started       = true;
    TICK_SCH_AppData.LastSimTimeMs = NowMs;

    TICK_SCH_SendDue(TICK_SCH_CLOCK_SIM, NowMs);

    TICK_SCH_AppData.HkTlm.Payload.MajorFrames++;
    TICK_SCH_AppData.HkTlm.Payload.LastSimTimeS = Frame->SimTimeS;
}

/* --------------------------------------------------------------------------
 */

static void TICK_SCH_HandleCmd(const CFE_SB_Buffer_t *BufPtr)
{
    CFE_MSG_FcnCode_t FcnCode = 0;
    size_t            Size    = 0;

    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    CFE_MSG_GetSize(&BufPtr->Msg, &Size);
    if (Size != sizeof(CFE_MSG_CommandHeader_t))
    {
        TICK_SCH_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(TICK_SCH_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "command length %u, expected %u",
                          (unsigned int)Size, (unsigned int)sizeof(CFE_MSG_CommandHeader_t));
        return;
    }

    switch (FcnCode)
    {
        case 0:
            TICK_SCH_AppData.HkTlm.Payload.CommandCounter++;
            CFE_EVS_SendEvent(TICK_SCH_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION, "NOOP: tick_sch %d.%d.%d",
                              TICK_SCH_APP_VERSION, TICK_SCH_APP_REV_MAJOR, TICK_SCH_APP_REV_MINOR);
            break;

        case 1:
            TICK_SCH_AppData.HkTlm.Payload.CommandCounter      = 0;
            TICK_SCH_AppData.HkTlm.Payload.CommandErrorCounter = 0;
            TICK_SCH_AppData.HkTlm.Payload.MessagesSent        = 0;
            TICK_SCH_AppData.HkTlm.Payload.SendErrors          = 0;
            TICK_SCH_AppData.HkTlm.Payload.Restarts            = 0;
            CFE_EVS_SendEvent(TICK_SCH_RESET_INF_EID, CFE_EVS_EventType_INFORMATION, "counters reset");
            break;

        default:
            TICK_SCH_AppData.HkTlm.Payload.CommandErrorCounter++;
            CFE_EVS_SendEvent(TICK_SCH_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "invalid function code %u",
                              (unsigned int)FcnCode);
            break;
    }
}

static void TICK_SCH_SendHk(void)
{
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(TICK_SCH_AppData.HkTlm.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(TICK_SCH_AppData.HkTlm.TelemetryHeader), true);
}

/* --------------------------------------------------------------------------
 */

static int32 TICK_SCH_AppInit(void)
{
    CFE_Status_t Status;
    const struct
    {
        CFE_SB_MsgId_Atom_t Mid;
        const char         *What;
    } Subscriptions[] = {
        {BSK_LINK_SENSOR_FRAME_TLM_MID, "sensor frame (major frame)"},
        {TICK_SCH_CMD_MID, "commands"},
        {TICK_SCH_SEND_HK_MID, "housekeeping request"},
    };

    memset(&TICK_SCH_AppData, 0, sizeof(TICK_SCH_AppData));
    TICK_SCH_Restart();

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    CFE_MSG_Init(CFE_MSG_PTR(TICK_SCH_AppData.HkTlm.TelemetryHeader), CFE_SB_ValueToMsgId(TICK_SCH_HK_TLM_MID),
                 sizeof(TICK_SCH_AppData.HkTlm));

    Status = CFE_SB_CreatePipe(&TICK_SCH_AppData.Pipe, TICK_SCH_PIPE_DEPTH, "TICK_SCH.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(TICK_SCH_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed: 0x%08X",
                          (unsigned int)Status);
        return Status;
    }
    for (uint32 Index = 0; Index < sizeof(Subscriptions) / sizeof(Subscriptions[0]); ++Index)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(Subscriptions[Index].Mid), TICK_SCH_AppData.Pipe);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(TICK_SCH_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "%s subscribe failed: 0x%08X",
                              Subscriptions[Index].What, (unsigned int)Status);
            return Status;
        }
    }

    Status = CFE_TBL_Register(&TICK_SCH_AppData.TblHandle, TICK_SCH_TBL_NAME, sizeof(TICK_SCH_ScheduleTbl_t),
                              CFE_TBL_OPT_DEFAULT, TICK_SCH_ValidateTable);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(TICK_SCH_TBL_ERR_EID, CFE_EVS_EventType_ERROR, "schedule register failed: 0x%08X",
                          (unsigned int)Status);
        return Status;
    }
    Status = CFE_TBL_Load(TICK_SCH_AppData.TblHandle, CFE_TBL_SRC_FILE, TICK_SCH_TBL_FILE);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(TICK_SCH_TBL_ERR_EID, CFE_EVS_EventType_ERROR, "schedule %s not loaded: 0x%08X",
                          TICK_SCH_TBL_FILE, (unsigned int)Status);
        return Status;
    }
    TICK_SCH_ManageTable(true);

    CFE_EVS_SendEvent(TICK_SCH_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "tick_sch %d.%d.%d initialized: %u messages, sim-clock rows sent on sensor frames",
                      TICK_SCH_APP_VERSION, TICK_SCH_APP_REV_MAJOR, TICK_SCH_APP_REV_MINOR,
                      (unsigned int)TICK_SCH_AppData.HkTlm.Payload.ActiveEntries);
    return CFE_SUCCESS;
}

void TICK_SCH_AppMain(void)
{
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t     Status;

    if (TICK_SCH_AppInit() != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }

    while (CFE_ES_RunLoop(&RunStatus))
    {
        CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;
        size_t         Size  = 0;

        Status = CFE_SB_ReceiveBuffer(&BufPtr, TICK_SCH_AppData.Pipe,
                                      TICK_SCH_AppData.HasHostRows ? (int32)TICK_SCH_HOST_MIN_PERIOD_MS
                                                                   : CFE_SB_PEND_FOREVER);
        if (TICK_SCH_AppData.HasHostRows)
        {
            TICK_SCH_SendDue(TICK_SCH_CLOCK_HOST, TICK_SCH_HostMs() - TICK_SCH_AppData.HostEpochMs);
        }
        if (Status == CFE_SB_TIME_OUT)
        {
            continue;
        }
        if (Status != CFE_SUCCESS)
        {
            CFE_ES_WriteToSysLog("TICK_SCH exit: pipe read failed (%ld)\n", (long)Status);
            RunStatus = CFE_ES_RunStatus_APP_ERROR;
            continue;
        }

        CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
        CFE_MSG_GetSize(&BufPtr->Msg, &Size);
        switch (CFE_SB_MsgIdToValue(MsgId))
        {
            case BSK_LINK_SENSOR_FRAME_TLM_MID:
                if (Size == sizeof(BskSensorFrameTlm_t))
                {
                    TICK_SCH_MajorFrame(&((const BskSensorFrameTlm_t *)BufPtr)->Payload);
                }
                break;

            case TICK_SCH_CMD_MID:
                TICK_SCH_HandleCmd(BufPtr);
                break;

            case TICK_SCH_SEND_HK_MID:
                TICK_SCH_SendHk();
                break;

            default:
                TICK_SCH_AppData.HkTlm.Payload.CommandErrorCounter++;
                break;
        }
    }

    CFE_ES_WriteToSysLog("TICK_SCH exit: frames=%lu sent=%lu errors=%lu restarts=%lu\n",
                         (unsigned long)TICK_SCH_AppData.HkTlm.Payload.MajorFrames,
                         (unsigned long)TICK_SCH_AppData.HkTlm.Payload.MessagesSent,
                         (unsigned long)TICK_SCH_AppData.HkTlm.Payload.SendErrors,
                         (unsigned long)TICK_SCH_AppData.HkTlm.Payload.Restarts);
    CFE_ES_ExitApp(RunStatus);
}
