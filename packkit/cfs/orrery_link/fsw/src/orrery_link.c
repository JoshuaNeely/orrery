/*
 * orrery_link: builds the mission's own messages from the world's frames each step, wakes
 * the mission's apps, and returns their actuator commands and the step acknowledgement.
 *
 * One task: it polls the world's sensor socket and its software bus pipe in turn. A step
 * opens on STEP (or on a repeated SENSOR whose STEP was lost) and closes when the map's
 * end message arrives on the bus and every device that closes the step has written its
 * outputs; only then is ACK sent, so the world never steps ahead.
 */
#include "orrery_link.h"

#include <stdlib.h>
#include <string.h>
#include <zmq.h>

#include "cfe_msgids.h"
#include "cfe_time_msg.h"

/* orrery_time's clock, linked into cFE TIME when the mission includes orrery_time.cmake. */
extern void ORRERY_SimClock_Set(double SimTimeS) __attribute__((weak));

/* The device host (packkit/devices), present when container-start preloads it. */
extern int         orrery_devices_attach(uint32 Inputs, uint32 Outputs) __attribute__((weak));
extern void        orrery_devices_step(uint64 Step, double SimTimeS, const double *Inputs, uint32 Count)
    __attribute__((weak));
extern const char *orrery_devices_waiting(void) __attribute__((weak));
extern uint32      orrery_devices_take(double *Values, uint8 *Written, uint32 Count) __attribute__((weak));
extern void        orrery_devices_fault(uint32 Device, uint32 Fault, double Value) __attribute__((weak));
extern uint32      orrery_devices_trace(uint8 *Buf, uint32 Cap, uint32 *Dropped) __attribute__((weak));

ORRERY_LINK_Data_t ORRERY_LINK_Data;

static char ORRERY_LINK_MapText[ORRERY_LINK_MAP_MAX + 1];

/* --------------------------------------------------------------------------
 * Little-endian packing for the contract frames.
 */

static void OL_PutU32(uint8 *Dst, uint32 Value)
{
    size_t i;

    for (i = 0; i < 4; ++i)
    {
        Dst[i] = (uint8)(Value >> (8 * i));
    }
}

static void OL_PutU64(uint8 *Dst, uint64 Value)
{
    size_t i;

    for (i = 0; i < 8; ++i)
    {
        Dst[i] = (uint8)(Value >> (8 * i));
    }
}

static void OL_PutF64(uint8 *Dst, double Value)
{
    uint64 Bits;

    memcpy(&Bits, &Value, sizeof(Bits));
    OL_PutU64(Dst, Bits);
}

/* --------------------------------------------------------------------------
 */

static size_t OL_HeaderSize(bool Cmd)
{
    return Cmd ? sizeof(CFE_MSG_CommandHeader_t) : sizeof(CFE_MSG_TelemetryHeader_t);
}

/** Send one two-part frame to the world; a failure is counted and reported once. */
static bool OL_Send(const char *Topic, const uint8 *Body, size_t Len)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;

    if (zmq_send(D->Push, Topic, strlen(Topic), ZMQ_SNDMORE) < 0 || zmq_send(D->Push, Body, Len, 0) < 0)
    {
        if (D->SendFailures++ == 0)
        {
            CFE_EVS_SendEvent(ORRERY_LINK_SEND_ERR_EID, CFE_EVS_EventType_ERROR,
                              "%s not sent to the world: %s; the world will stall at its barrier", Topic,
                              zmq_strerror(zmq_errno()));
        }
        return false;
    }
    return true;
}

static void OL_ClearPending(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;

    memset(D->Torque, 0, sizeof(D->Torque));
    memset(D->Wheels, 0, sizeof(D->Wheels));
    memset(D->Thrusters, 0, sizeof(D->Thrusters));
    memset(D->Rods, 0, sizeof(D->Rods));
    D->TorqueTouched = false;
    D->GroupsTouched = 0;
}

/* --------------------------------------------------------------------------
 * Onboard time.
 */

static bool OL_InitTimeCommand(void *Cmd, size_t Size, CFE_MSG_FcnCode_t Code)
{
    memset(Cmd, 0, Size);
    if (CFE_MSG_Init((CFE_MSG_Message_t *)Cmd, CFE_SB_ValueToMsgId(CFE_TIME_CMD_MID), Size) != CFE_SUCCESS)
    {
        return false;
    }
    return CFE_MSG_SetFcnCode((CFE_MSG_Message_t *)Cmd, Code) == CFE_SUCCESS;
}

/**
 * Set the clock cFE TIME latches to the step's time, and set MET to it with STCF 0 when
 * they disagree (boot, or a processor reset). Without orrery_time the host clock stands.
 */
static void OL_SyncTime(double SimTimeS)
{
    ORRERY_LINK_Data_t   *D = &ORRERY_LINK_Data;
    CFE_TIME_SetMETCmd_t  MetCmd;
    CFE_TIME_SetSTCFCmd_t StcfCmd;
    CFE_TIME_SysTime_t    Met;
    CFE_TIME_SysTime_t    Stcf;
    double                Off;
    double                Frac;

    if (!D->ClockLinked)
    {
        return;
    }
    ORRERY_SimClock_Set(SimTimeS);

    Met  = CFE_TIME_GetMET();
    Stcf = CFE_TIME_GetSTCF();
    Off  = (double)Met.Seconds + (double)Met.Subseconds / 4294967296.0 - SimTimeS;
    if (Off < ORRERY_LINK_TIME_TOL_S && Off > -ORRERY_LINK_TIME_TOL_S && Stcf.Seconds == 0 && Stcf.Subseconds == 0)
    {
        if (!D->TimeFollowing)
        {
            D->TimeFollowing = true;
            CFE_EVS_SendEvent(ORRERY_LINK_TIME_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "onboard time follows the world: MET %.3f s, STCF 0", SimTimeS);
        }
        return;
    }
    D->TimeFollowing = false;
    if (!OL_InitTimeCommand(&StcfCmd, sizeof(StcfCmd), CFE_TIME_SET_STCF_CC) ||
        !OL_InitTimeCommand(&MetCmd, sizeof(MetCmd), CFE_TIME_SET_MET_CC))
    {
        return;
    }
    MetCmd.Payload.Seconds = (uint32)SimTimeS;
    Frac                   = SimTimeS - (double)MetCmd.Payload.Seconds;
    if (Frac < 0.0 || Frac >= 1.0)
    {
        Frac = 0.0;
    }
    MetCmd.Payload.MicroSeconds = (uint32)(Frac * 1000000.0);
    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(StcfCmd.CommandHeader), true) == CFE_SUCCESS &&
        CFE_SB_TransmitMsg(CFE_MSG_PTR(MetCmd.CommandHeader), true) == CFE_SUCCESS)
    {
        D->TimeSyncs++;
    }
}

/* --------------------------------------------------------------------------
 * The step.
 */

/** Copy every `in` value of a frame on Topic into its ingress message. */
static void OL_ApplyIns(const char *Topic, const uint8 *Body, size_t Len)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    bool                Short = false;
    uint32              i;

    for (i = 0; i < D->Map.InCount; ++i)
    {
        const OL_In_t *In = &D->Map.Ins[i];
        uint8         *Dst;
        double         Value;

        if (strcmp(In->Topic, Topic) != 0)
        {
            continue;
        }
        if ((size_t)In->SrcOff + OL_TypeSize(In->SrcType) > Len)
        {
            Short = true;
            continue;
        }
        if (In->HasInst)
        {
            if ((size_t)In->InstOff + OL_TypeSize(In->InstType) > Len)
            {
                Short = true;
                continue;
            }
            if (OL_ReadLeInt(Body + In->InstOff, In->InstType) != In->Inst)
            {
                continue;
            }
        }
        Value = OL_ReadLe(Body + In->SrcOff, In->SrcType) * In->Scale + In->Bias;
        Dst   = D->Msgs[In->Msg].Bytes + OL_HeaderSize(D->Map.Msgs[In->Msg].Cmd) + In->DstOff;
        OL_WriteNative(Dst, In->DstType, Value);
    }
    if (Short && D->Malformed++ == 0)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_FRAME_ERR_EID, CFE_EVS_EventType_ERROR,
                          "%s frame of %u bytes is shorter than the map reads", Topic, (unsigned int)Len);
    }
}

/** Keep every device input of a frame on Topic for the next step's models. */
static void OL_ApplyDevIns(const char *Topic, const uint8 *Body, size_t Len)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    uint32              i;

    for (i = 0; i < D->Map.DevInCount; ++i)
    {
        const OL_DevIn_t *In = &D->Map.DevIns[i];

        if (strcmp(In->Topic, Topic) != 0 || (size_t)In->SrcOff + OL_TypeSize(In->SrcType) > Len)
        {
            continue;
        }
        if (In->HasInst && ((size_t)In->InstOff + OL_TypeSize(In->InstType) > Len ||
                            OL_ReadLeInt(Body + In->InstOff, In->InstType) != In->Inst))
        {
            continue;
        }
        D->DevIn[i] = OL_ReadLe(Body + In->SrcOff, In->SrcType) * In->Scale + In->Bias;
    }
}

static int64 OL_NowMs(void)
{
    OS_time_t Now;

    OS_GetLocalTime(&Now);
    return OS_TimeGetTotalMilliseconds(Now);
}

/** Put a commanded value in its slot for the open step. */
static void OL_Command(OL_Group_t Group, uint16 Slot, double Value)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;

    switch (Group)
    {
        case OL_WHEEL:
            D->Wheels[Slot] = Value;
            D->GroupsTouched |= ORRERY_LINK_FLAG_WHEELS;
            break;
        case OL_THRUSTER:
            D->Thrusters[Slot] = Value;
            D->GroupsTouched |= ORRERY_LINK_FLAG_THRUSTERS;
            break;
        case OL_ROD:
            D->Rods[Slot] = Value;
            D->GroupsTouched |= ORRERY_LINK_FLAG_RODS;
            break;
        default:
            D->Torque[Slot]  = Value;
            D->TorqueTouched = true;
            break;
    }
}

/** Take the outputs the device models wrote since the last step closed into their slots. */
static void OL_TakeDeviceOutputs(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    uint32              Got;
    uint32              i;

    Got = orrery_devices_take(D->DevOut, D->DevWritten, D->Map.DevOutCount);
    for (i = 0; i < Got; ++i)
    {
        const OL_DevOut_t *Out = &D->Map.DevOuts[i];

        if (D->DevWritten[i])
        {
            OL_Command(Out->Group, Out->Slot, D->DevOut[i] * Out->Scale + Out->Bias);
        }
    }
}

/** Apply DEVFAULTS: each placed device's fault, so a fault holds across a core restart. */
static void OL_ApplyDeviceFaults(const uint8 *Body, size_t Len)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    uint32              Count;
    uint32              i;

    if (Len != ORRERY_LINK_DEVFAULTS_BYTES)
    {
        D->Malformed++;
        return;
    }
    if (!D->Devices || orrery_devices_fault == NULL)
    {
        return;
    }
    Count = (uint32)OL_ReadLeInt(Body + 16, OL_U32);
    for (i = 0; i < Count && i < ORRERY_LINK_DEVFAULTS_MAX && i < D->Map.DevCount; ++i)
    {
        const uint8 *Entry = Body + 24 + 16 * i;

        orrery_devices_fault(i, (uint32)OL_ReadLeInt(Entry, OL_U32), OL_ReadLe(Entry + 8, OL_F64));
    }
}

/** Send the step's device transactions as DEVTRACE, ahead of its ACK. */
static void OL_SendDeviceTrace(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    uint32              Dropped = 0;
    uint32              Len;

    if (orrery_devices_trace == NULL)
    {
        return;
    }
    Len = orrery_devices_trace(D->Trace + ORRERY_LINK_DEVTRACE_HEAD, ORRERY_LINK_DEVTRACE_MAX, &Dropped);
    if (Len == 0 && Dropped == 0)
    {
        return;
    }
    OL_PutU64(D->Trace, D->OpenStep);
    OL_PutU32(D->Trace + 8, Dropped);
    OL_PutU32(D->Trace + 12, 0);
    OL_Send("DEVTRACE", D->Trace, ORRERY_LINK_DEVTRACE_HEAD + Len);
}

static void OL_ResendAck(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;

    if (OL_Send("ACK", D->LastAck, sizeof(D->LastAck)))
    {
        D->AckResends++;
    }
}

/** Forget the step state when the world starts over at a lower frame number. */
static void OL_NoteFrame(uint64 Frame)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;

    if (Frame < D->SeenFrame)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_RESTART_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "the world restarted: frame %llu after %llu", (unsigned long long)Frame,
                          (unsigned long long)D->SeenFrame);
        D->OpenStep  = 0;
        D->AckedStep = 0;
        OL_ClearPending();
    }
    D->SeenFrame = Frame;
}

/** Open step N: time, the ingress messages, then the wakeups due. */
static void OL_RunStep(uint64 Frame, double SimTimeS)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    uint32              i;

    D->OpenStep     = Frame;
    D->OpenTimeS    = SimTimeS;
    D->EndSeen      = false;
    D->WaitReported = false;
    OL_ClearPending();
    OL_SyncTime(SimTimeS);
    if (D->Devices)
    {
        orrery_devices_step(Frame, SimTimeS, D->DevIn, D->Map.DevInCount);
    }

    for (i = 0; i < D->Map.MsgCount; ++i)
    {
        CFE_MSG_Message_t *Msg = &D->Msgs[i].Buffer.Msg;

        if (D->Map.Msgs[i].Cmd)
        {
            CFE_MSG_GenerateChecksum(Msg);
        }
        else
        {
            CFE_SB_TimeStampMsg(Msg);
        }
        CFE_SB_TransmitMsg(Msg, true);
    }
    for (i = 0; i < D->Map.WakeCount; ++i)
    {
        const OL_Wake_t   *W     = &D->Map.Wakes[i];
        uint64             Index = Frame - 1;
        CFE_MSG_Message_t *Msg   = &D->Wakes[i].Buffer.Msg;

        if (Index < W->Offset || (Index - W->Offset) % W->Every != 0)
        {
            continue;
        }
        if (W->Cmd)
        {
            CFE_MSG_GenerateChecksum(Msg);
        }
        else
        {
            CFE_SB_TimeStampMsg(Msg);
        }
        CFE_SB_TransmitMsg(Msg, true);
    }

    D->StepsRun++;
    if (D->StepsRun == 1 || D->StepsRun % ORRERY_LINK_EVENT_EVERY == 0)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_STEP_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "step %llu at %.3f s: %lu steps, %lu acks, %lu resent, %lu malformed, %lu refused",
                          (unsigned long long)Frame, SimTimeS, (unsigned long)D->StepsRun,
                          (unsigned long)D->AcksSent, (unsigned long)D->AckResends, (unsigned long)D->Malformed,
                          (unsigned long)D->Refused);
    }
}

/** Close the open step: its commands, then ACK. */
static void OL_FinishStep(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    uint8               Cmd[ORRERY_LINK_CMD_BYTES];
    uint8               Act[ORRERY_LINK_ACTUATORS_BYTES];
    uint8              *Ack = D->LastAck;
    uint32              i;

    if (D->Devices)
    {
        OL_TakeDeviceOutputs();
        OL_SendDeviceTrace();
    }
    D->EndSeen = false;
    if (D->TorqueTouched)
    {
        OL_PutF64(Cmd, D->OpenTimeS);
        for (i = 0; i < OL_TORQUE_AXES; ++i)
        {
            OL_PutF64(Cmd + 8 + 8 * i, D->Torque[i]);
        }
        OL_PutU64(Cmd + 32, D->OpenStep);
        OL_Send("CMD", Cmd, sizeof(Cmd));
    }
    if (D->GroupsTouched != 0)
    {
        uint32 G = D->GroupsTouched;

        memset(Act, 0, sizeof(Act));
        OL_PutF64(Act, D->OpenTimeS);
        OL_PutU64(Act + 8, D->OpenStep);
        OL_PutU32(Act + 16, G);
        OL_PutU32(Act + 20, (G & ORRERY_LINK_FLAG_WHEELS) ? D->Map.Wheels : 0);
        OL_PutU32(Act + 24, (G & ORRERY_LINK_FLAG_THRUSTERS) ? D->Map.Thrusters : 0);
        OL_PutU32(Act + 28, (G & ORRERY_LINK_FLAG_RODS) ? D->Map.Rods : 0);
        for (i = 0; i < OL_MAX_WHEELS; ++i)
        {
            OL_PutF64(Act + 32 + 8 * i, D->Wheels[i]);
        }
        for (i = 0; i < OL_MAX_THRUSTERS; ++i)
        {
            OL_PutF64(Act + 96 + 8 * i, D->Thrusters[i]);
        }
        for (i = 0; i < OL_MAX_RODS; ++i)
        {
            OL_PutF64(Act + 224 + 8 * i, D->Rods[i]);
        }
        OL_Send("ACTUATORS", Act, sizeof(Act));
    }

    memset(Ack, 0, ORRERY_LINK_ACK_BYTES);
    OL_PutF64(Ack, D->OpenTimeS);
    OL_PutU64(Ack + 8, D->OpenStep);
    Ack[16] = ORRERY_LINK_ACK_MODE_NONE;
    OL_PutU32(Ack + 20, D->StepsRun);
    D->AckedStep = D->OpenStep;
    D->OpenStep  = 0;
    OL_ClearPending();
    if (OL_Send("ACK", Ack, ORRERY_LINK_ACK_BYTES))
    {
        D->AcksSent++;
    }
}

/** A step the world asks to run: steps count from 1; a repeat of an acked step is answered with the same ACK. */
static void OL_StepAsked(uint64 Frame, double SimTimeS)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;

    if (Frame == 0 || Frame == D->OpenStep)
    {
        return;
    }
    if (Frame == D->AckedStep)
    {
        OL_ResendAck();
        return;
    }
    OL_RunStep(Frame, SimTimeS);
}

static void OL_HandleFrame(const char *Topic, const uint8 *Body, size_t Len)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;

    D->FramesReceived++;
    if (strcmp(Topic, "SENSOR") == 0)
    {
        double SimTimeS;
        uint64 Frame;
        bool   Repeat;

        if (Len != ORRERY_LINK_SENSOR_BYTES)
        {
            D->Malformed++;
            return;
        }
        SimTimeS = OL_ReadLe(Body, OL_F64);
        Frame    = (uint64)OL_ReadLeInt(Body + 32, OL_U64);
        OL_NoteFrame(Frame);
        Repeat         = (Frame == D->SensorFrame);
        D->SensorFrame = Frame;
        D->SensorTimeS = SimTimeS;
        OL_ApplyIns(Topic, Body, Len);
        OL_ApplyDevIns(Topic, Body, Len);
        if (Frame != 0 && Frame == D->AckedStep)
        {
            OL_ResendAck();
        }
        else if (Repeat && Frame != 0 && Frame != D->OpenStep)
        {
            /* The world re-sends only SENSOR: a step whose STEP was lost runs on its repeat. */
            OL_RunStep(Frame, SimTimeS);
        }
        return;
    }
    if (strcmp(Topic, "STEP") == 0)
    {
        double SimTimeS;
        uint64 Frame;

        if (Len != ORRERY_LINK_STEP_BYTES)
        {
            D->Malformed++;
            return;
        }
        SimTimeS = OL_ReadLe(Body, OL_F64);
        Frame    = (uint64)OL_ReadLeInt(Body + 8, OL_U64);
        OL_NoteFrame(Frame);
        OL_ApplyIns(Topic, Body, Len);
        OL_ApplyDevIns(Topic, Body, Len);
        OL_StepAsked(Frame, SimTimeS);
        return;
    }
    if (strcmp(Topic, "DEVFAULTS") == 0)
    {
        OL_ApplyDeviceFaults(Body, Len);
        return;
    }
    OL_ApplyIns(Topic, Body, Len);
    OL_ApplyDevIns(Topic, Body, Len);
}

/** Read one multipart frame from the world; false when none is waiting. */
static bool OL_DrainOne(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    zmq_msg_t           Topic;
    zmq_msg_t           Body;
    char                TopicText[OL_TOPIC_MAX];
    size_t              TopicLen;
    int                 More    = 0;
    size_t              MoreLen = sizeof(More);

    zmq_msg_init(&Topic);
    if (zmq_msg_recv(&Topic, D->Sub, ZMQ_DONTWAIT) < 0)
    {
        zmq_msg_close(&Topic);
        return false;
    }
    TopicLen = zmq_msg_size(&Topic);
    memset(TopicText, 0, sizeof(TopicText));
    if (TopicLen < sizeof(TopicText))
    {
        memcpy(TopicText, zmq_msg_data(&Topic), TopicLen);
    }
    zmq_msg_close(&Topic);

    if (zmq_getsockopt(D->Sub, ZMQ_RCVMORE, &More, &MoreLen) != 0 || !More)
    {
        D->Malformed++;
        return true;
    }
    zmq_msg_init(&Body);
    if (zmq_msg_recv(&Body, D->Sub, 0) < 0)
    {
        zmq_msg_close(&Body);
        D->Malformed++;
        return true;
    }
    More    = 0;
    MoreLen = sizeof(More);
    if (zmq_getsockopt(D->Sub, ZMQ_RCVMORE, &More, &MoreLen) == 0 && More)
    {
        /* A third part is not the contract: drop the rest of the message. */
        D->Malformed++;
        do
        {
            zmq_msg_t Extra;
            zmq_msg_init(&Extra);
            zmq_msg_recv(&Extra, D->Sub, 0);
            zmq_msg_close(&Extra);
            MoreLen = sizeof(More);
        } while (zmq_getsockopt(D->Sub, ZMQ_RCVMORE, &More, &MoreLen) == 0 && More);
    }
    else if (TopicLen > 0 && TopicLen < sizeof(TopicText))
    {
        OL_HandleFrame(TopicText, (const uint8 *)zmq_msg_data(&Body), zmq_msg_size(&Body));
    }
    else
    {
        D->Malformed++;
    }
    zmq_msg_close(&Body);
    return true;
}

/* --------------------------------------------------------------------------
 * The bus.
 */

static void OL_ApplyOuts(CFE_SB_MsgId_Atom_t MidValue, const CFE_SB_Buffer_t *Buf)
{
    ORRERY_LINK_Data_t *D       = &ORRERY_LINK_Data;
    CFE_MSG_Type_t      Type    = CFE_MSG_Type_Invalid;
    CFE_MSG_Size_t      Size    = 0;
    size_t              Header;
    const uint8        *Payload = (const uint8 *)Buf;
    bool                Matched = false;
    uint32              i;

    CFE_MSG_GetType(&Buf->Msg, &Type);
    CFE_MSG_GetSize(&Buf->Msg, &Size);
    Header = OL_HeaderSize(Type == CFE_MSG_Type_Cmd);

    for (i = 0; i < D->Map.OutCount; ++i)
    {
        const OL_Out_t *Out = &D->Map.Outs[i];
        double          Value;

        if (Out->Mid != MidValue)
        {
            continue;
        }
        Matched = true;
        if (D->OpenStep == 0)
        {
            continue;
        }
        if (Header + Out->SrcOff + OL_TypeSize(Out->SrcType) > Size)
        {
            D->Malformed++;
            continue;
        }
        Value = OL_ReadNative(Payload + Header + Out->SrcOff, Out->SrcType) * Out->Scale + Out->Bias;
        OL_Command(Out->Group, Out->Slot, Value);
    }
    if (Matched && D->OpenStep == 0)
    {
        /* A command between steps reaches no step. */
        D->Refused++;
    }
}

static void OL_HandleBus(const CFE_SB_Buffer_t *Buf)
{
    ORRERY_LINK_Data_t *D     = &ORRERY_LINK_Data;
    CFE_SB_MsgId_t      MsgId = CFE_SB_INVALID_MSG_ID;
    CFE_SB_MsgId_Atom_t MidValue;

    CFE_MSG_GetMsgId(&Buf->Msg, &MsgId);
    MidValue = CFE_SB_MsgIdToValue(MsgId);
    OL_ApplyOuts(MidValue, Buf);
    if (MidValue != D->Map.EndMid)
    {
        return;
    }
    if (D->OpenStep == 0)
    {
        if (D->Refused++ == 0)
        {
            CFE_EVS_SendEvent(ORRERY_LINK_STRAY_ERR_EID, CFE_EVS_EventType_ERROR,
                              "end message 0x%04X with no step open: ignored", (unsigned int)MidValue);
        }
        return;
    }
    if (D->Devices && orrery_devices_waiting() != NULL)
    {
        D->EndSeen     = true;
        D->WaitSinceMs = OL_NowMs();
        return;
    }
    OL_FinishStep();
}

/** Close a step whose end message came while a closing device had outputs to write. */
static void OL_CheckDevices(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    const char         *Waiting;

    if (D->OpenStep == 0 || !D->EndSeen)
    {
        return;
    }
    Waiting = orrery_devices_waiting();
    if (Waiting == NULL)
    {
        OL_FinishStep();
        return;
    }
    if (!D->WaitReported && OL_NowMs() - D->WaitSinceMs > ORRERY_LINK_DEVICE_WAIT_MS)
    {
        D->WaitReported = true;
        CFE_EVS_SendEvent(ORRERY_LINK_DEVICE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "step %llu: device %s has not written all its outputs", (unsigned long long)D->OpenStep,
                          Waiting);
    }
}

/* --------------------------------------------------------------------------
 * Start-up.
 */

static bool OL_ReadMap(void)
{
    ORRERY_LINK_Data_t *D    = &ORRERY_LINK_Data;
    const char         *Path = getenv("ORRERY_LINK_MAP");
    osal_id_t           Fd   = OS_OBJECT_ID_UNDEFINED;
    size_t              Have = 0;
    uint32_t            BadLine;
    char                Why[OL_WHY_MAX];

    if (Path == NULL || Path[0] == '\0')
    {
        Path = ORRERY_LINK_MAP_PATH;
    }
    if (OS_OpenCreate(&Fd, Path, OS_FILE_FLAG_NONE, OS_READ_ONLY) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_MAP_ERR_EID, CFE_EVS_EventType_ERROR, "no link map at %s", Path);
        return false;
    }
    for (;;)
    {
        int32 Got = OS_read(Fd, ORRERY_LINK_MapText + Have, ORRERY_LINK_MAP_MAX - Have);

        if (Got < 0)
        {
            OS_close(Fd);
            CFE_EVS_SendEvent(ORRERY_LINK_MAP_ERR_EID, CFE_EVS_EventType_ERROR, "link map %s unreadable", Path);
            return false;
        }
        if (Got == 0)
        {
            break;
        }
        Have += (size_t)Got;
        if (Have == ORRERY_LINK_MAP_MAX)
        {
            OS_close(Fd);
            CFE_EVS_SendEvent(ORRERY_LINK_MAP_ERR_EID, CFE_EVS_EventType_ERROR,
                              "link map %s exceeds %u bytes", Path, (unsigned int)ORRERY_LINK_MAP_MAX);
            return false;
        }
    }
    OS_close(Fd);
    ORRERY_LINK_MapText[Have] = '\0';

    if (!OL_MapParse(ORRERY_LINK_MapText, &D->Map, &BadLine, Why, sizeof(Why)))
    {
        CFE_EVS_SendEvent(ORRERY_LINK_MAP_ERR_EID, CFE_EVS_EventType_ERROR, "link map %s line %lu: %s", Path,
                          (unsigned long)BadLine, Why);
        return false;
    }
    return true;
}

static bool OL_InitMessages(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    uint32              i;

    for (i = 0; i < D->Map.MsgCount; ++i)
    {
        const OL_Msg_t    *M   = &D->Map.Msgs[i];
        CFE_MSG_Message_t *Msg = &D->Msgs[i].Buffer.Msg;

        memset(&D->Msgs[i], 0, sizeof(D->Msgs[i]));
        if (CFE_MSG_Init(Msg, CFE_SB_ValueToMsgId(M->Mid), OL_HeaderSize(M->Cmd) + M->Size) != CFE_SUCCESS ||
            (M->Cmd && CFE_MSG_SetFcnCode(Msg, M->Code) != CFE_SUCCESS))
        {
            CFE_EVS_SendEvent(ORRERY_LINK_MAP_ERR_EID, CFE_EVS_EventType_ERROR,
                              "msg %lu: 0x%04X is not a message this bus takes", (unsigned long)i,
                              (unsigned int)M->Mid);
            return false;
        }
    }
    for (i = 0; i < D->Map.WakeCount; ++i)
    {
        const OL_Wake_t   *W   = &D->Map.Wakes[i];
        CFE_MSG_Message_t *Msg = &D->Wakes[i].Buffer.Msg;

        memset(&D->Wakes[i], 0, sizeof(D->Wakes[i]));
        if (CFE_MSG_Init(Msg, CFE_SB_ValueToMsgId(W->Mid), OL_HeaderSize(W->Cmd)) != CFE_SUCCESS ||
            (W->Cmd && CFE_MSG_SetFcnCode(Msg, W->Code) != CFE_SUCCESS))
        {
            CFE_EVS_SendEvent(ORRERY_LINK_MAP_ERR_EID, CFE_EVS_EventType_ERROR,
                              "wake %lu: 0x%04X is not a message this bus takes", (unsigned long)i,
                              (unsigned int)W->Mid);
            return false;
        }
    }
    return true;
}

static bool OL_Subscribe(CFE_SB_MsgId_Atom_t MidValue)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    CFE_Status_t        Status;

    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(MidValue), D->Pipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_SB_ERR_EID, CFE_EVS_EventType_ERROR, "cannot subscribe to 0x%04X: 0x%08X",
                          (unsigned int)MidValue, (unsigned int)Status);
        return false;
    }
    return true;
}

static bool OL_InitBus(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    CFE_Status_t        Status;
    uint32              i;
    uint32              j;

    Status = CFE_SB_CreatePipe(&D->Pipe, ORRERY_LINK_PIPE_DEPTH, ORRERY_LINK_PIPE_NAME);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_SB_ERR_EID, CFE_EVS_EventType_ERROR, "cannot create the pipe: 0x%08X",
                          (unsigned int)Status);
        return false;
    }
    if (!OL_Subscribe(D->Map.EndMid))
    {
        return false;
    }
    for (i = 0; i < D->Map.OutCount; ++i)
    {
        bool Seen = (D->Map.Outs[i].Mid == D->Map.EndMid);

        for (j = 0; j < i && !Seen; ++j)
        {
            Seen = (D->Map.Outs[j].Mid == D->Map.Outs[i].Mid);
        }
        if (!Seen && !OL_Subscribe(D->Map.Outs[i].Mid))
        {
            return false;
        }
    }
    return true;
}

static const char *OL_Endpoint(const char *EnvName, const char *Default)
{
    const char *Env = getenv(EnvName);

    return (Env != NULL && Env[0] != '\0') ? Env : Default;
}

static bool OL_InitWorld(void)
{
    ORRERY_LINK_Data_t *D       = &ORRERY_LINK_Data;
    const char         *Sensor  = OL_Endpoint("ORRERY_ZMQ_SENSOR_ENDPOINT", "tcp://127.0.0.1:5580");
    const char         *Command = OL_Endpoint("ORRERY_ZMQ_CMD_ENDPOINT", "tcp://127.0.0.1:5581");
    const char         *Name    = OL_Endpoint("ORRERY_VEHICLE", "orrery_link");
    int                 Linger  = 0;
    int                 Timeout = ORRERY_LINK_SEND_TIMEOUT;
    uint8               Hello[ORRERY_LINK_HELLO_BYTES];

    D->Context = zmq_ctx_new();
    D->Sub     = D->Context ? zmq_socket(D->Context, ZMQ_SUB) : NULL;
    D->Push    = D->Context ? zmq_socket(D->Context, ZMQ_PUSH) : NULL;
    if (D->Sub == NULL || D->Push == NULL || zmq_setsockopt(D->Sub, ZMQ_SUBSCRIBE, "", 0) != 0 ||
        zmq_setsockopt(D->Sub, ZMQ_LINGER, &Linger, sizeof(Linger)) != 0 ||
        zmq_setsockopt(D->Push, ZMQ_LINGER, &Linger, sizeof(Linger)) != 0 ||
        zmq_setsockopt(D->Push, ZMQ_SNDTIMEO, &Timeout, sizeof(Timeout)) != 0 || zmq_connect(D->Sub, Sensor) != 0 ||
        zmq_connect(D->Push, Command) != 0)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "cannot reach the world (%s, %s): %s",
                          Sensor, Command, zmq_strerror(zmq_errno()));
        return false;
    }

    memset(Hello, 0, sizeof(Hello));
    OL_PutU32(Hello, ORRERY_LINK_CONTRACT);
    strncpy((char *)Hello + 8, Name, 32);
    OL_Send("HELLO", Hello, sizeof(Hello));

    CFE_EVS_SendEvent(ORRERY_LINK_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "ready: contract %d as %s, sensor %s, cmd %s", ORRERY_LINK_CONTRACT, Name, Sensor, Command);
    /* The system log reaches the console whatever the mission's event routing; control waits on it. */
    CFE_ES_WriteToSysLog("orrery_link: contract %d ready as %s\n", ORRERY_LINK_CONTRACT, Name);
    return true;
}

static bool OL_InitDevices(void);

static CFE_Status_t OL_Init(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;

    memset(D, 0, sizeof(*D));
    if (CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY) != CFE_SUCCESS)
    {
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }
    if (!OL_ReadMap() || !OL_InitMessages() || !OL_InitBus() || !OL_InitDevices())
    {
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }
    CFE_EVS_SendEvent(ORRERY_LINK_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "map: %lu msgs, %lu in, %lu out, %lu wakes, end 0x%04X, counts %lu/%lu/%lu",
                      (unsigned long)D->Map.MsgCount, (unsigned long)D->Map.InCount, (unsigned long)D->Map.OutCount,
                      (unsigned long)D->Map.WakeCount, (unsigned int)D->Map.EndMid, (unsigned long)D->Map.Wheels,
                      (unsigned long)D->Map.Thrusters, (unsigned long)D->Map.Rods);

    D->ClockLinked = (ORRERY_SimClock_Set != NULL);
    if (!D->ClockLinked)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_TIME_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "onboard time is the host clock: orrery_time is not linked into cFE TIME");
    }
    return OL_InitWorld() ? CFE_SUCCESS : CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
}

static void OL_Pump(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    zmq_pollitem_t      Item;
    CFE_SB_Buffer_t    *Buf = NULL;
    int                 n;

    memset(&Item, 0, sizeof(Item));
    Item.socket = D->Sub;
    Item.events = ZMQ_POLLIN;
    if (zmq_poll(&Item, 1, ORRERY_LINK_POLL_MS) > 0)
    {
        for (n = 0; n < ORRERY_LINK_DRAIN_MAX && OL_DrainOne(); ++n)
        {
        }
    }
    while (CFE_SB_ReceiveBuffer(&Buf, D->Pipe, CFE_SB_POLL) == CFE_SUCCESS)
    {
        OL_HandleBus(Buf);
    }
    if (D->Devices)
    {
        OL_CheckDevices();
    }
}

/** Attach to the device host when the map places devices; the host must have read the same map. */
static bool OL_InitDevices(void)
{
    ORRERY_LINK_Data_t *D = &ORRERY_LINK_Data;
    int                 Placed;

    if (D->Map.DevCount == 0)
    {
        return true;
    }
    if (orrery_devices_attach == NULL || orrery_devices_step == NULL || orrery_devices_waiting == NULL ||
        orrery_devices_take == NULL)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_DEVICE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "the map places %lu devices, but orrery_devices.so is not preloaded",
                          (unsigned long)D->Map.DevCount);
        return false;
    }
    Placed = orrery_devices_attach(D->Map.DevInCount, D->Map.DevOutCount);
    if (Placed != (int)D->Map.DevCount)
    {
        CFE_EVS_SendEvent(ORRERY_LINK_DEVICE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "the device host read another map: %d devices for this map's %lu", Placed,
                          (unsigned long)D->Map.DevCount);
        return false;
    }
    D->Devices = true;
    CFE_EVS_SendEvent(ORRERY_LINK_DEVICE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "devices: %lu placed, %lu inputs, %lu outputs", (unsigned long)D->Map.DevCount,
                      (unsigned long)D->Map.DevInCount, (unsigned long)D->Map.DevOutCount);
    return true;
}

void ORRERY_LINK_Main(void)
{
    ORRERY_LINK_Data_t *D         = &ORRERY_LINK_Data;
    uint32              RunStatus = CFE_ES_RunStatus_APP_RUN;

    if (OL_Init() != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }
    while (CFE_ES_RunLoop(&RunStatus))
    {
        OL_Pump();
    }
    if (D->Sub != NULL)
    {
        zmq_close(D->Sub);
    }
    if (D->Push != NULL)
    {
        zmq_close(D->Push);
    }
    if (D->Context != NULL)
    {
        zmq_ctx_term(D->Context);
    }
    CFE_ES_ExitApp(RunStatus);
}
