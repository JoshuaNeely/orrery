/*
 * fcs magnetorquer laws: B-dot detumble and magnetic wheel unloading.
 *
 * Both run on the magnetometer reading in BSK_LINK_ONBOARD_STATE_TLM, which fcs sees one
 * frame late, and send one BSK_LINK_DIPOLE_COMMAND_TLM per frame while they drive the rods.
 * The rod and wheel geometry comes from orrery_tables.h; FCS.Momentum holds the gains.
 */
#include <math.h>
#include <string.h>

#include "cfe.h"
#include "fcs_app.h"
#include "fcs_events.h"
#include "orrery_msgids.h"
#include "orrery_tables.h"

#define FCS_RAD_TO_DEG (180.0 / M_PI)

/* Body dipole to rod dipoles (pseudo-inverse of the rod axes) and each rod's rated dipole. */
static const double FCS_TorquerSteering[ORRERY_MAX_TORQUERS][FCS_AXES] = ORRERY_FCS_TORQUER_STEERING;
static const double FCS_TorquerMaxDipole[ORRERY_MAX_TORQUERS]           = ORRERY_FCS_TORQUER_MAX_DIPOLE;
static const double FCS_WheelAxes[ORRERY_MAX_WHEELS][FCS_AXES]          = ORRERY_FCS_WHEEL_AXES;
static const double FCS_MagDcmBS[FCS_AXES][FCS_AXES]                    = ORRERY_FCS_MAG_DCM_BS;

/** True when the vehicle carries rods and a magnetometer to drive them from. */
static bool FCS_HasTorquerPath(void)
{
    return ORRERY_FCS_TORQUER_COUNT > 0 && ORRERY_FCS_HAS_MAGNETOMETER;
}

/** Store a magnetometer reading in the body frame and the wheel momentum from one onboard state. */
void FCS_IngestMagnetometer(const BskOnboardState_Payload_t *State)
{
    uint32 Wheels = (uint32)State->WheelCount;

    memcpy(FCS_AppData.MagPrevB, FCS_AppData.MagB, sizeof(FCS_AppData.MagB));
    FCS_AppData.MagPrevTimeS = FCS_AppData.MagTimeS;
    for (uint8 Row = 0; Row < FCS_AXES; ++Row)
    {
        FCS_AppData.MagB[Row] = 0.0;
        for (uint8 Col = 0; Col < FCS_AXES; ++Col)
        {
            FCS_AppData.MagB[Row] += FCS_MagDcmBS[Row][Col] * State->MagB[Col];
        }
    }
    FCS_AppData.MagTimeS = State->SimTimeS;
    FCS_AppData.MagSamples++;

    if (Wheels > ORRERY_FCS_WHEEL_COUNT)
    {
        Wheels = ORRERY_FCS_WHEEL_COUNT;
    }
    memset(FCS_AppData.WheelMomentumB, 0, sizeof(FCS_AppData.WheelMomentumB));
    for (uint32 Wheel = 0; Wheel < Wheels; ++Wheel)
    {
        for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
        {
            FCS_AppData.WheelMomentumB[Axis] +=
                ORRERY_FCS_WHEEL_JS * State->WheelSpeeds[Wheel] * FCS_WheelAxes[Wheel][Axis];
        }
    }
}

/** Norm of the wheel momentum minus FCS.Momentum UnloadTargetNms [N m s]. */
double FCS_MomentumError(void)
{
    double Sum = 0.0;

    for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
    {
        double Error = FCS_AppData.WheelMomentumB[Axis] - FCS_AppData.Momentum.UnloadTargetNms[Axis];
        Sum += Error * Error;
    }
    return sqrt(Sum);
}

/** True when UNLOAD_START would start unloading now. */
bool FCS_UnloadArmed(void)
{
    return FCS_HasTorquerPath() && FCS_AppData.Momentum.UnloadEnable == 1 && !FCS_AppData.UnloadActive &&
           FCS_AppData.Mode != FCS_MODE_DETUMBLE;
}

/** Forget the magnetometer history and stop unloading when the simulation restarts. */
void FCS_MomentumRestart(void)
{
    FCS_AppData.MagSamples         = 0;
    FCS_AppData.UnloadActive       = 0;
    FCS_AppData.DetumbleCalmFrames = 0;
    FCS_AppData.HkTlm.Payload.UnloadState = FCS_UNLOAD_IDLE;
    memset(FCS_AppData.WheelMomentumB, 0, sizeof(FCS_AppData.WheelMomentumB));
}

/** Map a body dipole onto the rods, scaled down together so no rod exceeds its rated dipole. */
static void FCS_MapDipole(const double BodyDipole[FCS_AXES], double Rods[ORRERY_MAX_TORQUERS])
{
    double Scale = 1.0;

    memset(Rods, 0, sizeof(double) * ORRERY_MAX_TORQUERS);
    for (uint8 Rod = 0; Rod < ORRERY_FCS_TORQUER_COUNT; ++Rod)
    {
        for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
        {
            Rods[Rod] += FCS_TorquerSteering[Rod][Axis] * BodyDipole[Axis];
        }
        if (FCS_TorquerMaxDipole[Rod] > 0.0 && fabs(Rods[Rod]) / FCS_TorquerMaxDipole[Rod] > Scale)
        {
            Scale = fabs(Rods[Rod]) / FCS_TorquerMaxDipole[Rod];
        }
    }
    for (uint8 Rod = 0; Rod < ORRERY_FCS_TORQUER_COUNT; ++Rod)
    {
        Rods[Rod] /= Scale;
    }
}

/** Publish one frame of rod dipoles; the simulation applies it for this tick only. */
static void FCS_EgressDipoles(const BskSensorFrame_Payload_t *Sensor, const double Rods[ORRERY_MAX_TORQUERS])
{
    BskDipoleCmdTlm_t Cmd;
    CFE_Status_t      Status;

    memset(&Cmd, 0, sizeof(Cmd));
    CFE_MSG_Init(CFE_MSG_PTR(Cmd.TelemetryHeader), CFE_SB_ValueToMsgId(BSK_LINK_DIPOLE_COMMAND_TLM_MID), sizeof(Cmd));
    Cmd.Payload.SimTimeS = Sensor->SimTimeS;
    Cmd.Payload.Frame    = Sensor->Frame;
    Cmd.Payload.RodCount = ORRERY_FCS_TORQUER_COUNT;
    memcpy(Cmd.Payload.Dipoles, Rods, sizeof(Cmd.Payload.Dipoles));
    memcpy(FCS_AppData.HkTlm.Payload.DipoleCmd, Rods, sizeof(FCS_AppData.HkTlm.Payload.DipoleCmd));

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Cmd.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Cmd.TelemetryHeader), true);
    if (Status == CFE_SUCCESS)
    {
        FCS_AppData.HkTlm.Payload.DipoleFramesSent++;
    }
    else
    {
        if (FCS_AppData.DipolePublishFailCount == 0)
        {
            CFE_EVS_SendEvent(FCS_DIPOLE_ERR_EID, CFE_EVS_EventType_ERROR, "dipole frame publish rejected: 0x%08X",
                              (unsigned int)Status);
        }
        FCS_AppData.DipolePublishFailCount++;
    }
}

/** B-dot: dipole = -BdotGain * dB/dt from the two newest magnetometer readings. */
static bool FCS_BdotDipole(double BodyDipole[FCS_AXES])
{
    double Dt = FCS_AppData.MagTimeS - FCS_AppData.MagPrevTimeS;

    if (FCS_AppData.MagSamples < 2 || !(Dt > 0.0))
    {
        return false;
    }
    for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
    {
        BodyDipole[Axis] =
            -FCS_AppData.Momentum.BdotGain * (FCS_AppData.MagB[Axis] - FCS_AppData.MagPrevB[Axis]) / Dt;
    }
    return true;
}

/** Unloading dipole: m = B x tau / |B|^2 with tau = -UnloadGain * (h - target). */
static bool FCS_UnloadDipole(double BodyDipole[FCS_AXES])
{
    const double *B = FCS_AppData.MagB;
    double        Tau[FCS_AXES];
    double        B2 = B[0] * B[0] + B[1] * B[1] + B[2] * B[2];

    if (FCS_AppData.MagSamples == 0 || !(B2 > 1.0e-18))
    {
        return false;
    }
    for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
    {
        Tau[Axis] = -FCS_AppData.Momentum.UnloadGain *
                    (FCS_AppData.WheelMomentumB[Axis] - FCS_AppData.Momentum.UnloadTargetNms[Axis]);
    }
    BodyDipole[0] = (B[1] * Tau[2] - B[2] * Tau[1]) / B2;
    BodyDipole[1] = (B[2] * Tau[0] - B[0] * Tau[2]) / B2;
    BodyDipole[2] = (B[0] * Tau[1] - B[1] * Tau[0]) / B2;
    return true;
}

/** Return the momentum_high actionpoint to ACTIVE: LC sets an actionpoint PASSIVE once it fires. */
static void FCS_RearmUnloadRule(void)
{
#if ORRERY_FAULT_PROTECTION && ORRERY_FCS_UNLOAD_AP != 0xFFFFu
    OrreryLcSetApStateCmd_t Cmd;

    memset(&Cmd, 0, sizeof(Cmd));
    CFE_MSG_Init(CFE_MSG_PTR(Cmd.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_LC_CMD_MID), sizeof(Cmd));
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(Cmd.CommandHeader), ORRERY_LC_SET_AP_STATE_CC);
    Cmd.Payload.APNumber   = (uint16)ORRERY_FCS_UNLOAD_AP;
    Cmd.Payload.NewAPState = ORRERY_LC_APSTATE_ACTIVE;
    CFE_SB_TransmitMsg(CFE_MSG_PTR(Cmd.CommandHeader), true);
#endif
}

/** Stop unloading and report why. */
static void FCS_EndUnload(const char *Why)
{
    FCS_AppData.UnloadActive              = 0;
    FCS_AppData.HkTlm.Payload.UnloadState = FCS_UNLOAD_IDLE;
    FCS_RearmUnloadRule();
    CFE_EVS_SendEvent(FCS_UNLOAD_STOP_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "wheel unloading stopped (%s): |h - target| %.4f N m s", Why, FCS_MomentumError());
}

/**
 * Run one frame of the magnetorquer laws: the DETUMBLE handovers and exit check, B-dot in
 * DETUMBLE, unloading otherwise. Called after the torque frame and before the ack.
 */
void FCS_MomentumStep(const BskSensorFrame_Payload_t *Sensor)
{
    double BodyDipole[FCS_AXES] = {0.0, 0.0, 0.0};
    double Rods[ORRERY_MAX_TORQUERS];
    double Rate2 = 0.0;
    bool   Drive = false;

    for (uint8 Axis = 0; Axis < FCS_AXES; ++Axis)
    {
        Rate2 += Sensor->OmegaBnB[Axis] * Sensor->OmegaBnB[Axis];
    }
    FCS_AppData.BodyRateDps = sqrt(Rate2) * FCS_RAD_TO_DEG;

    /* DETUMBLE entry takes the wheels from onboard control, then the rods from any onboard law. */
    if (FCS_AppData.DetumbleHandoverStaged == 1)
    {
        FCS_AppData.DetumbleHandoverStaged = 2;
        if (ORRERY_FCS_WHEEL_COUNT > 0 && ORRERY_FCS_WHEELS_ONBOARD)
        {
            FCS_EgressControlModeFrame(Sensor, FCS_CONTROL_MODE_POINTING, FCS_OWNER_GROUND);
        }
    }
    else if (FCS_AppData.DetumbleHandoverStaged == 2)
    {
        FCS_AppData.DetumbleHandoverStaged = 0;
        if (ORRERY_FCS_TORQUERS_ONBOARD)
        {
            FCS_EgressControlModeFrame(Sensor, FCS_CONTROL_MODE_MOMENTUM, FCS_OWNER_GROUND);
        }
    }

    if (FCS_AppData.Mode == FCS_MODE_DETUMBLE)
    {
        if (FCS_AppData.BodyRateDps < FCS_AppData.Momentum.DetumbleExitRateDps)
        {
            FCS_AppData.DetumbleCalmFrames++;
        }
        else
        {
            FCS_AppData.DetumbleCalmFrames = 0;
        }
        if (FCS_AppData.DetumbleCalmFrames >= FCS_AppData.Momentum.DetumbleExitFrames)
        {
            CFE_EVS_SendEvent(FCS_DETUMBLE_DONE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "detumble complete: body rate %.3f deg/s under %.3f deg/s for %u frames "
                              "(t=%.1fs): DETUMBLE->SAFE",
                              FCS_AppData.BodyRateDps, FCS_AppData.Momentum.DetumbleExitRateDps,
                              (unsigned int)FCS_AppData.DetumbleCalmFrames, Sensor->SimTimeS);
            FCS_AppData.DetumbleCalmFrames = 0;
            FCS_TripToSafe();
            memset(FCS_AppData.HkTlm.Payload.DipoleCmd, 0, sizeof(FCS_AppData.HkTlm.Payload.DipoleCmd));
            return;
        }
        Drive = FCS_BdotDipole(BodyDipole);
    }
    else if (FCS_AppData.UnloadActive)
    {
        if (FCS_MomentumError() < FCS_AppData.Momentum.UnloadStopNms)
        {
            FCS_AppData.UnloadActive              = 0;
            FCS_AppData.HkTlm.Payload.UnloadState = FCS_UNLOAD_IDLE;
            FCS_AppData.HkTlm.Payload.UnloadsCompleted++;
            FCS_RearmUnloadRule();
            memset(FCS_AppData.HkTlm.Payload.DipoleCmd, 0, sizeof(FCS_AppData.HkTlm.Payload.DipoleCmd));
            CFE_EVS_SendEvent(FCS_UNLOAD_DONE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "wheel unloading complete: |h - target| %.4f N m s under %.4f (t=%.1fs)",
                              FCS_MomentumError(), FCS_AppData.Momentum.UnloadStopNms, Sensor->SimTimeS);
            return;
        }
        Drive = FCS_UnloadDipole(BodyDipole);
    }

    if (Drive)
    {
        FCS_MapDipole(BodyDipole, Rods);
        FCS_EgressDipoles(Sensor, Rods);
    }
}

/** DETUMBLE command: B-dot on the rods until the body rate settles, then SAFE. */
void FCS_HandleDetumble(void)
{
    if (!FCS_HasTorquerPath() || FCS_AppData.Mode == FCS_MODE_DETUMBLE)
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_DETUMBLE_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                          "DETUMBLE refused: %s",
                          FCS_AppData.Mode == FCS_MODE_DETUMBLE
                              ? "already in DETUMBLE"
                              : "the vehicle needs magnetorquers and a magnetometer");
        return;
    }
    if (FCS_AppData.UnloadActive)
    {
        FCS_EndUnload("DETUMBLE");
    }
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    FCS_AppData.Mode                   = FCS_MODE_DETUMBLE;
    FCS_AppData.HkTlm.Payload.Mode     = (uint8)FCS_MODE_DETUMBLE;
    FCS_AppData.PendingAuthValid       = 0;
    FCS_AppData.DetumbleCalmFrames     = 0;
    FCS_AppData.DetumbleHandoverStaged = 1;
    FCS_AppData.HkTlm.Payload.DetumbleEntries++;
    CFE_EVS_SendEvent(FCS_DETUMBLE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "DETUMBLE: B-dot gain %g on %u rods, body rate %.3f deg/s, exit under %.3f deg/s for %u "
                      "frames",
                      FCS_AppData.Momentum.BdotGain, (unsigned int)ORRERY_FCS_TORQUER_COUNT, FCS_AppData.BodyRateDps,
                      FCS_AppData.Momentum.DetumbleExitRateDps,
                      (unsigned int)FCS_AppData.Momentum.DetumbleExitFrames);
}

/** UNLOAD_START command: drive the wheel momentum toward UnloadTargetNms on the rods. */
void FCS_HandleUnloadStart(void)
{
    const char *Why = NULL;

    if (!FCS_HasTorquerPath())
    {
        Why = "the vehicle needs magnetorquers and a magnetometer";
    }
    else if (FCS_AppData.Momentum.UnloadEnable != 1)
    {
        Why = "FCS.Momentum UnloadEnable is 0";
    }
    else if (FCS_AppData.Mode == FCS_MODE_DETUMBLE)
    {
        Why = "DETUMBLE owns the rods";
    }
    else if (FCS_AppData.UnloadActive)
    {
        Why = "already unloading";
    }
    if (Why != NULL)
    {
        FCS_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(FCS_UNLOAD_REJ_ERR_EID, CFE_EVS_EventType_ERROR, "UNLOAD_START refused: %s", Why);
        return;
    }
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    FCS_AppData.UnloadActive              = 1;
    FCS_AppData.HkTlm.Payload.UnloadState = FCS_UNLOAD_ACTIVE;
    FCS_AppData.HkTlm.Payload.UnloadsStarted++;
    CFE_EVS_SendEvent(FCS_UNLOAD_START_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "wheel unloading started: |h - target| %.4f N m s, gain %g, stop under %.4f",
                      FCS_MomentumError(), FCS_AppData.Momentum.UnloadGain, FCS_AppData.Momentum.UnloadStopNms);
}

/** UNLOAD_STOP command: end unloading now; accepted when idle too. */
void FCS_HandleUnloadStop(void)
{
    FCS_AppData.HkTlm.Payload.CommandCounter++;
    if (FCS_AppData.UnloadActive)
    {
        FCS_EndUnload("UNLOAD_STOP");
    }
}
