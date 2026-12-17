/*
 * bsk_link mission time: the onboard clock is the frame's sim time; MET follows it from
 * the frame (FOLLOW) or from a ground-set value (FREEZE). The stored-command sequencer
 * wakes once per frame. */

#include "bsk_link_internal.h"

#include <string.h>

#include "bsk_link_events.h"
#include "cfe_time_msg.h" /* TIME command structs and FCs for clock sync */
#include "orrery_msgids.h"
#include "orrery_sim_clock.h"

/**
 * Zero a command of Size bytes and set its MID; false means the header could not be built,
 * so the caller sends nothing rather than half a command. */
static bool BSK_Link_InitCommand(void *Cmd, size_t Size, CFE_SB_MsgId_Atom_t MidValue)
{
    memset(Cmd, 0, Size);
    return CFE_MSG_Init((CFE_MSG_Message_t *)Cmd, CFE_SB_ValueToMsgId(MidValue), Size) == CFE_SUCCESS;
}

/* --------------------------------------------------------------------------
 */

/**
 * Advance the onboard clock to the frame's sim time; in FOLLOW, also correct MET and STCF
 * when they disagree with it (a processor reset, or a return from FREEZE).
 * cFE TIME latches this clock, so MET holds still until the next frame. */
void BSK_Link_SyncMissionTime(void)
{
    CFE_TIME_SetMETCmd_t  MetCmd;
    CFE_TIME_SetSTCFCmd_t StcfCmd;
    CFE_TIME_SysTime_t    Met;
    CFE_TIME_SysTime_t    Stcf;
    double                Frac;
    double                Off;

    ORRERY_SimClock_Set(BSK_LinkAppData.LastSimTimeS);
    if (!BSK_LinkAppData.TimeFollowFrame)
    {
        return;
    }

    Met  = CFE_TIME_GetMET();
    Stcf = CFE_TIME_GetSTCF();
    Off  = (double)Met.Seconds + (double)Met.Subseconds / 4294967296.0 - BSK_LinkAppData.LastSimTimeS;
    if (Off < BSK_LINK_TIME_SYNC_TOL_S && Off > -BSK_LINK_TIME_SYNC_TOL_S && Stcf.Seconds == 0 &&
        Stcf.Subseconds == 0)
    {
        if (!BSK_LinkAppData.TimeFollowing)
        {
            BSK_LinkAppData.TimeFollowing = true;
            CFE_EVS_SendEvent(BSK_LINK_TIME_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "mission clock slaved to the simulation clock: MET %.3f s, STCF 0",
                              BSK_LinkAppData.LastSimTimeS);
        }
        return;
    }
    BSK_LinkAppData.TimeFollowing = false;

    /* STCF 0 makes spacecraft time equal MET (epoch = sim start); set it before MET. */
    if (!BSK_Link_InitCommand(&StcfCmd, sizeof(StcfCmd), ORRERY_TIME_CMD_MID) ||
        !BSK_Link_InitCommand(&MetCmd, sizeof(MetCmd), ORRERY_TIME_CMD_MID))
    {
        return;
    }
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(StcfCmd.CommandHeader), CFE_TIME_SET_STCF_CC);
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_TIME_SET_MET_CC);

    MetCmd.Payload.Seconds = (uint32)BSK_LinkAppData.LastSimTimeS;
    Frac                   = BSK_LinkAppData.LastSimTimeS - (double)MetCmd.Payload.Seconds;
    if (Frac < 0.0 || Frac >= 1.0)
    {
        Frac = 0.0; /* malformed timecode: use whole seconds */
    }
    MetCmd.Payload.MicroSeconds = (uint32)(Frac * 1000000.0);

    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(StcfCmd.CommandHeader), true) == CFE_SUCCESS &&
        CFE_SB_TransmitMsg(CFE_MSG_PTR(MetCmd.CommandHeader), true) == CFE_SUCCESS)
    {
        BSK_LinkAppData.TimeSyncCount++;
    }
}

/**
 * TIME SET (ground): set MET, only in FREEZE and only forward.
 * In FOLLOW the next frame overwrites MET; ATS and SC compare on MET, so it never steps back.
 */
void BSK_Link_HandleTimeSet(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize)
{
    const BskTimeSetCmd_t *Cmd = (const BskTimeSetCmd_t *)BufPtr;
    CFE_TIME_SetMETCmd_t   MetCmd;
    CFE_TIME_SysTime_t     Met;
    CFE_MSG_FcnCode_t      FcnCode = 0;
    double                 Commanded;
    double                 MetS;
    double                 Delta;

    if (MsgSize != sizeof(BskTimeSetCmd_t))
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET bad length %u, expected %u: refused", (unsigned int)MsgSize,
                          (unsigned int)sizeof(BskTimeSetCmd_t));
        return;
    }
    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    if (FcnCode != 0)
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET unknown function code %u: refused", (unsigned int)FcnCode);
        return;
    }

    Commanded = (double)Cmd->Payload.Seconds + (double)Cmd->Payload.MicroSeconds / 1000000.0;
    Met       = CFE_TIME_GetMET();
    MetS      = (double)Met.Seconds + (double)Met.Subseconds / 4294967296.0;

    if (BSK_LinkAppData.TimeFollowFrame)
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET refused: FRAME is the time authority; command TIME SYNC FREEZE first "
                          "(commanded %.3f s, MET %.3f s)",
                          Commanded, MetS);
        return;
    }
    if (Commanded < MetS)
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET refused: would walk MET backwards (%.3f -> %.3f); the clock never rewinds",
                          MetS, Commanded);
        return;
    }

    if (!BSK_Link_InitCommand(&MetCmd, sizeof(MetCmd), ORRERY_TIME_CMD_MID))
    {
        return;
    }
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_TIME_SET_MET_CC);
    MetCmd.Payload.Seconds      = Cmd->Payload.Seconds;
    MetCmd.Payload.MicroSeconds = Cmd->Payload.MicroSeconds;
    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(MetCmd.CommandHeader), true) != CFE_SUCCESS)
    {
        BSK_LinkAppData.TimeSetRefusedCount++;
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET %.3f s not accepted by the bus: refused", Commanded);
        return;
    }

    BSK_LinkAppData.TimeSetCount++;
    Delta = Commanded - BSK_LinkAppData.LastSimTimeS;
    if (BSK_LinkAppData.LastFrame == 0 || Delta > BSK_LINK_TIME_SET_TOL_S || Delta < -BSK_LINK_TIME_SET_TOL_S)
    {
        /* No frame yet, or the set is off the frame time beyond tolerance: accept and report. */
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_OFF_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "TIME SET %.3f -> %.3f s: %.3f s off the frame time (%.3f s) - GROUND believed",
                          MetS, Commanded, Delta, BSK_LinkAppData.LastSimTimeS);
    }
    else
    {
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "TIME SET %.3f -> %.3f s (frame time %.3f, delta %+.3f within tolerance)",
                          MetS, Commanded, BSK_LinkAppData.LastSimTimeS, Delta);
    }
}

/**
 * TIME SYNC (ground): select the time authority (FOLLOW or FREEZE) and report the change.
 */
void BSK_Link_HandleTimeSync(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize)
{
    const BskTimeSyncCmd_t *Cmd = (const BskTimeSyncCmd_t *)BufPtr;
    CFE_MSG_FcnCode_t       FcnCode = 0;
    bool                    Follow;

    if (MsgSize != sizeof(BskTimeSyncCmd_t))
    {
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SYNC bad length %u, expected %u: refused (mode %s)", (unsigned int)MsgSize,
                          (unsigned int)sizeof(BskTimeSyncCmd_t),
                          BSK_LinkAppData.TimeFollowFrame ? "FOLLOW" : "FREEZE");
        return;
    }
    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    if (FcnCode != 0 || Cmd->Payload.Mode > 1)
    {
        CFE_EVS_SendEvent(BSK_LINK_TIME_SET_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SYNC unknown request (fc=%u mode=%u): refused (mode %s)", (unsigned int)FcnCode,
                          (unsigned int)Cmd->Payload.Mode, BSK_LinkAppData.TimeFollowFrame ? "FOLLOW" : "FREEZE");
        return;
    }

    Follow = (Cmd->Payload.Mode == 0);
    CFE_EVS_SendEvent(BSK_LINK_TIME_SYNC_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "TIME authority %s -> %s: frame %s re-slave MET",
                      BSK_LinkAppData.TimeFollowFrame ? "FOLLOW" : "FREEZE", Follow ? "FOLLOW" : "FREEZE",
                      Follow ? "will" : "will NOT");
    BSK_LinkAppData.TimeFollowFrame = Follow;
}

/* --------------------------------------------------------------------------
 */

/**
 * Wake the stored-command sequencer once per frame with the frame's sim time. */
void BSK_Link_WakeSequencer(void)
{
    ScWakeupCmd_t Wake;
    CFE_Status_t  Status;
    double        Frac;

    if (!BSK_Link_InitCommand(&Wake, sizeof(Wake), ORRERY_SC_WAKEUP_MID))
    {
        return;
    }

    /* Split sim time into seconds and 2^-32 s subseconds, matching SC_PackAbsTime. */
    Wake.Payload.Seconds = (uint32)BSK_LinkAppData.LastSimTimeS;
    Frac                 = BSK_LinkAppData.LastSimTimeS - (double)Wake.Payload.Seconds;
    if (Frac < 0.0 || Frac >= 1.0)
    {
        Frac = 0.0; /* malformed timecode: use whole seconds */
    }
    Wake.Payload.Subseconds = (uint32)(Frac * 4294967296.0);

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Wake.CommandHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Wake.CommandHeader), true);
    if (Status != CFE_SUCCESS)
    {
        if (BSK_LinkAppData.SeqWakeFail == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_WAKE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "sequencer wake refused: 0x%08x", (unsigned int)Status);
        }
        BSK_LinkAppData.SeqWakeFail++;
        return;
    }

    BSK_LinkAppData.SeqWakeCount++;
    if (BSK_LinkAppData.SeqWakeCount == 1)
    {
        CFE_EVS_SendEvent(BSK_LINK_WAKE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "sequencer woken: sc's frame-exact wake (header + frame time) on mid 0x%04X, one per frame",
                          (unsigned int)ORRERY_SC_WAKEUP_MID);
    }
}
