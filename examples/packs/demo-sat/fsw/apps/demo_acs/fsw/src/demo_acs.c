/*
 * demo_acs: rate damping on three orthogonal wheels. On each sensor packet demo_io publishes
 * it commands every wheel a motor torque of GAIN times the body rate about its axis; a
 * wheel's motor torque u applies -u to the body about that axis, so the body rate decays.
 * It then reports the step done. It knows nothing of orrery: its messages are its own.
 */
#include <string.h>

#include "cfe.h"
#include "demo_acs_msg.h"
#include "demo_acs_msgids.h"

#define DEMO_ACS_GAIN       10.0 /* motor torque per body rate [N m s/rad] */
#define DEMO_ACS_PIPE_DEPTH 16

#define DEMO_ACS_INIT_INF_EID 1
#define DEMO_ACS_SEND_ERR_EID 2

CompileTimeAssert(sizeof(DEMO_ACS_Sensor_Payload_t) == 40, DemoAcsSensorPayloadSize);
CompileTimeAssert(sizeof(DEMO_ACS_WheelCmd_Payload_t) == 24, DemoAcsWheelPayloadSize);

typedef struct
{
    CFE_SB_PipeId_t           Pipe;
    DEMO_ACS_Sensor_Payload_t Sensor;
    DEMO_ACS_WheelCmdTlm_t    Wheels;
    DEMO_ACS_StepDoneTlm_t    Done;
    uint32                    SendFailures;
} DEMO_ACS_Data_t;

static DEMO_ACS_Data_t DEMO_ACS_Data;

static void DEMO_ACS_Send(CFE_MSG_Message_t *Msg)
{
    CFE_SB_TimeStampMsg(Msg);
    if (CFE_SB_TransmitMsg(Msg, true) != CFE_SUCCESS && DEMO_ACS_Data.SendFailures++ == 0)
    {
        CFE_EVS_SendEvent(DEMO_ACS_SEND_ERR_EID, CFE_EVS_EventType_ERROR, "a control message was not sent");
    }
}

static void DEMO_ACS_Step(void)
{
    DEMO_ACS_Data_t *D = &DEMO_ACS_Data;
    int              i;

    for (i = 0; i < DEMO_ACS_WHEELS; ++i)
    {
        D->Wheels.Payload.TorqueNm[i] = DEMO_ACS_GAIN * D->Sensor.OmegaB[i];
    }
    D->Done.Payload.Frame = D->Sensor.Frame;
    DEMO_ACS_Send(CFE_MSG_PTR(D->Wheels.TelemetryHeader));
    DEMO_ACS_Send(CFE_MSG_PTR(D->Done.TelemetryHeader));
}

static CFE_Status_t DEMO_ACS_Init(void)
{
    DEMO_ACS_Data_t *D = &DEMO_ACS_Data;
    CFE_Status_t     Status;

    memset(D, 0, sizeof(*D));
    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status == CFE_SUCCESS)
    {
        Status = CFE_SB_CreatePipe(&D->Pipe, DEMO_ACS_PIPE_DEPTH, "DEMO_ACS_PIPE");
    }
    if (Status == CFE_SUCCESS)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(DEMO_ACS_SENSOR_MID), D->Pipe);
    }
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }
    CFE_MSG_Init(CFE_MSG_PTR(D->Wheels.TelemetryHeader), CFE_SB_ValueToMsgId(DEMO_ACS_WHEEL_CMD_MID),
                 sizeof(D->Wheels));
    CFE_MSG_Init(CFE_MSG_PTR(D->Done.TelemetryHeader), CFE_SB_ValueToMsgId(DEMO_ACS_STEP_DONE_MID),
                 sizeof(D->Done));
    CFE_EVS_SendEvent(DEMO_ACS_INIT_INF_EID, CFE_EVS_EventType_INFORMATION, "rate damping, gain %.3f N m s/rad",
                      DEMO_ACS_GAIN);
    return CFE_SUCCESS;
}

void DEMO_ACS_Main(void)
{
    DEMO_ACS_Data_t *D         = &DEMO_ACS_Data;
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *Buf       = NULL;
    CFE_SB_MsgId_t   MsgId;
    CFE_MSG_Size_t   Size;

    if (DEMO_ACS_Init() != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }
    while (CFE_ES_RunLoop(&RunStatus))
    {
        if (CFE_SB_ReceiveBuffer(&Buf, D->Pipe, CFE_SB_PEND_FOREVER) != CFE_SUCCESS)
        {
            continue;
        }
        MsgId = CFE_SB_INVALID_MSG_ID;
        Size  = 0;
        CFE_MSG_GetMsgId(&Buf->Msg, &MsgId);
        CFE_MSG_GetSize(&Buf->Msg, &Size);
        if (CFE_SB_MsgIdToValue(MsgId) == DEMO_ACS_SENSOR_MID && Size == sizeof(DEMO_ACS_SensorTlm_t))
        {
            memcpy(&D->Sensor, &((const DEMO_ACS_SensorTlm_t *)Buf)->Payload, sizeof(D->Sensor));
            DEMO_ACS_Step();
        }
    }
    CFE_ES_ExitApp(RunStatus);
}
