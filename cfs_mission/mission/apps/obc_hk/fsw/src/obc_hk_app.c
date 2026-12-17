/*
 * obc_hk: spacecraft housekeeping (see obc_hk_app.h). Every field is a count
 * of packets seen on the bus or a copy of the latest report. */

#include <math.h>
#include <string.h>

#include "cfe.h"
#include "obc_hk_app.h"
#include "obc_hk_events.h"
#include "obc_hk_version.h"

OBC_HK_AppData_t OBC_HK_AppData;

/* --------------------------------------------------------------------------
 */

/** A source's age in frames behind Watermark; 0xFFFFFFFF if never seen. */
static uint32 OBC_HK_Age(uint64 Watermark, uint64 Last)
{
    uint64 Age;

    if (Last == 0)
    {
        return 0xFFFFFFFFu;
    }
    Age = (Watermark > Last) ? (Watermark - Last) : 0u;
    return (Age > 0xFFFFFFFEull) ? 0xFFFFFFFEu : (uint32)Age;
}

/* --------------------------------------------------------------------------
 */

static void OBC_HK_SendHk(void)
{
    /* One age climbing means that stream stalled; all ages frozen while HK flows
     * means the simulation stalled. MissionClockS is set by the frame handler. */
    uint64 Watermark = OBC_HK_AppData.LastFrameSensor;

    if (OBC_HK_AppData.LastFrameOnboard > Watermark)
    {
        Watermark = OBC_HK_AppData.LastFrameOnboard;
    }
    if (OBC_HK_AppData.LastFrameEquipment > Watermark)
    {
        Watermark = OBC_HK_AppData.LastFrameEquipment;
    }
    OBC_HK_AppData.HkTlm.Payload.AgeSensorTicks  = OBC_HK_Age(Watermark, OBC_HK_AppData.LastFrameSensor);
    OBC_HK_AppData.HkTlm.Payload.AgeOnboardTicks = OBC_HK_Age(Watermark, OBC_HK_AppData.LastFrameOnboard);
    OBC_HK_AppData.HkTlm.Payload.AgeEquipmentTicks     = OBC_HK_Age(Watermark, OBC_HK_AppData.LastFrameEquipment);
    OBC_HK_AppData.HkTlm.Payload.AgeMaxFrame     = (uint32)(Watermark & 0xFFFFFFFFull); /* low 32 bits */

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(OBC_HK_AppData.HkTlm.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(OBC_HK_AppData.HkTlm.TelemetryHeader), true);
}

/* --------------------------------------------------------------------------
 */

static void OBC_HK_HandleCmd(const CFE_SB_Buffer_t *BufPtr)
{
    CFE_MSG_FcnCode_t FcnCode = 0;
    size_t            Size;

    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    CFE_MSG_GetSize(&BufPtr->Msg, &Size);

    /* All OBC_HK_CMD function codes are header-only (obc.xml). */
    if (Size != sizeof(CFE_MSG_CommandHeader_t))
    {
        OBC_HK_AppData.CommandErrorCounter++;
        OBC_HK_AppData.HkTlm.Payload.CommandErrorCounter = OBC_HK_AppData.CommandErrorCounter;
        CFE_EVS_SendEvent(OBC_HK_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "CMD FC=%u bad length %u: ignored",
                          (unsigned int)FcnCode, (unsigned int)Size);
        return;
    }

    switch (FcnCode)
    {
        case 0: /* NOOP */
            OBC_HK_AppData.CommandCounter++;
            OBC_HK_AppData.HkTlm.Payload.CommandCounter = OBC_HK_AppData.CommandCounter;
            CFE_EVS_SendEvent(OBC_HK_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "OBC HK No-op, Version %u.%u.%u, frames=%lu/%lu onboard, fcs mode %u",
                              OBC_HK_APP_VERSION, OBC_HK_APP_REV_MAJOR, OBC_HK_APP_REV_MINOR,
                              (unsigned long)OBC_HK_AppData.SensorFramesSeen,
                              (unsigned long)OBC_HK_AppData.OnboardFramesSeen, (unsigned int)OBC_HK_AppData.FcsMode);
            break;

        default:
            OBC_HK_AppData.CommandErrorCounter++;
            OBC_HK_AppData.HkTlm.Payload.CommandErrorCounter = OBC_HK_AppData.CommandErrorCounter;
            CFE_EVS_SendEvent(OBC_HK_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "invalid function code %u",
                              (unsigned int)FcnCode);
            break;
    }
}

/* --------------------------------------------------------------------------
 */

static int32 OBC_HK_AppInit(void)
{
    CFE_Status_t Status;

    memset(&OBC_HK_AppData, 0, sizeof(OBC_HK_AppData));

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    Status = CFE_SB_CreatePipe(&OBC_HK_AppData.Pipe, OBC_HK_PIPE_DEPTH, "OBC.HkPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(OBC_HK_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed, status=%08X",
                          (unsigned int)Status);
        return Status;
    }

    /* Onboard knowledge only; truth never crosses this bus. */
    struct
    {
        uint32     Mid;
        const char *What;
    } Subscriptions[] = {
        {BSK_LINK_SENSOR_FRAME_TLM_MID, "sensor frame"},
        {BSK_LINK_ONBOARD_STATE_TLM_MID, "onboard state"},
        {BSK_LINK_TORQUE_COMMAND_TLM_MID, "torque command"},
        {BSK_LINK_EQUIPMENT_STATE_TLM_MID, "equipment report"},
        {FCS_HK_TLM_MID, "fcs housekeeping"},
        {OBC_HK_CMD_MID, "commands"},
        {OBC_HK_SEND_HK_MID, "housekeeping request"},
    };

    for (size_t i = 0; i < sizeof(Subscriptions) / sizeof(Subscriptions[0]); ++i)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(Subscriptions[i].Mid), OBC_HK_AppData.Pipe);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(OBC_HK_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "subscribe %s (0x%04X) failed, status=%08X",
                              Subscriptions[i].What, (unsigned int)Subscriptions[i].Mid, (unsigned int)Status);
            return Status;
        }
    }

    CFE_MSG_Init(CFE_MSG_PTR(OBC_HK_AppData.HkTlm.TelemetryHeader), CFE_SB_ValueToMsgId(OBC_HK_TLM_MID),
                 sizeof(OBC_HK_AppData.HkTlm));

    /* Installed-equipment bytes read 255 (unknown) until the first report. */
    OBC_HK_AppData.HkTlm.Payload.InstalledCamera           = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledCoarseSunSensor  = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledFuelTank         = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledGpsReceiver      = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledHinge            = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledMagnetometer     = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledPower            = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledReactionWheels   = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledStarTracker      = 255;
    OBC_HK_AppData.HkTlm.Payload.InstalledThermal          = 255;

    CFE_EVS_SendEvent(OBC_HK_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "OBC HK App Initialized. Version %u.%u.%u, listening on %u MsgIds", OBC_HK_APP_VERSION,
                      OBC_HK_APP_REV_MAJOR, OBC_HK_APP_REV_MINOR,
                      (unsigned int)(sizeof(Subscriptions) / sizeof(Subscriptions[0])));

    return CFE_SUCCESS;
}

/* --------------------------------------------------------------------------
 */

void OBC_HK_AppMain(void)
{
    uint32          RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t    Status;

    Status = OBC_HK_AppInit();
    if (Status == CFE_SUCCESS)
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            Status = CFE_SB_ReceiveBuffer(&BufPtr, OBC_HK_AppData.Pipe, OBC_HK_SB_TIMEOUT);
            if (Status != CFE_SUCCESS)
            {
                continue;
            }

            CFE_SB_MsgId_t MsgId;

            CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
            size_t Size;
            CFE_MSG_GetSize(&BufPtr->Msg, &Size);

            switch (CFE_SB_MsgIdToValue(MsgId))
            {
                case BSK_LINK_SENSOR_FRAME_TLM_MID:
                    if (Size == sizeof(BskSensorFrameTlm_t))
                    {
                        const BskSensorFrameTlm_t *Frame = (const BskSensorFrameTlm_t *)BufPtr;
                        OBC_HK_AppData.SensorFramesSeen++;
                        OBC_HK_AppData.LastSensorSimTimeS              = Frame->Payload.SimTimeS;
                        OBC_HK_AppData.LastFrameSensor                 = Frame->Payload.Frame;
                        OBC_HK_AppData.HkTlm.Payload.SensorFramesSeen  = OBC_HK_AppData.SensorFramesSeen;
                        OBC_HK_AppData.HkTlm.Payload.LastSensorSimTimeS = OBC_HK_AppData.LastSensorSimTimeS;
                        /* Mission clock as read on this frame's wake; minus SimTimeS it gives the
                         * skew every frame consumer sees. */
                        {
                            CFE_TIME_SysTime_t Now = CFE_TIME_GetTime();
                            OBC_HK_AppData.HkTlm.Payload.MissionClockS =
                                (double)Now.Seconds + (double)Now.Subseconds / 4294967296.0;
                        }
                    }
                    else
                    {
                        OBC_HK_AppData.BadLenCount++;
                    }
                    break;

                case BSK_LINK_ONBOARD_STATE_TLM_MID:
                    if (Size == sizeof(BskOnboardStateTlm_t))
                    {
                        const BskOnboardStateTlm_t *State = (const BskOnboardStateTlm_t *)BufPtr;
                        double                      Field = 0.0;
                        double                      Sun   = 0.0;

                        OBC_HK_AppData.OnboardFramesSeen++;
                        OBC_HK_AppData.LastOnboardSimTimeS = State->Payload.SimTimeS;
                        OBC_HK_AppData.LastFrameOnboard    = State->Payload.Frame;
                        memcpy(OBC_HK_AppData.WheelSpeeds, State->Payload.WheelSpeeds,
                               sizeof(OBC_HK_AppData.WheelSpeeds));
                        for (uint8 Axis = 0; Axis < 3; ++Axis)
                        {
                            Field += State->Payload.MagB[Axis] * State->Payload.MagB[Axis];
                        }
                        for (uint8 Sensor = 0; Sensor < ORRERY_CSS_COUNT; ++Sensor)
                        {
                            if (State->Payload.CssCos[Sensor] > Sun)
                            {
                                Sun = State->Payload.CssCos[Sensor];
                            }
                        }
                        OBC_HK_AppData.MagFieldNormT = sqrt(Field);

                        OBC_HK_AppData.HkTlm.Payload.OnboardFramesSeen  = OBC_HK_AppData.OnboardFramesSeen;
                        OBC_HK_AppData.HkTlm.Payload.WheelCount =
                            (State->Payload.WheelCount < ORRERY_MAX_WHEELS) ? (uint32)State->Payload.WheelCount
                                                                            : ORRERY_MAX_WHEELS;
                        OBC_HK_AppData.HkTlm.Payload.LastOnboardSimTimeS = OBC_HK_AppData.LastOnboardSimTimeS;
                        memcpy(OBC_HK_AppData.HkTlm.Payload.WheelSpeeds, OBC_HK_AppData.WheelSpeeds,
                               sizeof(OBC_HK_AppData.HkTlm.Payload.WheelSpeeds));
                        OBC_HK_AppData.HkTlm.Payload.SunCosine    = Sun;
                        OBC_HK_AppData.HkTlm.Payload.MagFieldNormT = OBC_HK_AppData.MagFieldNormT;
                    }
                    else
                    {
                        OBC_HK_AppData.BadLenCount++;
                    }
                    break;

                case BSK_LINK_TORQUE_COMMAND_TLM_MID:
                    if (Size == sizeof(BskTorqueCmdTlm_t))
                    {
                        OBC_HK_AppData.TorquePacketsSeen++;
                        OBC_HK_AppData.HkTlm.Payload.TorquePacketsSeen = OBC_HK_AppData.TorquePacketsSeen;
                    }
                    else
                    {
                        OBC_HK_AppData.BadLenCount++;
                    }
                    break;

                case BSK_LINK_EQUIPMENT_STATE_TLM_MID:
                    /* Copy the `EquipmentState` equipment report. It is sent only on change, so a
                     * climbing AgeEquipmentTicks is normal. */
                    if (Size == sizeof(BskEquipmentStateTlm_t))
                    {
                        const BskEquipmentStateTlm_t *Equipment = (const BskEquipmentStateTlm_t *)BufPtr;
                        uint64                  Types = Equipment->Payload.DeclaredTypes;

                        OBC_HK_AppData.LastFrameEquipment                 = Equipment->Payload.Frame;
                        OBC_HK_AppData.HkTlm.Payload.EquipmentStatus     = Equipment->Payload.Result;
                        OBC_HK_AppData.HkTlm.Payload.EquipmentDeclaredBits = Equipment->Payload.DeclaredBits;
                        OBC_HK_AppData.HkTlm.Payload.EquipmentStreamedBits = Equipment->Payload.StreamedBits;
                        OBC_HK_AppData.HkTlm.Payload.EquipmentSilentBits   = Equipment->Payload.SilentBits;
                        OBC_HK_AppData.HkTlm.Payload.EquipmentDeniedBits   = Equipment->Payload.DeniedBits;
                        OBC_HK_AppData.HkTlm.Payload.EquipmentBuiltHash    = Equipment->Payload.BuiltHash;
                        OBC_HK_AppData.HkTlm.Payload.EquipmentWorldHash    = Equipment->Payload.WorldHash;
                        /* Leave presence unknown until a report has a nonzero Result. */
                        if (Equipment->Payload.Result != 0)
                        {
                            OBC_HK_AppData.HkTlm.Payload.InstalledCamera = (uint8)((Types >> BSK_EQUIPMENT_TYPE_CAMERA) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledCoarseSunSensor =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_COARSE_SUN_SENSOR) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledFuelTank =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_FUEL_TANK) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledGpsReceiver =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_GPS_RECEIVER) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledHinge =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_HINGE) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledMagnetometer =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_MAGNETOMETER) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledPower =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_POWER) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledReactionWheels =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_REACTION_WHEELS) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledStarTracker =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_STAR_TRACKER) & 1u);
                            OBC_HK_AppData.HkTlm.Payload.InstalledThermal     =
                                (uint8)((Types >> BSK_EQUIPMENT_TYPE_THERMAL) & 1u);
                        }
                    }
                    else
                    {
                        OBC_HK_AppData.BadLenCount++;
                    }
                    break;

                case FCS_HK_TLM_MID:
                    /* If fcs stops publishing, these fields freeze. */
                    if (Size == sizeof(FcsHkTlm_t))
                    {
                        const FcsHkTlm_t *FcsHk = (const FcsHkTlm_t *)BufPtr;
                        OBC_HK_AppData.FcsMode                          = FcsHk->Payload.Mode;
                        OBC_HK_AppData.FcsTorquesIssued                 = FcsHk->Payload.TorqueCommandsIssued;
                        OBC_HK_AppData.HkTlm.Payload.FcsMode            = OBC_HK_AppData.FcsMode;
                        OBC_HK_AppData.HkTlm.Payload.FcsTorquesIssued   = OBC_HK_AppData.FcsTorquesIssued;
                    }
                    else
                    {
                        OBC_HK_AppData.BadLenCount++;
                    }
                    break;

                case OBC_HK_CMD_MID:
                    OBC_HK_HandleCmd(BufPtr);
                    break;

                case OBC_HK_SEND_HK_MID:
                    OBC_HK_SendHk();
                    break;

                default:
                    /* Unsubscribed MsgId: count it, no event. */
                    OBC_HK_AppData.UnknownMsgIdCount++;
                    break;
            }
        }
    }

    CFE_ES_WriteToSysLog("OBC_HK exit: sensor=%lu onboard=%lu torque=%lu fcs_mode=%u bad_len=%lu "
                         "unknown_mid=%lu\n",
                         (unsigned long)OBC_HK_AppData.SensorFramesSeen,
                         (unsigned long)OBC_HK_AppData.OnboardFramesSeen,
                         (unsigned long)OBC_HK_AppData.TorquePacketsSeen, (unsigned int)OBC_HK_AppData.FcsMode,
                         (unsigned long)OBC_HK_AppData.BadLenCount,
                         (unsigned long)OBC_HK_AppData.UnknownMsgIdCount);

    CFE_ES_ExitApp(RunStatus);
}
