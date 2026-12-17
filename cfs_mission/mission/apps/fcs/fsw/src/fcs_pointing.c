/*
 * fcs pointing: SET_POINTING checks, the request frame to the simulation, and slew
 * supervision from BSK_LINK/GuidanceState against the FCS.Limits slew bounds.
 *
 * The mode catalogue is generated per vehicle from its scenario (orrery_tables.h).
 * A mode chooses the reference; SET_CONTROL_MODE decides whether the onboard
 * controller drives the wheels, and supervision runs only while it does. */

#include <math.h>
#include <string.h>

#include "cfe.h"
#include "fcs_app.h"
#include "fcs_events.h"
#include "orrery_tables.h"

static const FCS_PointingMode_t FCS_PointingModes[] = ORRERY_FCS_POINTING_MODES;

_Static_assert(sizeof(FCS_PointingModes) / sizeof(FCS_PointingModes[0]) >= ORRERY_FCS_POINTING_MODE_COUNT,
               "orrery_tables.h mode count exceeds its catalogue");

/** Name of a mode id for events, or "?" outside the catalogue. */
static const char *FCS_PointingName(uint64 ModeId)
{
    if (ModeId == 0 || ModeId > ORRERY_FCS_POINTING_MODE_COUNT)
    {
        return "?";
    }
    return FCS_PointingModes[ModeId - 1].Name;
}

/** Count a refused SET_POINTING; the caller sends the event saying why. */
static void FCS_PointingRefuse(void)
{
    FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
    FCS_AppData.HkTlm.Payload.PointingRefused++;
}

static void FCS_SetPointingState(uint8 State)
{
    FCS_AppData.HkTlm.Payload.PointingState = State;
}

void FCS_HandleSetPointing(const CFE_SB_Buffer_t *BufPtr)
{
    const FcsSetPointingCmd_t *Cmd = (const FcsSetPointingCmd_t *)BufPtr;
    const FCS_PointingMode_t  *Mode;
    size_t                     Size;
    uint8                      ModeId;
    uint8                      Count;

    CFE_MSG_GetSize(&BufPtr->Msg, &Size);
    if (Size != sizeof(FcsSetPointingCmd_t))
    {
        FCS_PointingRefuse();
        CFE_EVS_SendEvent(FCS_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "SET_POINTING length %u, expected %u: ignored",
                          (unsigned int)Size, (unsigned int)sizeof(FcsSetPointingCmd_t));
        return;
    }

    ModeId = Cmd->Payload.ModeId;
    Count  = Cmd->Payload.ParamCount;
    if (ModeId == 0 || ModeId > ORRERY_FCS_POINTING_MODE_COUNT)
    {
        FCS_PointingRefuse();
        CFE_EVS_SendEvent(FCS_POINTING_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SET_POINTING refused: mode %u unknown, this vehicle has modes 1..%u",
                          (unsigned int)ModeId, (unsigned int)ORRERY_FCS_POINTING_MODE_COUNT);
        return;
    }
    Mode = &FCS_PointingModes[ModeId - 1];
    if (Count != 0 && Count != Mode->Slots)
    {
        FCS_PointingRefuse();
        CFE_EVS_SendEvent(FCS_POINTING_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SET_POINTING refused: mode %u (%s) takes 0 or %u parameter values, got %u",
                          (unsigned int)ModeId, Mode->Name, (unsigned int)Mode->Slots, (unsigned int)Count);
        return;
    }
    for (uint8 Slot = 0; Slot < Count; ++Slot)
    {
        double Value = Cmd->Payload.Params[Slot];
        bool   Fits  = isfinite(Value) && Value >= Mode->Low[Slot] && Value <= Mode->High[Slot] &&
                    (!Mode->Whole[Slot] || Value == floor(Value));
        if (!Fits)
        {
            FCS_PointingRefuse();
            CFE_EVS_SendEvent(FCS_POINTING_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                              "SET_POINTING refused: mode %u (%s) parameter %u = %g, need %s[%g, %g]",
                              (unsigned int)ModeId, Mode->Name, (unsigned int)Slot, Value,
                              Mode->Whole[Slot] ? "a whole number in " : "", Mode->Low[Slot], Mode->High[Slot]);
            return;
        }
    }

    /* A later request replaces one that has not left yet. */
    FCS_AppData.PointingStaged      = 1;
    FCS_AppData.PointingStagedMode  = ModeId;
    FCS_AppData.PointingStagedCount = Count;
    memcpy(FCS_AppData.PointingStagedParams, Cmd->Payload.Params, sizeof(FCS_AppData.PointingStagedParams));
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    FCS_SetPointingState(FCS_POINTING_STAGED);
    FCS_ClearSafe(ModeId);
    CFE_EVS_SendEvent(FCS_POINTING_STAGED_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "pointing staged: mode %u (%s) with %u parameter values, applied at the next tick",
                      (unsigned int)ModeId, Mode->Name, (unsigned int)Count);
}

void FCS_EgressPointing(const BskSensorFrame_Payload_t *Sensor)
{
    BskPointingCmdTlm_t Pkt;
    CFE_Status_t        Status;

    if (!FCS_AppData.PointingStaged)
    {
        return;
    }
    FCS_AppData.PointingStaged = 0;

    memset(&Pkt, 0, sizeof(Pkt));
    CFE_MSG_Init(CFE_MSG_PTR(Pkt.TelemetryHeader), CFE_SB_ValueToMsgId(BSK_LINK_POINTING_COMMAND_TLM_MID),
                 sizeof(Pkt));
    Pkt.Payload.SimTimeS   = Sensor->SimTimeS;
    Pkt.Payload.Frame      = Sensor->Frame;
    Pkt.Payload.Seq        = FCS_AppData.PointingSeq + 1;
    Pkt.Payload.ModeId     = FCS_AppData.PointingStagedMode;
    Pkt.Payload.ParamCount = FCS_AppData.PointingStagedCount;
    memcpy(Pkt.Payload.Params, FCS_AppData.PointingStagedParams, sizeof(Pkt.Payload.Params));

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Pkt.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Pkt.TelemetryHeader), true);
    if (Status != CFE_SUCCESS)
    {
        FCS_AppData.HkTlm.Payload.PointingRefused++;
        FCS_SetPointingState(FCS_POINTING_IDLE);
        CFE_EVS_SendEvent(FCS_POINTING_SIM_ERR_EID, CFE_EVS_EventType_ERROR,
                          "pointing request publish rejected (0x%08X): mode unchanged", (unsigned int)Status);
        return;
    }
    FCS_AppData.PointingSeq     = Pkt.Payload.Seq;
    FCS_AppData.PointingSentSeq = Pkt.Payload.Seq;
}

/** Answer the request in flight from the simulation's LastSeq and LastResult. */
static void FCS_PointingAnswer(const BskGuidanceState_Payload_t *State)
{
    if (FCS_AppData.PointingSentSeq == 0 || State->LastSeq != FCS_AppData.PointingSentSeq)
    {
        return;
    }
    FCS_AppData.PointingSentSeq   = 0;
    FCS_AppData.PointingOffSinceS = State->SimTimeS;
    if (State->LastResult == FCS_POINTING_RESULT_APPLIED)
    {
        FCS_AppData.HkTlm.Payload.PointingAccepted++;
        FCS_SetPointingState(FCS_POINTING_SLEWING);
        CFE_EVS_SendEvent(FCS_POINTING_APPLY_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "pointing mode %llu (%s) in force from frame %llu, attitude error %.2f deg",
                          (unsigned long long)State->ActiveMode, FCS_PointingName(State->ActiveMode),
                          (unsigned long long)State->Frame, State->AttErrorDeg);
        return;
    }
    FCS_AppData.HkTlm.Payload.PointingRefused++;
    FCS_SetPointingState(FCS_POINTING_SLEWING);
    CFE_EVS_SendEvent(FCS_POINTING_SIM_ERR_EID, CFE_EVS_EventType_ERROR,
                      "pointing request %llu refused by the simulation: mode %llu (%s) stays in force",
                      (unsigned long long)State->LastSeq, (unsigned long long)State->ActiveMode,
                      FCS_PointingName(State->ActiveMode));
}

void FCS_IngestGuidance(const BskGuidanceState_Payload_t *State)
{
    uint8 Now;
    bool  Converged;

    FCS_AppData.GuidanceFramesReceived++;
    FCS_AppData.HkTlm.Payload.PointingMode = (uint8)State->ActiveMode;
    FCS_AppData.GuidanceAttErrorDeg  = State->AttErrorDeg;
    FCS_AppData.GuidanceRateErrorDps = State->RateErrorDps;
    FCS_AppData.GuidanceEngaged      = (State->Engaged && State->ReferenceValid) ? 1 : 0;
    FCS_PointingAnswer(State);
    if (FCS_AppData.PointingStaged || FCS_AppData.PointingSentSeq != 0)
    {
        return; /* supervision resumes once the simulation has answered */
    }

    Now = FCS_AppData.HkTlm.Payload.PointingState;
    if (!State->Engaged || !State->ReferenceValid)
    {
        FCS_SetPointingState(FCS_POINTING_IDLE);
        return;
    }
    if (Now == FCS_POINTING_IDLE || Now == FCS_POINTING_STAGED)
    {
        FCS_AppData.PointingOffSinceS = State->SimTimeS;
        Now                           = FCS_POINTING_SLEWING;
    }

    /* A completed slew holds until the error passes SlewDoneDeg by SlewRearmDeg, so drift
     * across the tolerance does not repeat "slew complete"; a new mode re-arms it. */
    if (Now == FCS_POINTING_CONVERGED)
    {
        Converged = State->AttErrorDeg <= FCS_AppData.Limits.SlewDoneDeg + FCS_AppData.Limits.SlewRearmDeg;
    }
    else
    {
        Converged = State->AttErrorDeg <= FCS_AppData.Limits.SlewDoneDeg &&
                    State->RateErrorDps <= FCS_AppData.Limits.SlewDoneRateDps;
    }
    if (Converged)
    {
        if (Now != FCS_POINTING_CONVERGED)
        {
            CFE_EVS_SendEvent(FCS_SLEW_DONE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "slew complete: mode %llu (%s), error %.3f deg, rate %.4f deg/s, %.1f s in mode",
                              (unsigned long long)State->ActiveMode, FCS_PointingName(State->ActiveMode),
                              State->AttErrorDeg, State->RateErrorDps, State->TimeInModeS);
        }
        FCS_SetPointingState(FCS_POINTING_CONVERGED);
        return;
    }
    if (Now == FCS_POINTING_CONVERGED)
    {
        FCS_AppData.PointingOffSinceS = State->SimTimeS;
        Now                           = FCS_POINTING_SLEWING;
    }
    if (Now == FCS_POINTING_SLEWING &&
        State->SimTimeS - FCS_AppData.PointingOffSinceS > FCS_AppData.Limits.SlewTimeoutS)
    {
        CFE_EVS_SendEvent(FCS_SLEW_SLOW_ERR_EID, CFE_EVS_EventType_ERROR,
                          "pointing not converging: mode %llu (%s), error %.2f deg, rate %.3f deg/s after %.0f s "
                          "off the reference (limit %g s)%s",
                          (unsigned long long)State->ActiveMode, FCS_PointingName(State->ActiveMode),
                          State->AttErrorDeg, State->RateErrorDps,
                          State->SimTimeS - FCS_AppData.PointingOffSinceS, FCS_AppData.Limits.SlewTimeoutS,
                          State->Saturated ? ", wheels saturated" : "");
        Now = FCS_POINTING_NOT_CONVERGING;
    }
    FCS_SetPointingState(Now);
}

void FCS_PointingRestart(void)
{
    FCS_AppData.PointingStaged  = 0;
    FCS_AppData.PointingSentSeq = 0;
    FCS_SetPointingState(FCS_POINTING_IDLE);
}
