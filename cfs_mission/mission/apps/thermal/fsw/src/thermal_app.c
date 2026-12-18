/*
 * thermal: heater thermostats (see thermal_app.h). Decisions act on gauge frames only and
 * carry the gauge's frame, so they replay identically at any pace.
 */
#include "thermal_app.h"

#include <string.h>

#include "orrery_tables.h"
#include "thermal_events.h"
#include "thermal_version.h"
#include "orrery_critical_tbl.h"

THERMAL_AppData_t THERMAL_AppData;

static const char *const THERMAL_HeaterNames[THERMAL_TBL_HEATERS] = ORRERY_THERMAL_HEATER_NAMES;

/* --------------------------------------------------------------------------
 */

static const char *THERMAL_Name(uint32 Heater)
{
    return THERMAL_HeaterNames[Heater][0] != '\0' ? THERMAL_HeaterNames[Heater] : "?";
}

/** Refuse a band outside the range or upside down, a switch past the PDU, a heater without a
 * gauge, and a control other than 0 or 1. */
static int32 THERMAL_ValidateSetpoints(void *TblPtr)
{
    const THERMAL_SetpointsTbl_t *Tbl = (const THERMAL_SetpointsTbl_t *)TblPtr;

    for (uint32 Heater = 0; Heater < THERMAL_TBL_HEATERS; ++Heater)
    {
        double Low  = Tbl->LowC[Heater];
        double High = Tbl->HighC[Heater];

        if (!(Low >= THERMAL_TBL_TEMP_MIN_C && Low <= THERMAL_TBL_TEMP_MAX_C) ||
            !(High >= THERMAL_TBL_TEMP_MIN_C && High <= THERMAL_TBL_TEMP_MAX_C) ||
            Tbl->Switch[Heater] > THERMAL_TBL_SWITCHES || Tbl->GaugeId[Heater] > THERMAL_TBL_GAUGE_MAX ||
            Tbl->Control[Heater] > 1)
        {
            CFE_EVS_SendEvent(THERMAL_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "Setpoints refused: heater %lu field out of range", (unsigned long)Heater);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
        if (Tbl->Switch[Heater] != 0 && (Low >= High || Tbl->GaugeId[Heater] == 0))
        {
            CFE_EVS_SendEvent(THERMAL_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "Setpoints refused: heater %lu needs LowC %.1f below HighC %.1f and a gauge",
                              (unsigned long)Heater, Low, High);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
    }
    return CFE_SUCCESS;
}

/** Serve table services; a newly committed THERMAL.Setpoints is in force from this reading. */
static void THERMAL_ManageTable(bool Boot)
{
    void                    *TblPtr = NULL;
    CFE_Status_t             Status;
    CFE_TBL_Info_t           Info;
    THERMAL_HkTlm_Payload_t *Hk = &THERMAL_AppData.HkTlm.Payload;

    CFE_TBL_Manage(THERMAL_AppData.TblHandle);
    Status = CFE_TBL_GetAddress(&TblPtr, THERMAL_AppData.TblHandle);
    if (Status == CFE_TBL_INFO_UPDATED || (Boot && Status == CFE_SUCCESS))
    {
        memcpy(&THERMAL_AppData.Setpoints, TblPtr, sizeof(THERMAL_AppData.Setpoints));
        Hk->HeaterCount = 0;
        for (uint32 Heater = 0; Heater < THERMAL_TBL_HEATERS; ++Heater)
        {
            Hk->HeaterControl[Heater] = (uint8)THERMAL_AppData.Setpoints.Control[Heater];
            Hk->LowC[Heater]          = THERMAL_AppData.Setpoints.LowC[Heater];
            Hk->HighC[Heater]         = THERMAL_AppData.Setpoints.HighC[Heater];
            Hk->HeaterCount += THERMAL_AppData.Setpoints.Switch[Heater] != 0 ? 1u : 0u;
        }
        Hk->SetpointsUpdates++;
        if (CFE_TBL_GetInfo(&Info, "THERMAL." THERMAL_SETPOINTS_TBL_NAME) == CFE_SUCCESS)
        {
            Hk->SetpointsCrc = Info.Crc;
        }
        CFE_EVS_SendEvent(THERMAL_TBL_UPDATE_EID, CFE_EVS_EventType_INFORMATION,
                          "Setpoints in force: %u heaters, crc 0x%08X", (unsigned int)Hk->HeaterCount,
                          (unsigned int)Hk->SetpointsCrc);
    }
    else if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(THERMAL_TBL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "Setpoints address unavailable: 0x%08X; the last good copy runs", (unsigned int)Status);
    }
    if (TblPtr != NULL)
    {
        CFE_TBL_ReleaseAddress(THERMAL_AppData.TblHandle);
    }
}

/* --------------------------------------------------------------------------
 */

static bool THERMAL_HeaterOn(uint32 Heater)
{
    uint32 Switch = THERMAL_AppData.Setpoints.Switch[Heater];

    return Switch != 0 && (THERMAL_AppData.OnMask & (1ull << (Switch - 1u))) != 0;
}

/** Ask eps to move a heater switch, stamped with the gauge frame the decision rode. */
static void THERMAL_Request(uint32 Heater, bool On, uint64 Frame)
{
    EpsSwitchReq_Payload_t *Req = &THERMAL_AppData.Request.Payload;

    Req->Switch    = (uint8)THERMAL_AppData.Setpoints.Switch[Heater];
    Req->State     = On ? 1u : 0u;
    Req->Requester = ORRERY_PDU_SOURCE_THERMOSTAT;
    Req->Frame     = Frame;
    CFE_SB_TransmitMsg(CFE_MSG_PTR(THERMAL_AppData.Request.CommandHeader), true);
    THERMAL_AppData.RequestFrame[Heater] = Frame;
    THERMAL_AppData.HkTlm.Payload.RequestsSent++;
}

/** Run every AUTO thermostat that reads this gauge. */
static void THERMAL_GaugeFrame(const BskThermalState_Payload_t *Reading)
{
    THERMAL_HkTlm_Payload_t *Hk = &THERMAL_AppData.HkTlm.Payload;

    THERMAL_ManageTable(false);
    Hk->GaugeFrames++;
    for (uint32 Heater = 0; Heater < THERMAL_TBL_HEATERS; ++Heater)
    {
        const THERMAL_SetpointsTbl_t *Tbl = &THERMAL_AppData.Setpoints;
        int8                          Was = THERMAL_AppData.Wanted[Heater];
        bool                          On;

        if (Tbl->Switch[Heater] == 0 || Tbl->GaugeId[Heater] != Reading->GaugeId)
        {
            continue;
        }
        Hk->ZoneTempC[Heater] = Reading->TempC;
        if (Hk->HeaterControl[Heater] == 0 || !THERMAL_AppData.HavePdu)
        {
            continue;
        }
        if (Reading->TempC < Tbl->LowC[Heater])
        {
            THERMAL_AppData.Wanted[Heater] = 1;
        }
        else if (Reading->TempC > Tbl->HighC[Heater])
        {
            THERMAL_AppData.Wanted[Heater] = 0;
        }
        if (THERMAL_AppData.Wanted[Heater] < 0)
        {
            continue;
        }
        On = THERMAL_AppData.Wanted[Heater] == 1;
        if (On == THERMAL_HeaterOn(Heater))
        {
            continue;
        }
        if (Was == THERMAL_AppData.Wanted[Heater] &&
            Reading->Frame < THERMAL_AppData.RequestFrame[Heater] + THERMAL_REREQUEST_FRAMES)
        {
            continue;
        }
        THERMAL_Request(Heater, On, Reading->Frame);
        if (Was != THERMAL_AppData.Wanted[Heater])
        {
            CFE_EVS_SendEvent(THERMAL_HEATER_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "heater %s %s: zone %.2f C %s %.2f C", THERMAL_Name(Heater), On ? "ON" : "OFF",
                              Reading->TempC, On ? "below" : "above", On ? Tbl->LowC[Heater] : Tbl->HighC[Heater]);
        }
    }
}

static void THERMAL_PduFrame(const BskPduState_Payload_t *Pdu)
{
    THERMAL_AppData.OnMask  = Pdu->OnMask;
    THERMAL_AppData.HavePdu = true;
    for (uint32 Heater = 0; Heater < THERMAL_TBL_HEATERS; ++Heater)
    {
        THERMAL_AppData.HkTlm.Payload.HeaterState[Heater] = THERMAL_HeaterOn(Heater) ? 1u : 0u;
    }
}

/* --------------------------------------------------------------------------
 */

static void THERMAL_HandleSetControl(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const ThermalSetControl_Payload_t *Cmd;
    THERMAL_HkTlm_Payload_t           *Hk = &THERMAL_AppData.HkTlm.Payload;
    uint32                             Heater;

    if (Size != sizeof(ThermalSetControlCmd_t))
    {
        Hk->CommandErrorCounter++;
        CFE_EVS_SendEvent(THERMAL_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "SET_CONTROL length %u, expected %u",
                          (unsigned int)Size, (unsigned int)sizeof(ThermalSetControlCmd_t));
        return;
    }
    Cmd    = &((const ThermalSetControlCmd_t *)BufPtr)->Payload;
    Heater = (uint32)Cmd->Heater - 1u;
    if (Cmd->Heater == 0 || Cmd->Heater > THERMAL_TBL_HEATERS || THERMAL_AppData.Setpoints.Switch[Heater] == 0 ||
        Cmd->Control > 1)
    {
        Hk->CommandErrorCounter++;
        CFE_EVS_SendEvent(THERMAL_CMD_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SET_CONTROL refused: heater %u control %u (%u heaters)", (unsigned int)Cmd->Heater,
                          (unsigned int)Cmd->Control, (unsigned int)Hk->HeaterCount);
        return;
    }
    Hk->HeaterControl[Heater]      = Cmd->Control;
    THERMAL_AppData.Wanted[Heater] = -1;
    Hk->CommandCounter++;
    CFE_EVS_SendEvent(THERMAL_CONTROL_INF_EID, CFE_EVS_EventType_INFORMATION, "heater %s under %s control",
                      THERMAL_Name(Heater), Cmd->Control ? "AUTO" : "MANUAL");
}

static void THERMAL_HandleCmd(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    CFE_MSG_FcnCode_t        FcnCode = 0;
    THERMAL_HkTlm_Payload_t *Hk      = &THERMAL_AppData.HkTlm.Payload;

    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    if (Size != sizeof(CFE_MSG_CommandHeader_t))
    {
        Hk->CommandErrorCounter++;
        CFE_EVS_SendEvent(THERMAL_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "command length %u, expected %u",
                          (unsigned int)Size, (unsigned int)sizeof(CFE_MSG_CommandHeader_t));
        return;
    }
    switch (FcnCode)
    {
        case 0:
            Hk->CommandCounter++;
            CFE_EVS_SendEvent(THERMAL_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION, "NOOP: thermal %d.%d.%d",
                              THERMAL_APP_VERSION, THERMAL_APP_REV_MAJOR, THERMAL_APP_REV_MINOR);
            break;

        case 1:
            Hk->CommandCounter      = 0;
            Hk->CommandErrorCounter = 0;
            Hk->RequestsSent        = 0;
            CFE_EVS_SendEvent(THERMAL_RESET_INF_EID, CFE_EVS_EventType_INFORMATION, "counters reset");
            break;

        default:
            Hk->CommandErrorCounter++;
            CFE_EVS_SendEvent(THERMAL_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "invalid function code %u",
                              (unsigned int)FcnCode);
            break;
    }
}

static void THERMAL_SendHk(void)
{
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(THERMAL_AppData.HkTlm.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(THERMAL_AppData.HkTlm.TelemetryHeader), true);
}

/* --------------------------------------------------------------------------
 */

static int32 THERMAL_AppInit(void)
{
    CFE_Status_t Status;
    bool         Recovered = false;
    const struct
    {
        CFE_SB_MsgId_Atom_t Mid;
        const char         *What;
    } Subscriptions[] = {
        {BSK_LINK_THERMAL_STATE_TLM_MID, "gauge readings"},
        {BSK_LINK_PDU_STATE_TLM_MID, "PDU state"},
        {THERMAL_CMD_MID, "commands"},
        {THERMAL_SET_CONTROL_MID, "control commands"},
        {THERMAL_SEND_HK_MID, "housekeeping request"},
    };

    memset(&THERMAL_AppData, 0, sizeof(THERMAL_AppData));
    memset(THERMAL_AppData.Wanted, -1, sizeof(THERMAL_AppData.Wanted));

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    CFE_MSG_Init(CFE_MSG_PTR(THERMAL_AppData.HkTlm.TelemetryHeader), CFE_SB_ValueToMsgId(THERMAL_HK_TLM_MID),
                 sizeof(THERMAL_AppData.HkTlm));
    CFE_MSG_Init(CFE_MSG_PTR(THERMAL_AppData.Request.CommandHeader), CFE_SB_ValueToMsgId(EPS_SWITCH_REQ_MID),
                 sizeof(THERMAL_AppData.Request));
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(THERMAL_AppData.Request.CommandHeader), 0);

    Status = CFE_SB_CreatePipe(&THERMAL_AppData.Pipe, THERMAL_PIPE_DEPTH, "THERMAL.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(THERMAL_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed: 0x%08X",
                          (unsigned int)Status);
        return Status;
    }
    for (uint32 Index = 0; Index < sizeof(Subscriptions) / sizeof(Subscriptions[0]); ++Index)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(Subscriptions[Index].Mid), THERMAL_AppData.Pipe);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(THERMAL_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "%s subscribe failed: 0x%08X",
                              Subscriptions[Index].What, (unsigned int)Status);
            return Status;
        }
    }

    Status = ORRERY_CriticalTblRegister(&THERMAL_AppData.TblHandle, THERMAL_SETPOINTS_TBL_NAME,
                                        sizeof(THERMAL_SetpointsTbl_t), THERMAL_ValidateSetpoints,
                                        THERMAL_SETPOINTS_TBL_FILE, &Recovered);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(THERMAL_TBL_ERR_EID, CFE_EVS_EventType_ERROR, "Setpoints %s not registered or loaded: 0x%08X",
                          THERMAL_SETPOINTS_TBL_FILE, (unsigned int)Status);
        return Status;
    }
    if (Recovered)
    {
        CFE_EVS_SendEvent(THERMAL_TBL_UPDATE_EID, CFE_EVS_EventType_INFORMATION,
                          "THERMAL.Setpoints recovered from the critical data store");
    }
    THERMAL_ManageTable(true);

    CFE_EVS_SendEvent(THERMAL_INIT_INF_EID, CFE_EVS_EventType_INFORMATION, "thermal %d.%d.%d initialized: %u heaters",
                      THERMAL_APP_VERSION, THERMAL_APP_REV_MAJOR, THERMAL_APP_REV_MINOR,
                      (unsigned int)THERMAL_AppData.HkTlm.Payload.HeaterCount);
    return CFE_SUCCESS;
}

void THERMAL_AppMain(void)
{
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t     Status;

    if (THERMAL_AppInit() != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }

    while (CFE_ES_RunLoop(&RunStatus))
    {
        CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;
        size_t         Size  = 0;

        Status = CFE_SB_ReceiveBuffer(&BufPtr, THERMAL_AppData.Pipe, CFE_SB_PEND_FOREVER);
        if (Status != CFE_SUCCESS)
        {
            CFE_ES_WriteToSysLog("THERMAL exit: pipe read failed (%ld)\n", (long)Status);
            RunStatus = CFE_ES_RunStatus_APP_ERROR;
            continue;
        }

        CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
        CFE_MSG_GetSize(&BufPtr->Msg, &Size);
        switch (CFE_SB_MsgIdToValue(MsgId))
        {
            case BSK_LINK_THERMAL_STATE_TLM_MID:
                if (Size == sizeof(BskThermalStateTlm_t))
                {
                    THERMAL_GaugeFrame(&((const BskThermalStateTlm_t *)BufPtr)->Payload);
                }
                break;

            case BSK_LINK_PDU_STATE_TLM_MID:
                if (Size == sizeof(BskPduStateTlm_t))
                {
                    THERMAL_PduFrame(&((const BskPduStateTlm_t *)BufPtr)->Payload);
                }
                break;

            case THERMAL_CMD_MID:
                THERMAL_HandleCmd(BufPtr, Size);
                break;

            case THERMAL_SET_CONTROL_MID:
                THERMAL_HandleSetControl(BufPtr, Size);
                break;

            case THERMAL_SEND_HK_MID:
                THERMAL_SendHk();
                break;

            default:
                THERMAL_AppData.HkTlm.Payload.CommandErrorCounter++;
                break;
        }
    }

    CFE_ES_WriteToSysLog("THERMAL exit: readings=%lu requests=%lu\n",
                         (unsigned long)THERMAL_AppData.HkTlm.Payload.GaugeFrames,
                         (unsigned long)THERMAL_AppData.HkTlm.Payload.RequestsSent);
    CFE_ES_ExitApp(RunStatus);
}
