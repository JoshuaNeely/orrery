/*
 * cam: camera payload commanding (see cam_app.h). Refusals are reported here on
 * EVS and in CommandErrorCounter. */

#include <math.h>
#include <string.h>

#include "cfe.h"
#include "cf_msgids.h"
#include "cam_app.h"
#include "cam_events.h"
#include "cam_version.h"

CAM_AppData_t CAM_AppData;

/* --------------------------------------------------------------------------
 */

static void CAM_SendHk(void)
{
    /* Truncation to the 32-bit HK fields is safe at one image per render interval. */
    CAM_AppData.HkTlm.Payload.FramesRecorded = (uint32)CAM_AppData.FramesRecorded;
    CAM_AppData.HkTlm.Payload.FramesStored   = (uint32)CAM_AppData.FilesStored;
    CAM_AppData.HkTlm.Payload.FramesTransferred = (uint32)CAM_AppData.FilesTransferred;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(CAM_AppData.HkTlm.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(CAM_AppData.HkTlm.TelemetryHeader), true);
}

/* --------------------------------------------------------------------------
 */

/** Forward the commanded config to the simulation via bsk_link. */
static void CAM_ForwardConfig(uint8 Pulse)
{
    BskCamConfigTlm_t Config;
    CFE_Status_t      Status;

    CFE_MSG_Init(CFE_MSG_PTR(Config.TelemetryHeader), CFE_SB_ValueToMsgId(BSK_LINK_CAM_CONFIG_TLM_MID), sizeof(Config));
    Config.Payload.SimTimeS   = CAM_AppData.LastSimTimeS;
    Config.Payload.Frame      = CAM_AppData.LastFrame;
    Config.Payload.CameraId   = CAM_AppData.CameraId;
    Config.Payload.Shutter    = CAM_AppData.Shutter;
    Config.Payload.RenderRateS = CAM_AppData.RenderRateCmd;
    Config.Payload.Pulse       = Pulse;

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Config.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Config.TelemetryHeader), true);
    if (Status == CFE_SUCCESS)
    {
        CAM_AppData.ConfigFramesForwarded++;
        CAM_AppData.HkTlm.Payload.ConfigFramesForwarded = CAM_AppData.ConfigFramesForwarded;
        CAM_AppData.HkTlm.Payload.LastConfigSimTimeS    = CAM_AppData.LastSimTimeS;
    }
    else if (CAM_AppData.ConfigFwdFailCount == 0)
    {
        /* Report once: from here the simulation never sees the commanded config. */
        CFE_EVS_SendEvent(CAM_CONFIG_ERR_EID, CFE_EVS_EventType_ERROR, "cam config publish rejected: 0x%08X",
                          (unsigned int)Status);
        CAM_AppData.ConfigFwdFailCount++;
    }
    else
    {
        CAM_AppData.ConfigFwdFailCount++;
    }
}

/* --------------------------------------------------------------------------
 */

static void CAM_HandleSetConfig(const CFE_SB_Buffer_t *BufPtr)
{
    const CamSetConfigCmd_t *Cmd  = (const CamSetConfigCmd_t *)BufPtr;
    size_t                   Size;
    uint8                    Shutter;
    uint8                    CameraId;
    double                   Rate;

    CFE_MSG_GetSize(&BufPtr->Msg, &Size);
    if (Size != sizeof(CamSetConfigCmd_t))
    {
        CAM_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(CAM_SET_CONFIG_ERR_EID, CFE_EVS_EventType_ERROR, "SET_CONFIG length %u, expected %u: ignored",
                          (unsigned int)Size, (unsigned int)sizeof(CamSetConfigCmd_t));
        return;
    }

    Shutter   = Cmd->Payload.Shutter;
    CameraId  = Cmd->Payload.CameraId;
    Rate      = Cmd->Payload.RenderRateS;

    /* Shutter is 0|1, camera ids start at 1, and a zero rate divides by zero in
     * vizInterface. */
    if (Shutter > 1 || CameraId == 0 || !isfinite(Rate) || Rate <= 0.0 || Rate > CAM_RENDER_RATE_MAX)
    {
        CAM_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(CAM_SET_CONFIG_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SET_CONFIG rejected (shutter=%u camera=%u rate=%.6g): need shutter 0|1, camera >= 1, "
                          "finite 0 < rate <= %g s",
                          (unsigned int)Shutter, (unsigned int)CameraId, Rate, CAM_RENDER_RATE_MAX);
        return;
    }

    CAM_AppData.Shutter             = Shutter;
    CAM_AppData.CameraId            = CameraId;
    CAM_AppData.RenderRateCmd       = Rate;
    CAM_AppData.HkTlm.Payload.Shutter       = Shutter;
    CAM_AppData.HkTlm.Payload.CameraId      = CameraId;
    CAM_AppData.HkTlm.Payload.RenderRateCmd = Rate;
    CAM_AppData.HkTlm.Payload.CommandCounter++;

    CAM_ForwardConfig(0);

    CFE_EVS_SendEvent(CAM_SET_CONFIG_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "camera %u configured: shutter %s, render rate %.3f s (forwarded at t=%.1fs frame=%llu)",
                      (unsigned int)CameraId, (Shutter ? "OPEN" : "CLOSED"), Rate, CAM_AppData.LastSimTimeS,
                      (unsigned long long)CAM_AppData.LastFrame);
}

/* --------------------------------------------------------------------------
 */

/** SNAP: trigger one capture on the configured camera at its current rate. */
static void CAM_HandleSnap(void)
{
    if (CAM_AppData.CameraId == 0)
    {
        CAM_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(CAM_SNAP_ERR_EID, CFE_EVS_EventType_ERROR,
                          "SNAP refused: no camera commanded yet (CameraId 0) - configure first");
        return;
    }

    CAM_AppData.HkTlm.Payload.CommandCounter++;
    CAM_AppData.SnapshotsCmds++;
    CAM_AppData.HkTlm.Payload.SnapshotCmds = CAM_AppData.SnapshotsCmds;

    CAM_ForwardConfig(1);

    CFE_EVS_SendEvent(CAM_SNAP_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "camera %u capture trigger forwarded (t=%.1fs frame=%llu)",
                      (unsigned int)CAM_AppData.CameraId, CAM_AppData.LastSimTimeS,
                      (unsigned long long)CAM_AppData.LastFrame);
}

/* --------------------------------------------------------------------------
 */

static void CAM_HandleCmd(const CFE_SB_Buffer_t *BufPtr)
{
    CFE_MSG_FcnCode_t FcnCode = 0;
    size_t            Size;

    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    CFE_MSG_GetSize(&BufPtr->Msg, &Size);

    /* All CAM_CMD function codes are header-only (cam.xml). */
    if (Size != sizeof(CamNoopCmd_t))
    {
        CAM_AppData.HkTlm.Payload.CommandErrorCounter++;
        CFE_EVS_SendEvent(CAM_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "CMD FC=%u bad length %u: ignored",
                          (unsigned int)FcnCode, (unsigned int)Size);
        return;
    }

    switch (FcnCode)
    {
        case 0: /* NOOP */
            CAM_AppData.HkTlm.Payload.CommandCounter++;
            CFE_EVS_SendEvent(CAM_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "CAM No-op command, Version %u.%u.%u, camera %u, configs forwarded %lu",
                              CAM_APP_VERSION, CAM_APP_REV_MAJOR, CAM_APP_REV_MINOR, (unsigned int)CAM_AppData.CameraId,
                              (unsigned long)CAM_AppData.ConfigFramesForwarded);
            break;

        case 2: /* SNAP */
            CAM_HandleSnap();
            break;

        default:
            CAM_AppData.HkTlm.Payload.CommandErrorCounter++;
            CFE_EVS_SendEvent(CAM_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "invalid function code %u",
                              (unsigned int)FcnCode);
            break;
    }
}

/* --------------------------------------------------------------------------
 */

static int32 CAM_AppInit(void)
{
    CFE_Status_t Status;

    memset(&CAM_AppData, 0, sizeof(CAM_AppData));

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    Status = CFE_SB_CreatePipe(&CAM_AppData.Pipe, CAM_PIPE_DEPTH, "CAM.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(CAM_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed, status=%08X",
                          (unsigned int)Status);
        return Status;
    }

    struct
    {
        uint32     Mid;
        const char *What;
    } Subscriptions[] = {
        {BSK_LINK_SENSOR_FRAME_TLM_MID, "sensor frame (stamping)"},
        {CAM_CMD_MID, "commands"},
        {CAM_SET_CONFIG_MID, "config upload"},
        {CAM_SEND_HK_MID, "housekeeping request"},
        {BSK_LINK_CAM_STATE_TLM_MID, "cam state (recorded monitor)"},
        {BSK_LINK_CAM_STORAGE_TLM_MID, "image index (stored monitor)"},
        {CF_EOT_TLM_MID, "file transactions (transferred monitor)"},
    };

    for (size_t i = 0; i < sizeof(Subscriptions) / sizeof(Subscriptions[0]); ++i)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(Subscriptions[i].Mid), CAM_AppData.Pipe);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(CAM_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "subscribe %s (0x%04X) failed, status=%08X",
                              Subscriptions[i].What, (unsigned int)Subscriptions[i].Mid, (unsigned int)Status);
            return Status;
        }
    }

    CFE_MSG_Init(CFE_MSG_PTR(CAM_AppData.HkTlm.TelemetryHeader), CFE_SB_ValueToMsgId(CAM_HK_TLM_MID),
                 sizeof(CAM_AppData.HkTlm));

    CFE_EVS_SendEvent(CAM_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "CAM App Initialized. Version %u.%u.%u, camera unconfigured (CameraId 0)", CAM_APP_VERSION,
                      CAM_APP_REV_MAJOR, CAM_APP_REV_MINOR);

    return CFE_SUCCESS;
}

/* --------------------------------------------------------------------------
 */

void CAM_AppMain(void)
{
    uint32          RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t    Status;

    Status = CAM_AppInit();
    if (Status == CFE_SUCCESS)
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            Status = CFE_SB_ReceiveBuffer(&BufPtr, CAM_AppData.Pipe, CAM_SB_TIMEOUT);
            if (Status != CFE_SUCCESS)
            {
                continue;
            }

            CFE_SB_MsgId_t       MsgId;
            CFE_SB_MsgId_Atom_t  MsgIdValue;
            size_t               Size;

            CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
            MsgIdValue = CFE_SB_MsgIdToValue(MsgId);
            CFE_MSG_GetSize(&BufPtr->Msg, &Size);

            switch (MsgIdValue)
            {
                case BSK_LINK_SENSOR_FRAME_TLM_MID:
                    /* Stamp only; a bad length keeps the previous stamp. */
                    if (Size == sizeof(BskSensorFrameTlm_t))
                    {
                        const BskSensorFrameTlm_t *Frame = (const BskSensorFrameTlm_t *)BufPtr;
                        CAM_AppData.LastSimTimeS        = Frame->Payload.SimTimeS;
                        CAM_AppData.LastFrame           = Frame->Payload.Frame;
                    }
                    break;

                case CAM_CMD_MID:
                    CAM_HandleCmd(BufPtr);
                    break;

                case CAM_SET_CONFIG_MID:
                    CAM_HandleSetConfig(BufPtr);
                    break;

                case CAM_SEND_HK_MID:
                    CAM_SendHk();
                    break;

                case BSK_LINK_CAM_STATE_TLM_MID:
                    /* RECORDED; a bad length keeps the last value. */
                    if (Size == sizeof(BskCamStateTlm_t))
                    {
                        CAM_AppData.FramesRecorded =
                            ((const BskCamStateTlm_t *)BufPtr)->Payload.FramesRecorded;
                    }
                    break;

                case BSK_LINK_CAM_STORAGE_TLM_MID:
                    /* STORED. */
                    if (Size == sizeof(BskCamStorageTlm_t))
                    {
                        const BskCamStorageTlm_t *Storage = (const BskCamStorageTlm_t *)BufPtr;
                        CAM_AppData.FilesStored = Storage->Payload.FilesStored;
                    }
                    break;

                case CF_EOT_TLM_MID:
                    /* TRANSFERRED: count TX transactions that closed clean. */
                    if (Size == sizeof(CfEotTlm_t))
                    {
                        const CfEotTlm_t *Eot = (const CfEotTlm_t *)BufPtr;
                        if (Eot->Payload.Direction == 1u && Eot->Payload.TxnStat == 0u)
                        {
                            CAM_AppData.FilesTransferred++;
                        }
                    }
                    break;

                default:
                    /* Unsubscribed MsgId: count it, no event. */
                    CAM_AppData.HkTlm.Payload.CommandErrorCounter++;
                    break;
            }
        }
    }

    CFE_ES_WriteToSysLog("CAM exit: cmds=%lu errs=%lu camera=%u shutter=%u rate=%.3f fwd=%lu/%lu\n",
                         (unsigned long)CAM_AppData.HkTlm.Payload.CommandCounter,
                         (unsigned long)CAM_AppData.HkTlm.Payload.CommandErrorCounter,
                         (unsigned int)CAM_AppData.CameraId, (unsigned int)CAM_AppData.Shutter,
                         CAM_AppData.RenderRateCmd, (unsigned long)CAM_AppData.ConfigFramesForwarded,
                         (unsigned long)CAM_AppData.ConfigFwdFailCount);

    CFE_ES_ExitApp(RunStatus);
}
