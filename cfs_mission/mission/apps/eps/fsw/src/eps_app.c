/*
 * eps: PDU switching, onboard load shedding and bus reporting (see eps_app.h).
 * Shedding and restoring act on PDU state frames only, so they replay identically at any pace.
 */
#include "eps_app.h"

#include <string.h>

#include "eps_events.h"
#include "eps_version.h"
#include "orrery_tables.h"

EPS_AppData_t EPS_AppData;

static const char *const EPS_SwitchNames[EPS_TBL_SWITCHES] = ORRERY_EPS_SWITCH_NAMES;

/* --------------------------------------------------------------------------
 */

static bool EPS_IsEssential(uint32 Slot)
{
    return (ORRERY_EPS_ESSENTIAL_MASK & (1u << Slot)) != 0;
}

static bool EPS_IsOn(uint32 Slot)
{
    return (EPS_AppData.Pdu.OnMask & (1ull << Slot)) != 0;
}

static const char *EPS_Name(uint32 Slot)
{
    return Slot < EPS_TBL_SWITCHES && EPS_SwitchNames[Slot][0] != '\0' ? EPS_SwitchNames[Slot] : "?";
}

/** Refuse thresholds outside [0, 1], a restore at or under its shed threshold, a priority
 * without a threshold or on an essential switch, and timeouts or persistence out of range. */
static int32 EPS_ValidateShed(void *TblPtr)
{
    const EPS_ShedTbl_t *Tbl = (const EPS_ShedTbl_t *)TblPtr;

    if (!(Tbl->ArmTimeoutS > 0.0 && Tbl->ArmTimeoutS <= EPS_TBL_ARM_TIMEOUT_MAX_S) || Tbl->ShedEnable > 1 ||
        Tbl->CutoffRestore > 1 || Tbl->ShedPersistFrames < EPS_TBL_PERSIST_MIN ||
        Tbl->ShedPersistFrames > EPS_TBL_PERSIST_MAX)
    {
        CFE_EVS_SendEvent(EPS_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                          "Shed refused: ArmTimeoutS %.1f, ShedEnable %lu, CutoffRestore %lu or ShedPersistFrames "
                          "%lu out of range",
                          Tbl->ArmTimeoutS, (unsigned long)Tbl->ShedEnable, (unsigned long)Tbl->CutoffRestore,
                          (unsigned long)Tbl->ShedPersistFrames);
        return CFE_STATUS_VALIDATION_FAILURE;
    }
    for (uint32 Slot = 0; Slot < EPS_TBL_SWITCHES; ++Slot)
    {
        double Below = Tbl->ShedBelowSoc[Slot];
        double Above = Tbl->RestoreAboveSoc[Slot];

        if (!(Below >= 0.0 && Below <= 1.0) || !(Above >= 0.0 && Above <= 1.0) ||
            Tbl->ShedPriority[Slot] > EPS_TBL_SWITCHES)
        {
            CFE_EVS_SendEvent(EPS_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "Shed refused: slot %lu threshold or priority out of range", (unsigned long)Slot);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
        if (Tbl->ShedPriority[Slot] != 0 && (Below <= 0.0 || EPS_IsEssential(Slot)))
        {
            CFE_EVS_SendEvent(EPS_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "Shed refused: slot %lu (%s) has a priority but %s", (unsigned long)Slot,
                              EPS_Name(Slot), EPS_IsEssential(Slot) ? "is essential" : "no threshold");
            return CFE_STATUS_VALIDATION_FAILURE;
        }
        if (Above != 0.0 && Above <= Below)
        {
            CFE_EVS_SendEvent(EPS_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "Shed refused: slot %lu restores at %.2f, not above its shed threshold %.2f",
                              (unsigned long)Slot, Above, Below);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
    }
    return CFE_SUCCESS;
}

/** Serve table services; a newly committed EPS.Shed is in force from this frame. */
static void EPS_ManageTable(bool Boot)
{
    void            *TblPtr = NULL;
    CFE_Status_t     Status;
    CFE_TBL_Info_t   Info;

    CFE_TBL_Manage(EPS_AppData.TblHandle);
    Status = CFE_TBL_GetAddress(&TblPtr, EPS_AppData.TblHandle);
    if (Status == CFE_TBL_INFO_UPDATED || (Boot && Status == CFE_SUCCESS))
    {
        memcpy(&EPS_AppData.Shed, TblPtr, sizeof(EPS_AppData.Shed));
        EPS_AppData.HkTlm.Payload.ShedEnable = (uint8)EPS_AppData.Shed.ShedEnable;
        EPS_AppData.HkTlm.Payload.ShedUpdates++;
        if (CFE_TBL_GetInfo(&Info, "EPS." EPS_SHED_TBL_NAME) == CFE_SUCCESS)
        {
            EPS_AppData.HkTlm.Payload.ShedCrc = Info.Crc;
        }
        CFE_EVS_SendEvent(EPS_TBL_UPDATE_EID, CFE_EVS_EventType_INFORMATION,
                          "Shed in force: shedding %s, persist %lu frames, crc 0x%08X",
                          EPS_AppData.Shed.ShedEnable ? "enabled" : "disabled",
                          (unsigned long)EPS_AppData.Shed.ShedPersistFrames,
                          (unsigned int)EPS_AppData.HkTlm.Payload.ShedCrc);
    }
    else if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(EPS_TBL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "Shed address unavailable: 0x%08X; the last good copy runs", (unsigned int)Status);
    }
    if (TblPtr != NULL)
    {
        CFE_TBL_ReleaseAddress(EPS_AppData.TblHandle);
    }
}

/* --------------------------------------------------------------------------
 */

/** Send one switch command to the PDU, stamped with the frame it was decided on. */
static void EPS_Send(uint32 Slot, bool On, uint32 Source, uint64 Frame)
{
    BskPduCmd_Payload_t *Cmd = &EPS_AppData.PduCmd.Payload;

    Cmd->SimTimeS = EPS_AppData.Pdu.SimTimeS;
    Cmd->Frame    = Frame;
    Cmd->Switch   = Slot + 1;
    Cmd->State    = On ? 1u : 0u;
    Cmd->Source   = Source;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(EPS_AppData.PduCmd.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(EPS_AppData.PduCmd.TelemetryHeader), true);
    EPS_AppData.SentFrame[Slot] = Frame;
    EPS_AppData.HkTlm.Payload.SwitchCommands++;
}

static bool EPS_Pending(uint32 Slot)
{
    return EPS_AppData.SentFrame[Slot] != 0 && EPS_AppData.Pdu.Frame < EPS_AppData.SentFrame[Slot] + EPS_PENDING_FRAMES;
}

/** Shed the lowest-priority switch that has stayed below its threshold; at most one per frame. */
static void EPS_ShedOne(double Soc)
{
    uint32 Pick = EPS_TBL_SWITCHES;

    for (uint32 Slot = 0; Slot < EPS_AppData.Pdu.SwitchCount && Slot < EPS_TBL_SWITCHES; ++Slot)
    {
        uint32 Priority = EPS_AppData.Shed.ShedPriority[Slot];

        if (Priority == 0 || !EPS_IsOn(Slot) || Soc >= EPS_AppData.Shed.ShedBelowSoc[Slot])
        {
            EPS_AppData.BelowFrames[Slot] = 0;
            continue;
        }
        EPS_AppData.BelowFrames[Slot]++;
        if (EPS_AppData.BelowFrames[Slot] < EPS_AppData.Shed.ShedPersistFrames || EPS_Pending(Slot))
        {
            continue;
        }
        if (Pick == EPS_TBL_SWITCHES || Priority < EPS_AppData.Shed.ShedPriority[Pick])
        {
            Pick = Slot;
        }
    }
    if (Pick == EPS_TBL_SWITCHES)
    {
        return;
    }
    EPS_AppData.HeldShed[Pick]        = true;
    EPS_AppData.HeldByCutoff[Pick]    = false;
    EPS_AppData.BelowFrames[Pick] = 0;
    EPS_AppData.HkTlm.Payload.ShedEvents++;
    EPS_Send(Pick, false, ORRERY_PDU_SOURCE_SHED, EPS_AppData.Pdu.Frame);
    CFE_EVS_SendEvent(EPS_SHED_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "LOAD SHED: %s off at %.1f%% charge (below %.1f%%, priority %lu)", EPS_Name(Pick), Soc * 100.0,
                      EPS_AppData.Shed.ShedBelowSoc[Pick] * 100.0, (unsigned long)EPS_AppData.Shed.ShedPriority[Pick]);
}

/** Close the most important held switch whose restore threshold the charge has passed;
 * with CutoffOnly, only a switch the undervoltage cutoff opened. */
static void EPS_RestoreOne(double Soc, bool CutoffOnly)
{
    uint32 Pick = EPS_TBL_SWITCHES;

    for (uint32 Slot = 0; Slot < EPS_AppData.Pdu.SwitchCount && Slot < EPS_TBL_SWITCHES; ++Slot)
    {
        double Above = EPS_AppData.Shed.RestoreAboveSoc[Slot];

        if (!EPS_AppData.HeldShed[Slot] || (CutoffOnly && !EPS_AppData.HeldByCutoff[Slot]) || Above <= 0.0 ||
            Soc <= Above || EPS_IsOn(Slot) || EPS_Pending(Slot))
        {
            continue;
        }
        if (Pick == EPS_TBL_SWITCHES || EPS_AppData.Shed.ShedPriority[Slot] > EPS_AppData.Shed.ShedPriority[Pick])
        {
            Pick = Slot;
        }
    }
    if (Pick == EPS_TBL_SWITCHES)
    {
        return;
    }
    EPS_AppData.HeldShed[Pick]     = false;
    EPS_AppData.HeldByCutoff[Pick] = false;
    EPS_AppData.HkTlm.Payload.RestoreEvents++;
    EPS_Send(Pick, true, ORRERY_PDU_SOURCE_RESTORE, EPS_AppData.Pdu.Frame);
    CFE_EVS_SendEvent(EPS_RESTORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "load restored: %s on at %.1f%% charge (above %.1f%%)", EPS_Name(Pick), Soc * 100.0,
                      EPS_AppData.Shed.RestoreAboveSoc[Pick] * 100.0);
}

/** Take one PDU state frame: report it, follow the cutoff, then shed or restore. */
static void EPS_PduFrame(const BskPduState_Payload_t *Pdu)
{
    EPS_HkTlm_Payload_t *Hk         = &EPS_AppData.HkTlm.Payload;
    bool                 WasCutoff  = EPS_AppData.HavePdu && EPS_AppData.Pdu.Undervoltage != 0;
    uint32               Count      = Pdu->SwitchCount < EPS_TBL_SWITCHES ? (uint32)Pdu->SwitchCount : EPS_TBL_SWITCHES;
    double               Soc        = Pdu->SocFrac;

    EPS_ManageTable(false);
    memcpy(&EPS_AppData.Pdu, Pdu, sizeof(EPS_AppData.Pdu));
    EPS_AppData.HavePdu = true;
    Hk->PduFrames++;

    if (Pdu->Undervoltage != 0 && !WasCutoff)
    {
        CFE_EVS_SendEvent(EPS_CUTOFF_ERR_EID, CFE_EVS_EventType_CRITICAL,
                          "UNDERVOLTAGE CUTOFF: battery empty at %.2f V, non-essential switches open (mask 0x%02llX)",
                          Pdu->BusVoltageV, (unsigned long long)Pdu->TrippedMask);
    }
    else if (Pdu->Undervoltage == 0 && WasCutoff)
    {
        CFE_EVS_SendEvent(EPS_CUTOFF_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "undervoltage cutoff released at %.1f%% charge; opened switches %s", Soc * 100.0,
                          EPS_AppData.Shed.ShedEnable != 0 || EPS_AppData.Shed.CutoffRestore != 0
                              ? "close at their restore thresholds"
                              : "wait for a command");
    }

    /* A switch the cutoff opened rejoins the shed set, so its restore threshold brings it back
     * while shedding is on, or with shedding off when CutoffRestore is set. */
    for (uint32 Slot = 0; Slot < Count; ++Slot)
    {
        if ((Pdu->TrippedMask & (1ull << Slot)) != 0 && EPS_AppData.Shed.RestoreAboveSoc[Slot] > 0.0)
        {
            EPS_AppData.HeldShed[Slot]     = true;
            EPS_AppData.HeldByCutoff[Slot] = true;
        }
    }

    if (Hk->ArmedSwitch != 0 && Pdu->SimTimeS - EPS_AppData.ArmedAtS > EPS_AppData.Shed.ArmTimeoutS)
    {
        CFE_EVS_SendEvent(EPS_ARM_INF_EID, CFE_EVS_EventType_INFORMATION, "arm for %s expired",
                          EPS_Name(Hk->ArmedSwitch - 1u));
        Hk->ArmedSwitch = 0;
    }

    if (EPS_AppData.Shed.ShedEnable != 0 && Pdu->Undervoltage == 0)
    {
        EPS_ShedOne(Soc);
        EPS_RestoreOne(Soc, false);
    }
    else if (EPS_AppData.Shed.CutoffRestore != 0 && Pdu->Undervoltage == 0)
    {
        EPS_RestoreOne(Soc, true);
    }

    Hk->Undervoltage = Pdu->Undervoltage != 0 ? 1u : 0u;
    Hk->SwitchCount  = (uint8)Count;
    Hk->CutoffTrips  = (uint32)Pdu->CutoffTrips;
    Hk->PduRefused   = (uint32)Pdu->CommandsRefused;
    Hk->BusVoltageV  = Pdu->BusVoltageV;
    Hk->SocPercent   = Soc * 100.0;
    Hk->NetPowerW    = Pdu->NetPowerW;
    for (uint32 Slot = 0; Slot < EPS_TBL_SWITCHES; ++Slot)
    {
        uint8 State = EPS_STATE_OFF;

        if (Slot < Count && EPS_IsOn(Slot))
        {
            State = EPS_STATE_ON;
        }
        else if (Slot < Count && (Pdu->TrippedMask & (1ull << Slot)) != 0)
        {
            State = EPS_STATE_TRIPPED;
        }
        else if (Slot < Count && EPS_AppData.HeldShed[Slot])
        {
            State = EPS_STATE_SHED;
        }
        Hk->SwitchState[Slot]    = State;
        Hk->SwitchCurrentA[Slot] = Slot < Count ? Pdu->SwitchCurrentA[Slot] : 0.0;
    }
}

/* --------------------------------------------------------------------------
 */

static void EPS_RefuseSwitch(const char *Why, uint32 Switch)
{
    EPS_AppData.HkTlm.Payload.CommandErrorCounter++;
    CFE_EVS_SendEvent(EPS_SWITCH_ERR_EID, CFE_EVS_EventType_ERROR, "switch %lu (%s) refused: %s",
                      (unsigned long)Switch, Switch >= 1 ? EPS_Name(Switch - 1u) : "?", Why);
}

/** The ground's switch command: OFF, ON, or ARM before opening an essential switch. */
static void EPS_HandleSwitch(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const EpsSwitch_Payload_t *Cmd;
    EPS_HkTlm_Payload_t       *Hk = &EPS_AppData.HkTlm.Payload;
    uint32                     Slot;

    if (Size != sizeof(EpsSwitchCmd_t))
    {
        Hk->CommandErrorCounter++;
        CFE_EVS_SendEvent(EPS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "SWITCH length %u, expected %u",
                          (unsigned int)Size, (unsigned int)sizeof(EpsSwitchCmd_t));
        return;
    }
    Cmd  = &((const EpsSwitchCmd_t *)BufPtr)->Payload;
    Slot = (uint32)Cmd->Switch - 1u;
    if (Cmd->Switch == 0 || Cmd->Switch > ORRERY_EPS_SWITCH_COUNT)
    {
        EPS_RefuseSwitch("no such switch", Cmd->Switch);
        return;
    }
    if (!EPS_AppData.HavePdu)
    {
        EPS_RefuseSwitch("no PDU state yet", Cmd->Switch);
        return;
    }
    switch (Cmd->Action)
    {
        case EPS_ACTION_ARM:
            if (!EPS_IsEssential(Slot) || Cmd->Switch == ORRERY_EPS_COMPUTER_SWITCH)
            {
                EPS_RefuseSwitch(Cmd->Switch == ORRERY_EPS_COMPUTER_SWITCH ? "the flight computer's feed never opens"
                                                                          : "only an essential switch is armed",
                                 Cmd->Switch);
                return;
            }
            Hk->ArmedSwitch       = Cmd->Switch;
            EPS_AppData.ArmedAtS = EPS_AppData.Pdu.SimTimeS;
            Hk->CommandCounter++;
            CFE_EVS_SendEvent(EPS_ARM_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "%s armed: OFF within %.0f s opens it", EPS_Name(Slot), EPS_AppData.Shed.ArmTimeoutS);
            return;

        case EPS_ACTION_OFF:
            if (Cmd->Switch == ORRERY_EPS_COMPUTER_SWITCH)
            {
                EPS_RefuseSwitch("the flight computer's feed never opens", Cmd->Switch);
                return;
            }
            if (EPS_IsEssential(Slot))
            {
                if (Hk->ArmedSwitch != Cmd->Switch)
                {
                    EPS_RefuseSwitch("essential: ARM it first", Cmd->Switch);
                    return;
                }
                Hk->ArmedSwitch = 0;
            }
            EPS_AppData.HeldShed[Slot]     = false;
            EPS_AppData.HeldByCutoff[Slot] = false;
            EPS_Send(Slot, false, ORRERY_PDU_SOURCE_GROUND, EPS_AppData.Pdu.Frame);
            break;

        case EPS_ACTION_ON:
            if (EPS_AppData.Pdu.Undervoltage != 0 && !EPS_IsEssential(Slot))
            {
                EPS_RefuseSwitch("the undervoltage cutoff holds it open", Cmd->Switch);
                return;
            }
            EPS_AppData.HeldShed[Slot]        = false;
            EPS_AppData.HeldByCutoff[Slot]    = false;
            EPS_AppData.BelowFrames[Slot] = 0;
            EPS_Send(Slot, true, ORRERY_PDU_SOURCE_GROUND, EPS_AppData.Pdu.Frame);
            break;

        default:
            Hk->CommandErrorCounter++;
            CFE_EVS_SendEvent(EPS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "SWITCH action %u is not OFF, ON or ARM",
                              (unsigned int)Cmd->Action);
            return;
    }
    Hk->CommandCounter++;
    CFE_EVS_SendEvent(EPS_SWITCH_INF_EID, CFE_EVS_EventType_INFORMATION, "switch %s %s sent (ground)",
                      EPS_Name(Slot), Cmd->Action == EPS_ACTION_ON ? "ON" : "OFF");
}

/** An onboard request (thermal) for a heater switch; refused while shed or cut off. */
static void EPS_HandleRequest(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const EpsSwitchReq_Payload_t *Req;
    EPS_HkTlm_Payload_t          *Hk = &EPS_AppData.HkTlm.Payload;
    uint32                        Slot;
    const char                   *Why = NULL;

    if (Size != sizeof(EpsSwitchReqCmd_t))
    {
        Hk->RequestsRefused++;
        return;
    }
    Req  = &((const EpsSwitchReqCmd_t *)BufPtr)->Payload;
    Slot = (uint32)Req->Switch - 1u;
    if (Req->Switch == 0 || Req->Switch > ORRERY_EPS_SWITCH_COUNT || (ORRERY_EPS_HEATER_MASK & (1u << Slot)) == 0)
    {
        Why = "not a heater switch";
    }
    else if (!EPS_AppData.HavePdu)
    {
        Why = "no PDU state yet";
    }
    else if (Req->State != 0 && EPS_AppData.HeldShed[Slot])
    {
        Why = "held off by load shedding";
    }
    else if (Req->State != 0 && EPS_AppData.Pdu.Undervoltage != 0)
    {
        Why = "the undervoltage cutoff holds it open";
    }
    if (Why != NULL)
    {
        Hk->RequestsRefused++;
        if (Req->Switch >= 1 && Req->Switch <= EPS_TBL_SWITCHES && !EPS_AppData.RequestRefusalReported[Slot])
        {
            EPS_AppData.RequestRefusalReported[Slot] = true;
            CFE_EVS_SendEvent(EPS_REQ_ERR_EID, CFE_EVS_EventType_INFORMATION, "request for %s %s refused: %s",
                              EPS_Name(Slot), Req->State ? "ON" : "OFF", Why);
        }
        return;
    }
    EPS_AppData.RequestRefusalReported[Slot] = false;
    Hk->RequestsHonoured++;
    EPS_Send(Slot, Req->State != 0, ORRERY_PDU_SOURCE_THERMOSTAT, Req->Frame);
}

static void EPS_HandleCmd(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    CFE_MSG_FcnCode_t    FcnCode = 0;
    EPS_HkTlm_Payload_t *Hk      = &EPS_AppData.HkTlm.Payload;

    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    if (Size != sizeof(CFE_MSG_CommandHeader_t))
    {
        Hk->CommandErrorCounter++;
        CFE_EVS_SendEvent(EPS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "command length %u, expected %u",
                          (unsigned int)Size, (unsigned int)sizeof(CFE_MSG_CommandHeader_t));
        return;
    }

    switch (FcnCode)
    {
        case 0:
            Hk->CommandCounter++;
            CFE_EVS_SendEvent(EPS_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION, "NOOP: eps %d.%d.%d",
                              EPS_APP_VERSION, EPS_APP_REV_MAJOR, EPS_APP_REV_MINOR);
            break;

        case 1:
            Hk->CommandCounter      = 0;
            Hk->CommandErrorCounter = 0;
            Hk->ShedEvents          = 0;
            Hk->RestoreEvents       = 0;
            Hk->SwitchCommands      = 0;
            Hk->RequestsHonoured    = 0;
            Hk->RequestsRefused     = 0;
            CFE_EVS_SendEvent(EPS_RESET_INF_EID, CFE_EVS_EventType_INFORMATION, "counters reset");
            break;

        case 2:
        case 3:
            EPS_AppData.Shed.ShedEnable = FcnCode == 2 ? 1u : 0u;
            Hk->ShedEnable              = (uint8)EPS_AppData.Shed.ShedEnable;
            memset(EPS_AppData.BelowFrames, 0, sizeof(EPS_AppData.BelowFrames));
            Hk->CommandCounter++;
            CFE_EVS_SendEvent(EPS_SHED_MODE_INF_EID, CFE_EVS_EventType_INFORMATION, "load shedding %s",
                              FcnCode == 2 ? "ENABLED" : "DISABLED");
            break;

        default:
            Hk->CommandErrorCounter++;
            CFE_EVS_SendEvent(EPS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "invalid function code %u",
                              (unsigned int)FcnCode);
            break;
    }
}

static void EPS_SendHk(void)
{
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(EPS_AppData.HkTlm.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(EPS_AppData.HkTlm.TelemetryHeader), true);
}

/* --------------------------------------------------------------------------
 */

static int32 EPS_AppInit(void)
{
    CFE_Status_t Status;
    const struct
    {
        CFE_SB_MsgId_Atom_t Mid;
        const char         *What;
    } Subscriptions[] = {
        {BSK_LINK_PDU_STATE_TLM_MID, "PDU state"},
        {EPS_CMD_MID, "commands"},
        {EPS_SWITCH_MID, "switch commands"},
        {EPS_SWITCH_REQ_MID, "switch requests"},
        {EPS_SEND_HK_MID, "housekeeping request"},
    };

    memset(&EPS_AppData, 0, sizeof(EPS_AppData));

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    CFE_MSG_Init(CFE_MSG_PTR(EPS_AppData.HkTlm.TelemetryHeader), CFE_SB_ValueToMsgId(EPS_HK_TLM_MID),
                 sizeof(EPS_AppData.HkTlm));
    CFE_MSG_Init(CFE_MSG_PTR(EPS_AppData.PduCmd.TelemetryHeader), CFE_SB_ValueToMsgId(BSK_LINK_PDU_COMMAND_TLM_MID),
                 sizeof(EPS_AppData.PduCmd));

    Status = CFE_SB_CreatePipe(&EPS_AppData.Pipe, EPS_PIPE_DEPTH, "EPS.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(EPS_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed: 0x%08X",
                          (unsigned int)Status);
        return Status;
    }
    for (uint32 Index = 0; Index < sizeof(Subscriptions) / sizeof(Subscriptions[0]); ++Index)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(Subscriptions[Index].Mid), EPS_AppData.Pipe);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(EPS_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "%s subscribe failed: 0x%08X",
                              Subscriptions[Index].What, (unsigned int)Status);
            return Status;
        }
    }

    Status = CFE_TBL_Register(&EPS_AppData.TblHandle, EPS_SHED_TBL_NAME, sizeof(EPS_ShedTbl_t), CFE_TBL_OPT_DEFAULT,
                              EPS_ValidateShed);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(EPS_TBL_ERR_EID, CFE_EVS_EventType_ERROR, "Shed register failed: 0x%08X",
                          (unsigned int)Status);
        return Status;
    }
    Status = CFE_TBL_Load(EPS_AppData.TblHandle, CFE_TBL_SRC_FILE, EPS_SHED_TBL_FILE);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(EPS_TBL_ERR_EID, CFE_EVS_EventType_ERROR, "Shed %s not loaded: 0x%08X", EPS_SHED_TBL_FILE,
                          (unsigned int)Status);
        return Status;
    }
    EPS_ManageTable(true);

    CFE_EVS_SendEvent(EPS_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "eps %d.%d.%d initialized: %u switches, load shedding %s", EPS_APP_VERSION, EPS_APP_REV_MAJOR,
                      EPS_APP_REV_MINOR, (unsigned int)ORRERY_EPS_SWITCH_COUNT,
                      EPS_AppData.Shed.ShedEnable ? "enabled" : "disabled");
    return CFE_SUCCESS;
}

void EPS_AppMain(void)
{
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t     Status;

    if (EPS_AppInit() != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }

    while (CFE_ES_RunLoop(&RunStatus))
    {
        CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;
        size_t         Size  = 0;

        Status = CFE_SB_ReceiveBuffer(&BufPtr, EPS_AppData.Pipe, CFE_SB_PEND_FOREVER);
        if (Status != CFE_SUCCESS)
        {
            CFE_ES_WriteToSysLog("EPS exit: pipe read failed (%ld)\n", (long)Status);
            RunStatus = CFE_ES_RunStatus_APP_ERROR;
            continue;
        }

        CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
        CFE_MSG_GetSize(&BufPtr->Msg, &Size);
        switch (CFE_SB_MsgIdToValue(MsgId))
        {
            case BSK_LINK_PDU_STATE_TLM_MID:
                if (Size == sizeof(BskPduStateTlm_t))
                {
                    EPS_PduFrame(&((const BskPduStateTlm_t *)BufPtr)->Payload);
                }
                break;

            case EPS_CMD_MID:
                EPS_HandleCmd(BufPtr, Size);
                break;

            case EPS_SWITCH_MID:
                EPS_HandleSwitch(BufPtr, Size);
                break;

            case EPS_SWITCH_REQ_MID:
                EPS_HandleRequest(BufPtr, Size);
                break;

            case EPS_SEND_HK_MID:
                EPS_SendHk();
                break;

            default:
                EPS_AppData.HkTlm.Payload.CommandErrorCounter++;
                break;
        }
    }

    CFE_ES_WriteToSysLog("EPS exit: frames=%lu sheds=%lu restores=%lu commands=%lu\n",
                         (unsigned long)EPS_AppData.HkTlm.Payload.PduFrames,
                         (unsigned long)EPS_AppData.HkTlm.Payload.ShedEvents,
                         (unsigned long)EPS_AppData.HkTlm.Payload.RestoreEvents,
                         (unsigned long)EPS_AppData.HkTlm.Payload.SwitchCommands);
    CFE_ES_ExitApp(RunStatus);
}
