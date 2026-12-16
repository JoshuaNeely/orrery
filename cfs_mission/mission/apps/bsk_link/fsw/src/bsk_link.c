/*
 * bsk_link: Basilisk <-> cFS bridge. Subscribes to the Basilisk sensor feed over
 * ZeroMQ, decodes it with the mission EDS schema, and forwards commands back. */

#include "bsk_link_app.h"

#include <errno.h>
#include <stdio.h> /* snprintf, for naming installed rows in an event line */
#include <stdlib.h>
#include <string.h>
#include <zmq.h>

#include "cfe.h"
#include "cfe_time_msg.h" /* TIME command structs and FCs for clock sync */
#include "bsk_link_events.h"
#include "edslib_binding_objects.h"
#include "edslib_displaydb.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
/* CF MIDs for the store's transfer records; message layouts come from orrery_bus_msg.h. */
#include "cf_msgids.h"
/* Recorders built from the scenario's [[store]] rows by codegen/emit_store. */
#include "orrery_store.h"

/* Compiled mission EDS database, linked whole-archive and referenced only by this symbol. */
extern const EdsLib_DatabaseObject_t ORRERY_DATABASE;

BSK_LinkAppData_t BSK_LinkAppData;

static void *BSK_LinkZmqContext  = NULL;
static void *BSK_LinkZmqSocket   = NULL;

/* Endpoints resolved once at init from the environment, else the compiled defaults. */
#define BSK_LINK_ENDPOINT_MAX 128
static char BSK_LinkSensorEndpoint[BSK_LINK_ENDPOINT_MAX] = BSK_LINK_ZMQ_ENDPOINT;
static char BSK_LinkCmdEndpoint[BSK_LINK_ENDPOINT_MAX]    = BSK_LINK_ZMQ_CMD_ENDPOINT;
static bool  BSK_LinkZmqConnected = false;

/* Egress (cFS -> sim) PUSH socket; SUB sockets cannot send. */
static void *BSK_LinkZmqPushSocket = NULL;

/* The main task services the SB pipe; the reader task services the ZMQ feed.
 * Both hold BSK_LinkDataMutex around app data, never across a wait. */
static osal_id_t       BSK_LinkDataMutex;
static CFE_ES_TaskId_t BSK_LinkReaderTaskID;
static volatile bool   BSK_LinkReaderRun    = false;
static volatile bool   BSK_LinkReaderActive = false;

static void BSK_Link_ReaderTask(void);

/* EDS id of BSK_LINK/SensorFrame, resolved by name and checked against the generated constant. */
static EdsLib_Id_t BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;

/* Decode buffer allocated once at startup: EdsLib has no public release call. */
static EdsLib_Binding_Buffer_Content_t *BSK_LinkFrameBuffer = NULL;

/* Equipment manifest handshake: not a registry row, so it has its own id and buffer. */
static EdsLib_Id_t                      BSK_LinkEquipmentTypeId = EDSLIB_ID_INVALID;
static EdsLib_Binding_Buffer_Content_t *BSK_LinkEquipmentBuffer = NULL;
static size_t                           BSK_LinkEquipmentFrameSize = 0;

/* Wire length of one SensorFrame from the schema; other lengths are rejected before decode. */
static size_t BSK_LinkSensorFrameSize = 0;

/* Per registry row: resolved EDS id and a private decode buffer. */
static EdsLib_Id_t                      BSK_LinkWorldTypeIds[BSK_LINK_FRAME_ROWS];
static EdsLib_Binding_Buffer_Content_t *BSK_LinkWorldBuffers[BSK_LINK_FRAME_ROWS];

/* --------------------------------------------------------------------------
 */

/**
 * Report a decode failure once, with the reason. */
static void BSK_Link_ReportDecodeFailure(const char *Where, size_t Size, size_t Expected)
{
    if (BSK_LinkAppData.MalformedMsgCount == 0)
    {
        CFE_EVS_SendEvent(BSK_LINK_DECODE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "link frame decode failed at %s (payload %u bytes, schema says %u)", Where,
                          (unsigned int)Size, (unsigned int)Expected);
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Read one scalar field from a decoded container; EDSLIB_BASICTYPE_NONE if absent or not scalar. */
static EdsLib_BasicType_t BSK_Link_ReadScalar(const EdsLib_Binding_DescriptorObject_t *Frame, const char *Name,
                                              double *Out)
{
    EdsLib_DataTypeDB_EntityInfo_t    MemberInfo;
    EdsLib_Binding_DescriptorObject_t Field;
    EdsLib_GenericValueBuffer_t       Value;
    uint16                            SubIndex;

    if (EdsLib_DisplayDB_GetIndexByName(&ORRERY_DATABASE, Frame->EdsId, Name, &SubIndex) != EDSLIB_SUCCESS ||
        EdsLib_DataTypeDB_GetMemberByIndex(&ORRERY_DATABASE, Frame->EdsId, SubIndex, &MemberInfo) != EDSLIB_SUCCESS)
    {
        return EDSLIB_BASICTYPE_NONE;
    }

    EdsLib_Binding_InitSubObject(&Field, Frame, &MemberInfo);
    memset(&Value, 0, sizeof(Value));
    if (EdsLib_Binding_LoadValue(&Field, &Value) != EDSLIB_SUCCESS)
    {
        return EDSLIB_BASICTYPE_NONE;
    }

    switch (Value.ValueType)
    {
        case EDSLIB_BASICTYPE_FLOAT:
            /* Floats load into the long double FloatingPoint member, not fpdbl. */
            *Out = (double)Value.Value.FloatingPoint;
            return Value.ValueType;
        case EDSLIB_BASICTYPE_SIGNED_INT:
            *Out = (double)Value.Value.SignedInteger;
            return Value.ValueType;
        case EDSLIB_BASICTYPE_UNSIGNED_INT:
            *Out = (double)Value.Value.UnsignedInteger;
            return Value.ValueType;
        default:
            return EDSLIB_BASICTYPE_NONE;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Decode one BSK_LINK/SensorFrame payload, including the OmegaBnB array. */
static bool BSK_Link_DecodeSensorFrame(const void *Payload, size_t Size)
{
    EdsLib_Binding_DescriptorObject_t Frame;
    EdsLib_DataTypeDB_EntityInfo_t    MemberInfo;
    EdsLib_Binding_DescriptorObject_t Omega;
    uint16                            SubIndex;

    /* Attach the buffer and apply EDS defaults before unpacking the wire bytes. */
    EdsLib_Binding_InitDescriptor(&Frame, &ORRERY_DATABASE, BSK_LinkSensorTypeId);
    EdsLib_Binding_SetDescBuffer(&Frame, BSK_LinkFrameBuffer);
    EdsLib_Binding_InitStaticFields(&Frame);

    if (Size != BSK_LinkSensorFrameSize)
    {
        BSK_Link_ReportDecodeFailure("size", Size, BSK_LinkSensorFrameSize);
        return false;
    }

    if (EdsLib_Binding_InitFromPackedBuffer(&Frame, Payload, Size) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure("unpack", Size, BSK_LinkSensorFrameSize);
        return false;
    }

    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_SIMTIME, &BSK_LinkAppData.LastSimTimeS) != EDSLIB_BASICTYPE_FLOAT)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_SIMTIME, Size, BSK_LinkSensorFrameSize);
        return false;
    }

    /* Frame is a counter: accept either integer width, reject anything else. */
    {
        double FrameValue = 0.0;
        if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_FRAME, &FrameValue) == EDSLIB_BASICTYPE_NONE)
        {
            BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_FRAME, Size, BSK_LinkSensorFrameSize);
            return false;
        }
        BSK_LinkAppData.LastFrame = (uint64)FrameValue;
    }

    if (EdsLib_DisplayDB_GetIndexByName(&ORRERY_DATABASE, Frame.EdsId, BSK_LINK_FIELD_OMEGA, &SubIndex) !=
        EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_OMEGA, Size, BSK_LinkSensorFrameSize);
        return false;
    }
    if (EdsLib_DataTypeDB_GetMemberByIndex(&ORRERY_DATABASE, Frame.EdsId, SubIndex, &MemberInfo) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_OMEGA, Size, BSK_LinkSensorFrameSize);
        return false;
    }

    EdsLib_Binding_InitSubObject(&Omega, &Frame, &MemberInfo);
    for (uint16 Axis = 0; Axis < BSK_LINK_OMEGA_AXES; ++Axis)
    {
        EdsLib_DataTypeDB_EntityInfo_t    ElemInfo;
        EdsLib_Binding_DescriptorObject_t Elem;
        EdsLib_GenericValueBuffer_t       Value;

        if (EdsLib_DataTypeDB_GetMemberByIndex(&ORRERY_DATABASE, Omega.EdsId, Axis, &ElemInfo) != EDSLIB_SUCCESS)
        {
            BSK_Link_ReportDecodeFailure("OmegaBnB[]", Size, BSK_LinkSensorFrameSize);
            return false;
        }
        EdsLib_Binding_InitSubObject(&Elem, &Omega, &ElemInfo);
        memset(&Value, 0, sizeof(Value));
        if (EdsLib_Binding_LoadValue(&Elem, &Value) != EDSLIB_SUCCESS ||
            Value.ValueType != EDSLIB_BASICTYPE_FLOAT)
        {
            return false;
        }
        BSK_LinkAppData.OmegaBnB[Axis] = (double)Value.Value.FloatingPoint;
    }

    return true;
}

/* --------------------------------------------------------------------------
 */

/**
 * Publish the last decoded sensor frame as BSK_LINK_SENSOR_FRAME_TLM. */
static void BSK_Link_PublishSensorFrame(void)
{
    CFE_Status_t Status;

    BSK_LinkAppData.SensorFrameTlm.Payload.SimTimeS = BSK_LinkAppData.LastSimTimeS;
    memcpy(BSK_LinkAppData.SensorFrameTlm.Payload.OmegaBnB, BSK_LinkAppData.OmegaBnB,
           sizeof(BSK_LinkAppData.SensorFrameTlm.Payload.OmegaBnB));
    BSK_LinkAppData.SensorFrameTlm.Payload.Frame = BSK_LinkAppData.LastFrame;

    CFE_SB_TimeStampMsg(CFE_MSG_PTR(BSK_LinkAppData.SensorFrameTlm.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(BSK_LinkAppData.SensorFrameTlm.TelemetryHeader), true);
    if (Status != CFE_SUCCESS && BSK_LinkAppData.SensorTlmPublishFail == 0)
    {
        CFE_EVS_SendEvent(BSK_LINK_PUBLISH_ERR_EID, CFE_EVS_EventType_ERROR,
                          "sensor frame publish rejected: 0x%08x", (unsigned int)Status);
    }
    if (Status != CFE_SUCCESS)
    {
        BSK_LinkAppData.SensorTlmPublishFail++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Publish the equipment state on the bus for obc_hk. */
static void BSK_Link_AnnounceEquipmentState(void)
{
    static BskEquipmentState_Payload_t Last;
    static bool                  HaveLast = false;

    BSK_LinkAppData_t     *App = &BSK_LinkAppData;
    BskEquipmentState_Payload_t  Now;
    CFE_Status_t           Status;

    Now.SimTimeS      = App->LastSimTimeS;
    Now.Frame         = App->LastFrame;
    Now.Result       = App->EquipmentStatus;
    Now.DeclaredBits  = App->EquipmentDeclaredBits;
    Now.StreamedBits  = App->EquipmentStreamingBits;
    Now.SilentBits    = App->EquipmentSilentBits;
    Now.DeniedBits    = App->EquipmentDeniedBits;
    Now.BuiltHash     = BSK_LINK_EQUIPMENT_REGISTRY_HASH;
    Now.WorldHash     = App->EquipmentFrameCount ? App->EquipmentDeclaredHash : 0u;
    Now.DeclaredTypes = App->EquipmentDeclaredTypes;

    /* Publish only on change; obc_hk republishes the last state at 1 Hz. */
    if (HaveLast && Last.Result == Now.Result && Last.DeclaredBits == Now.DeclaredBits &&
        Last.StreamedBits == Now.StreamedBits && Last.SilentBits == Now.SilentBits &&
        Last.DeniedBits == Now.DeniedBits && Last.BuiltHash == Now.BuiltHash &&
        Last.WorldHash == Now.WorldHash && Last.DeclaredTypes == Now.DeclaredTypes)
    {
        return;
    }

    App->EquipmentStateTlm.Payload = Now;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(App->EquipmentStateTlm.TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(App->EquipmentStateTlm.TelemetryHeader), true);
    if (Status != CFE_SUCCESS)
    {
        /* Counted, not evented: a stale report shows on the ground through OBC_HK. */
        App->EquipmentStatePublishFail++;
    }
    else
    {
        Last     = Now;
        HaveLast = true;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Validate one member of an observability frame, descending into arrays. */
static bool BSK_Link_ValidateMember(const EdsLib_Binding_DescriptorObject_t *Parent, uint16 Index, size_t Size,
                                    uint16 Want, unsigned Depth)
{
    EdsLib_DataTypeDB_EntityInfo_t    Info;
    EdsLib_DataTypeDB_TypeInfo_t      SubInfo;
    EdsLib_Binding_DescriptorObject_t Obj;
    EdsLib_GenericValueBuffer_t       Value;

    if (Depth > 4)
    {
        BSK_Link_ReportDecodeFailure("member depth", Size, Want);
        return false;
    }
    if (EdsLib_DataTypeDB_GetMemberByIndex(&ORRERY_DATABASE, Parent->EdsId, Index, &Info) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure("member", Size, Want);
        return false;
    }
    EdsLib_Binding_InitSubObject(&Obj, Parent, &Info);
    memset(&Value, 0, sizeof(Value));
    if (EdsLib_Binding_LoadValue(&Obj, &Value) == EDSLIB_SUCCESS)
    {
        if (Value.ValueType == EDSLIB_BASICTYPE_NONE)
        {
            BSK_Link_ReportDecodeFailure("member value", Size, Want);
            return false;
        }
        return true;
    }

    /* Arrays refuse an atomic load, so validate their elements; an atomic refusal is a failure. */
    if (EdsLib_DataTypeDB_GetTypeInfo(&ORRERY_DATABASE, Obj.EdsId, &SubInfo) != EDSLIB_SUCCESS ||
        SubInfo.NumSubElements == 0)
    {
        BSK_Link_ReportDecodeFailure("member value", Size, Want);
        return false;
    }
    for (uint16 Sub = 0; Sub < SubInfo.NumSubElements; ++Sub)
    {
        if (!BSK_Link_ValidateMember(&Obj, Sub, Size, Want, Depth + 1))
        {
            return false;
        }
    }
    return true;
}

/**
 * Decode, validate and publish one observability frame. */
static bool BSK_Link_WorldFrame(unsigned RowIndex, const void *Payload, size_t Size)
{
    const BskLink_WorldFrameDef_t        *Row        = &BskLink_WorldFrames[RowIndex];
    EdsLib_Binding_DescriptorObject_t     Frame;
    EdsLib_DataTypeDB_TypeInfo_t          TypeInfo;
    double                                SimTime    = 0.0;
    double                                FrameValue = 0.0;
    BSK_Link_WorldFrameTlm_t             *Msg        = &BSK_LinkAppData.WorldFrameTlm[RowIndex];
    CFE_Status_t                          Status;

    if (!EdsLib_Is_Valid(BSK_LinkWorldTypeIds[RowIndex]))
    {
        return false; /* init already reported the unresolved schema */
    }

    EdsLib_Binding_InitDescriptor(&Frame, &ORRERY_DATABASE, BSK_LinkWorldTypeIds[RowIndex]);
    EdsLib_Binding_SetDescBuffer(&Frame, BSK_LinkWorldBuffers[RowIndex]);
    EdsLib_Binding_InitStaticFields(&Frame);

    if (Size != Row->Size)
    {
        BSK_Link_ReportDecodeFailure("size", Size, Row->Size);
        return false;
    }
    if (EdsLib_Binding_InitFromPackedBuffer(&Frame, Payload, Size) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure("unpack", Size, Row->Size);
        return false;
    }

    /* Every declared member must load from this buffer before the frame is published. */
    if (EdsLib_DataTypeDB_GetTypeInfo(&ORRERY_DATABASE, Frame.EdsId, &TypeInfo) != EDSLIB_SUCCESS ||
        TypeInfo.NumSubElements == 0)
    {
        BSK_Link_ReportDecodeFailure("members", Size, Row->Size);
        return false;
    }
    for (uint16 Index = 0; Index < TypeInfo.NumSubElements; ++Index)
    {
        if (!BSK_Link_ValidateMember(&Frame, Index, Size, Row->Size, 0))
        {
            return false;
        }
    }

    /* SimTimeS and Frame lead every observability frame. */
    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_SIMTIME, &SimTime) != EDSLIB_BASICTYPE_FLOAT)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_SIMTIME, Size, Row->Size);
        return false;
    }
    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_FRAME, &FrameValue) == EDSLIB_BASICTYPE_NONE)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_FRAME, Size, Row->Size);
        return false;
    }

    memcpy(Msg->Payload, Payload, Row->Size);
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(Msg->TelemetryHeader));
    Status = CFE_SB_TransmitMsg(CFE_MSG_PTR(Msg->TelemetryHeader), true);
    if (Status != CFE_SUCCESS)
    {
        if (BSK_LinkAppData.WorldFramePublishFail[RowIndex] == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_PUBLISH_ERR_EID, CFE_EVS_EventType_ERROR,
                              "%s publish rejected: 0x%08x", Row->Label, (unsigned int)Status);
        }
        BSK_LinkAppData.WorldFramePublishFail[RowIndex]++;
    }

    BSK_LinkAppData.WorldFrameCounts[RowIndex]++;
    if (Row->IdField != NULL)
    {
        /* Record the instance id this frame carries; a missing id field reads as NONE and never counts. */
        double Id = 0.0;
        if (BSK_Link_ReadScalar(&Frame, Row->IdField, &Id) != EDSLIB_BASICTYPE_NONE && Id >= 1.0 && Id <= 32.0)
        {
            BSK_LinkAppData.EquipmentStreamedIds[Row->IdSlot] |= 1u << ((unsigned)Id - 1u);
        }
    }
    if ((BSK_LinkAppData.WorldFrameCounts[RowIndex] == 1) ||
        ((BSK_LinkAppData.WorldFrameCounts[RowIndex] % BSK_LINK_SENSOR_EVENT_EVERY) == 0))
    {
        CFE_EVS_SendEvent(Row->EvsId, CFE_EVS_EventType_INFORMATION,
                          "basilisk %s t=%.1fs frame=%llu total=%lu", Row->Label, SimTime,
                          (unsigned long long)FrameValue,
                          (unsigned long)BSK_LinkAppData.WorldFrameCounts[RowIndex]);
    }
    return true;
}

static int BSK_Link_WorldFrameLookup(const char *Topic)
{
    for (unsigned Index = 0; Index < BSK_LINK_FRAME_ROWS; ++Index)
    {
        if (strcmp(Topic, BskLink_WorldFrames[Index].Topic) == 0)
        {
            return (int)Index;
        }
    }
    return -1;
}

/* --------------------------------------------------------------------------
 */

/**
 * Set the mission clock from the frame's sim time: MET follows the simulation. */
static void BSK_Link_SyncMissionTime(void)
{
    CFE_TIME_SetMETCmd_t  MetCmd;
    CFE_TIME_SetSTCFCmd_t StcfCmd;
    double                Frac;

    memset(&StcfCmd, 0, sizeof(StcfCmd));
    if (CFE_MSG_Init(CFE_MSG_PTR(StcfCmd.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_TIME_CMD_MID),
                     sizeof(StcfCmd)) != CFE_SUCCESS)
    {
        return; /* fixed mid and size: never send half a command */
    }
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(StcfCmd.CommandHeader), CFE_TIME_SET_STCF_CC);
    /* Zero STCF so spacecraft time equals MET (epoch = sim start); set it before MET. */

    memset(&MetCmd, 0, sizeof(MetCmd));
    if (CFE_MSG_Init(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_TIME_CMD_MID),
                     sizeof(MetCmd)) != CFE_SUCCESS)
    {
        return;
    }
    CFE_MSG_SetFcnCode(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_TIME_SET_MET_CC);

    MetCmd.Payload.Seconds = (uint32)BSK_LinkAppData.LastSimTimeS;
    Frac                   = BSK_LinkAppData.LastSimTimeS - (double)MetCmd.Payload.Seconds;
    if (Frac < 0.0 || Frac >= 1.0)
    {
        Frac = 0.0; /* malformed timecode: use whole seconds */
    }
    MetCmd.Payload.MicroSeconds = (uint32)(Frac * 1000000.0);

    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(StcfCmd.CommandHeader), true) != CFE_SUCCESS)
    {
        return; /* count only complete syncs */
    }
    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(MetCmd.CommandHeader), true) == CFE_SUCCESS)
    {
        BSK_LinkAppData.TimeSyncCount++;
        if (BSK_LinkAppData.TimeSyncCount == 1)
        {
            CFE_EVS_SendEvent(BSK_LINK_TIME_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "mission clock slaved to link timecode: MET %u s, STCF pinned 0",
                              (unsigned int)MetCmd.Payload.Seconds);
        }
    }
}

/**
 * TIME SET (ground): set MET, only in FREEZE and only forward.
 * In FOLLOW the next frame overwrites MET; ATS and SC compare on MET, so it never steps back.
 */
static void BSK_Link_HandleTimeSet(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize)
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

    memset(&MetCmd, 0, sizeof(MetCmd));
    if (CFE_MSG_Init(CFE_MSG_PTR(MetCmd.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_TIME_CMD_MID),
                     sizeof(MetCmd)) != CFE_SUCCESS)
    {
        return; /* fixed mid and size: never send half a command */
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
static void BSK_Link_HandleTimeSync(const CFE_SB_Buffer_t *BufPtr, size_t MsgSize)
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
static void BSK_Link_WakeSequencer(void)
{
    ScWakeupCmd_t Wake;
    CFE_Status_t  Status;
    double        Frac;

    memset(&Wake, 0, sizeof(Wake));
    if (CFE_MSG_Init(CFE_MSG_PTR(Wake.CommandHeader), CFE_SB_ValueToMsgId(ORRERY_SC_WAKEUP_MID), sizeof(Wake)) !=
        CFE_SUCCESS)
    {
        return; /* fixed mid and size: never send half a command */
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

/* --------------------------------------------------------------------------
 */

/**
 * Send [topic, payload] on the egress PUSH socket; false if there is no socket or the queue is full.
 * The bus payload already has the BSK_LINK wire layout, so no encoding is needed. */
static bool BSK_Link_EgressFrame(const void *Payload, size_t Size, const char *TopicText)
{
    zmq_msg_t Topic;
    zmq_msg_t Out;

    if (BSK_LinkZmqPushSocket == NULL)
    {
        return false;
    }

    zmq_msg_init_size(&Topic, strlen(TopicText));
    memcpy(zmq_msg_data(&Topic), TopicText, strlen(TopicText));
    zmq_msg_init_size(&Out, Size);
    memcpy(zmq_msg_data(&Out), Payload, Size);

    if (zmq_msg_send(&Topic, BSK_LinkZmqPushSocket, ZMQ_SNDMORE | ZMQ_DONTWAIT) > 0 &&
        zmq_msg_send(&Out, BSK_LinkZmqPushSocket, ZMQ_DONTWAIT) > 0)
    {
        return true;
    }

    /* On failure the messages are still owned here and must be closed. */
    zmq_msg_close(&Topic);
    zmq_msg_close(&Out);
    return false;
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one torque command from the bus to the sim. */
static void BSK_Link_ForwardTorque(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskTorqueCmd_Payload_t   Body;

    BSK_LinkAppData.TorqueRecvCount++;

    /* Copy out of the bus buffer: it is valid only during this callback. */
    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskTorqueCmdTlm_t))
    {
        /* A wrong length means struct/schema drift; count it here. */
        BSK_LinkAppData.TorqueDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_CMD_TOPIC))
    {
        BSK_LinkAppData.TorqueFwdCount++;
        if ((BSK_LinkAppData.TorqueFwdCount == 1) ||
            ((BSK_LinkAppData.TorqueFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_TORQUE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "torque forwarded t=%.1fs tx=%+.5f %+.5f %+.5f total=%lu", Body.SimTimeS,
                              Body.TorqueSumB[0], Body.TorqueSumB[1], Body.TorqueSumB[2],
                              (unsigned long)BSK_LinkAppData.TorqueFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.TorqueDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "torque dropped: no egress capacity (%s)", BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.TorqueDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one lockstep step ack to the sim; a lost ack stalls the simulation. */
static void BSK_Link_ForwardStepAck(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskStepAck_Payload_t     Body;

    BSK_LinkAppData.AckRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskStepAckTlm_t))
    {
        BSK_LinkAppData.AckDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_ACK_TOPIC))
    {
        BSK_LinkAppData.AckFwdCount++;
        if ((BSK_LinkAppData.AckFwdCount == 1) ||
            ((BSK_LinkAppData.AckFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_TORQUE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "step ack forwarded t=%.1fs frame=%llu mode=%u total=%lu", Body.SimTimeS,
                              (unsigned long long)Body.Frame, (unsigned int)Body.Mode,
                              (unsigned long)BSK_LinkAppData.AckFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.AckDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_ACK_ERR_EID, CFE_EVS_EventType_ERROR,
                              "step ack dropped: no egress capacity (%s); sim will stall at its barrier",
                              BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.AckDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one camera config to the sim, applied at the next frame boundary. */
static void BSK_Link_ForwardCamConfig(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskCamConfig_Payload_t   Body;

    BSK_LinkAppData.CamRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskCamConfigTlm_t))
    {
        BSK_LinkAppData.CamDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_CAM_TOPIC))
    {
        BSK_LinkAppData.CamFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_CAM_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "cam config forwarded t=%.1fs camera=%llu shutter=%llu rate=%.3fs total=%lu",
                          Body.SimTimeS, (unsigned long long)Body.CameraId, (unsigned long long)Body.Shutter,
                          Body.RenderRateS, (unsigned long)BSK_LinkAppData.CamFwdCount);
    }
    else
    {
        if (BSK_LinkAppData.CamDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "cam config dropped: no egress capacity (%s)", BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.CamDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one control mode change to the sim; it is applied once and never re-sent. */
static void BSK_Link_ForwardControlMode(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskControlModeCmd_Payload_t      Body;

    BSK_LinkAppData.ControlModeRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskControlModeCmdTlm_t))
    {
        BSK_LinkAppData.ControlModeDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_CONTROL_MODE_TOPIC))
    {
        BSK_LinkAppData.ControlModeFwdCount++;
        CFE_EVS_SendEvent(BSK_LINK_CONTROL_MODE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "control-mode handover forwarded t=%.1fs control mode=%llu owner=%llu frame=%llu total=%lu",
                          Body.SimTimeS, (unsigned long long)Body.ControlMode,
                          (unsigned long long)Body.Owner, (unsigned long long)Body.Frame,
                          (unsigned long)BSK_LinkAppData.ControlModeFwdCount);
    }
    else
    {
        if (BSK_LinkAppData.ControlModeDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "control-mode handover dropped: no egress capacity (%s)", BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.ControlModeDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Forward one per-tick burn frame to the sim; each frame applies one tick of thrust. */
static void BSK_Link_ForwardBurn(const CFE_SB_Buffer_t *BufPtr)
{
    const CFE_MSG_Message_t *Msg    = &BufPtr->Msg;
    size_t                   MsgLen = 0;
    BskBurnCmd_Payload_t     Body;

    BSK_LinkAppData.BurnRecvCount++;

    CFE_MSG_GetSize(Msg, &MsgLen);
    if (MsgLen != sizeof(BskBurnCmdTlm_t))
    {
        BSK_LinkAppData.BurnDropCount++;
        return;
    }
    memcpy(&Body, (const uint8 *)Msg + sizeof(CFE_MSG_TelemetryHeader_t), sizeof(Body));

    if (BSK_Link_EgressFrame(&Body, sizeof(Body), BSK_LINK_BURN_TOPIC))
    {
        BSK_LinkAppData.BurnFwdCount++;
        if ((BSK_LinkAppData.BurnFwdCount == 1) ||
            ((BSK_LinkAppData.BurnFwdCount % BSK_LINK_TORQUE_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_BURN_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "burn frame forwarded t=%.1fs F=%.3g N burn=%llu total=%lu", Body.SimTimeS, Body.ForceN,
                              (unsigned long long)Body.BurnId, (unsigned long)BSK_LinkAppData.BurnFwdCount);
        }
    }
    else
    {
        if (BSK_LinkAppData.BurnDropCount == 0)
        {
            CFE_EVS_SendEvent(BSK_LINK_EGRESS_ERR_EID, CFE_EVS_EventType_ERROR,
                              "burn frame dropped: no egress capacity (%s); one tick of thrust lost",
                              BSK_LinkCmdEndpoint);
        }
        BSK_LinkAppData.BurnDropCount++;
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Receive one multipart [topic, payload] frame from the feed, if one is queued. */

/**
 * Name the rows a mask selects, for an event line. */
static void BSK_Link_EquipmentMaskNames(uint32 Mask, char *Out, size_t Size)
{
    size_t Used = 0;

    Out[0] = '\0';
    for (unsigned Index = 0; Index < BSK_LINK_FRAME_ROWS; ++Index)
    {
        if ((Mask & (1u << Index)) == 0)
        {
            continue;
        }
        const int Written = snprintf(Out + Used, Size - Used, "%s%s", (Used ? "," : ""),
                                     BskLink_WorldFrames[Index].Label);
        if (Written < 0 || (size_t)Written >= Size - Used)
        {
            break;
        }
        Used += (size_t)Written;
    }
    if (Used == 0)
    {
        snprintf(Out, Size, "-");
    }
}

/**
 * Compare declared (manifest), built (registry digest) and streaming equipment. */
static const char *BSK_Link_EquipmentSlotLabel(uint8 Slot)
{
    for (unsigned Index = 0; Index < BSK_LINK_FRAME_ROWS; ++Index)
    {
        if (BskLink_WorldFrames[Index].IdSlot == (int8_t)Slot)
        {
            return BskLink_WorldFrames[Index].Label;
        }
    }
    return "instance";
}

static unsigned BSK_Link_EquipmentFirstId(uint32 Mask)
{
    for (unsigned Bit = 0; Bit < 32; ++Bit)
    {
        if ((Mask & (1u << Bit)) != 0)
        {
            return Bit + 1;
        }
    }
    return 0;
}

static void BSK_Link_EvaluateEquipment(void)
{
    BSK_LinkAppData_t *App = &BSK_LinkAppData;
    char               Claimed[96];
    char               Denied[96];
    uint8              Result;

    App->EquipmentStreamingBits = 0;
    for (unsigned Index = 0; Index < BSK_LINK_FRAME_ROWS; ++Index)
    {
        if (App->WorldFrameCounts[Index] > 0)
        {
            App->EquipmentStreamingBits |= (1u << Index);
        }
    }

    if (App->EquipmentDeclaredHash != BSK_LINK_EQUIPMENT_REGISTRY_HASH)
    {
        App->EquipmentSilentBits = 0;
        App->EquipmentDeniedBits = 0;
        App->EquipmentIdBits     = 0;
        Result            = BSK_LINK_EQUIPMENT_STALE;
    }
    else if (App->EquipmentFrameCount <= BSK_LINK_EQUIPMENT_GRACE_TICKS)
    {
        /* No result until every declared part has had BSK_LINK_EQUIPMENT_GRACE_TICKS to arrive. */
        App->EquipmentSilentBits = 0;
        App->EquipmentDeniedBits = 0;
        App->EquipmentIdBits     = 0;
        App->EquipmentStatus    = BSK_LINK_EQUIPMENT_UNKNOWN;
        return;
    }
    else
    {
        App->EquipmentSilentBits = App->EquipmentDeclaredBits & ~App->EquipmentStreamingBits;
        App->EquipmentDeniedBits = App->EquipmentStreamingBits & ~App->EquipmentDeclaredBits;
        App->EquipmentIdBits     = 0;
        App->EquipmentIdDenied   = false;
        if (App->EquipmentSilentBits != 0)
        {
            Result = BSK_LINK_EQUIPMENT_SILENT;
        }
        else if (App->EquipmentDeniedBits != 0)
        {
            Result = BSK_LINK_EQUIPMENT_DENIED;
        }
        else
        {
            /* Rows agree; now compare per-instance ids declared vs. streamed. */
            Result = BSK_LINK_EQUIPMENT_MATCHED;
            for (uint8 Slot = 0; Slot < BSK_LINK_EQUIPMENT_ID_SLOTS; ++Slot)
            {
                uint32 IdSilent = App->EquipmentDeclaredIds[Slot] & ~App->EquipmentStreamedIds[Slot];
                uint32 IdDenied = App->EquipmentStreamedIds[Slot] & ~App->EquipmentDeclaredIds[Slot];
                if (IdSilent != 0)
                {
                    App->EquipmentIdBits     = IdSilent;
                    App->EquipmentIdSlot     = Slot;
                    App->EquipmentIdDenied   = false;
                    Result            = BSK_LINK_EQUIPMENT_SILENT;
                    break;
                }
                if (IdDenied != 0)
                {
                    App->EquipmentIdBits   = IdDenied;
                    App->EquipmentIdSlot   = Slot;
                    App->EquipmentIdDenied = true;
                    Result          = BSK_LINK_EQUIPMENT_DENIED;
                    break;
                }
            }
        }
    }

    if (Result == App->EquipmentStatus)
    {
        return;
    }
    App->EquipmentStatus = Result;

    switch (Result)
    {
        case BSK_LINK_EQUIPMENT_STALE:
            App->EquipmentAbort = true;
            CFE_EVS_SendEvent(BSK_LINK_EQUIPMENT_ERR_EID, CFE_EVS_EventType_CRITICAL,
                              "EQUIPMENT ABORT: firmware built from registry %08x, world runs %08x - declared=%08x. "
                              "Rebuild (cfs_mission/build.sh) or match the scenario; refusing the barrier.",
                              (unsigned int)BSK_LINK_EQUIPMENT_REGISTRY_HASH, (unsigned int)App->EquipmentDeclaredHash,
                              (unsigned int)App->EquipmentDeclaredBits);
            break;
        case BSK_LINK_EQUIPMENT_SILENT:
            if (App->EquipmentIdBits != 0)
            {
                CFE_EVS_SendEvent(BSK_LINK_EQUIPMENT_REPORT_EID, CFE_EVS_EventType_ERROR,
                                  "EQUIPMENT SILENT: manifest claims %s id %u but no frame carried it - "
                                  "ids declared=%08x streamed=%08x",
                                  BSK_Link_EquipmentSlotLabel(App->EquipmentIdSlot), BSK_Link_EquipmentFirstId(App->EquipmentIdBits),
                                  (unsigned int)App->EquipmentDeclaredIds[App->EquipmentIdSlot],
                                  (unsigned int)App->EquipmentStreamedIds[App->EquipmentIdSlot]);
            }
            else
            {
                BSK_Link_EquipmentMaskNames(App->EquipmentSilentBits, Claimed, sizeof(Claimed));
                CFE_EVS_SendEvent(BSK_LINK_EQUIPMENT_REPORT_EID, CFE_EVS_EventType_ERROR,
                                  "EQUIPMENT SILENT: manifest claims %s (%08x) but the bus never streamed it - "
                                  "channel stays off, declared=%08x streamed=%08x",
                                  Claimed, (unsigned int)App->EquipmentSilentBits, (unsigned int)App->EquipmentDeclaredBits,
                                  (unsigned int)App->EquipmentStreamingBits);
            }
            break;
        case BSK_LINK_EQUIPMENT_DENIED:
            if (App->EquipmentIdBits != 0)
            {
                CFE_EVS_SendEvent(BSK_LINK_EQUIPMENT_REPORT_EID, CFE_EVS_EventType_ERROR,
                                  "EQUIPMENT DENIED: bus streams %s id %u that the manifest denies - "
                                  "ids declared=%08x streamed=%08x",
                                  BSK_Link_EquipmentSlotLabel(App->EquipmentIdSlot), BSK_Link_EquipmentFirstId(App->EquipmentIdBits),
                                  (unsigned int)App->EquipmentDeclaredIds[App->EquipmentIdSlot],
                                  (unsigned int)App->EquipmentStreamedIds[App->EquipmentIdSlot]);
            }
            else
            {
                BSK_Link_EquipmentMaskNames(App->EquipmentDeniedBits, Denied, sizeof(Denied));
                CFE_EVS_SendEvent(BSK_LINK_EQUIPMENT_REPORT_EID, CFE_EVS_EventType_ERROR,
                                  "EQUIPMENT DENIED: bus streams %s (%08x) that the manifest denies - "
                                  "declared=%08x streamed=%08x",
                                  Denied, (unsigned int)App->EquipmentDeniedBits, (unsigned int)App->EquipmentDeclaredBits,
                                  (unsigned int)App->EquipmentStreamingBits);
            }
            break;
        case BSK_LINK_EQUIPMENT_MATCHED:
            CFE_EVS_SendEvent(BSK_LINK_EQUIPMENT_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "EQUIPMENT MATCHED: declared=%08x streamed=%08x registry=%08x - manifest, build, and bus agree",
                              (unsigned int)App->EquipmentDeclaredBits, (unsigned int)App->EquipmentStreamingBits,
                              (unsigned int)BSK_LINK_EQUIPMENT_REGISTRY_HASH);
            break;
        default:
            break;
    }
}

/**
 * Decode and check one BSK_LINK/EquipmentManifest (declared mask, registry digest, instance ids). */
static bool BSK_Link_DecodeEquipmentFrame(const void *Payload, size_t Size)
{
    EdsLib_Binding_DescriptorObject_t Frame;
    double                            Bits = 0.0;
    double                            Hash = 0.0;

    if (!EdsLib_Is_Valid(BSK_LinkEquipmentTypeId))
    {
        return false; /* init already reported the unresolved schema */
    }

    EdsLib_Binding_InitDescriptor(&Frame, &ORRERY_DATABASE, BSK_LinkEquipmentTypeId);
    EdsLib_Binding_SetDescBuffer(&Frame, BSK_LinkEquipmentBuffer);
    EdsLib_Binding_InitStaticFields(&Frame);

    if (Size != BSK_LinkEquipmentFrameSize)
    {
        BSK_Link_ReportDecodeFailure("equipment size", Size, BSK_LinkEquipmentFrameSize);
        return false;
    }
    if (EdsLib_Binding_InitFromPackedBuffer(&Frame, Payload, Size) != EDSLIB_SUCCESS)
    {
        BSK_Link_ReportDecodeFailure("equipment unpack", Size, BSK_LinkEquipmentFrameSize);
        return false;
    }
    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_DECLARED_BITS, &Bits) == EDSLIB_BASICTYPE_NONE)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_DECLARED_BITS, Size, BSK_LinkEquipmentFrameSize);
        return false;
    }
    if (BSK_Link_ReadScalar(&Frame, BSK_LINK_FIELD_REGISTRY_HASH, &Hash) == EDSLIB_BASICTYPE_NONE)
    {
        BSK_Link_ReportDecodeFailure(BSK_LINK_FIELD_REGISTRY_HASH, Size, BSK_LinkEquipmentFrameSize);
        return false;
    }
    for (unsigned Slot = 0; Slot < BSK_LINK_EQUIPMENT_ID_SLOTS; ++Slot)
    {
        char   Field[16];
        double Mask = 0.0;
        snprintf(Field, sizeof(Field), "DeclaredIds%u", Slot);
        if (BSK_Link_ReadScalar(&Frame, Field, &Mask) == EDSLIB_BASICTYPE_NONE)
        {
            BSK_Link_ReportDecodeFailure(Field, Size, BSK_LinkEquipmentFrameSize);
            return false;
        }
        BSK_LinkAppData.EquipmentDeclaredIds[Slot] = (uint32)Mask;
    }
    {
        /* Hardware presence mask, read as a double like Frame; stored and forwarded, never checked. */
        double Types = 0.0;
        if (BSK_Link_ReadScalar(&Frame, "DeclaredTypes", &Types) == EDSLIB_BASICTYPE_NONE)
        {
            BSK_Link_ReportDecodeFailure("DeclaredTypes", Size, BSK_LinkEquipmentFrameSize);
            return false;
        }
        BSK_LinkAppData.EquipmentDeclaredTypes = (uint64)Types;
    }

    BSK_LinkAppData.EquipmentDeclaredBits = (uint32)Bits;
    BSK_LinkAppData.EquipmentDeclaredHash = (uint32)Hash;
    BSK_LinkAppData.EquipmentFrameCount++;
    BSK_Link_EvaluateEquipment();
    return true;
}

/* --------------------------------------------------------------------------
 * Image store, bounded by the scenario's [[store]] row. */
static void BSK_Link_EmitCamStorage(void); /* defined with the image intake below */

#define BSK_LINK_STORE_INDEX_MAX   512 /* same RAM budget as cam's manifest walk;
                                         * the build keeps capacity_files <= this */
#define BSK_LINK_STORE_PENDING_MAX  8   /* in-flight acknowledged transfers        */

typedef struct
{
    char   Path[BSK_LINK_STORE_PATH_MAX];
    uint64 Size;
    int64  When;   /* mtime seconds: the file's own creation stamp */
    uint8  Proven; /* 1: an acknowledged transfer for this path was recorded */
    uint8  Seen;   /* boot scratch: file is present on disk; unseen lines are dropped */
} BskStoreEntry_t;

static BskStoreEntry_t BskStoreIndex[BSK_LINK_STORE_INDEX_MAX];
static uint32          BskStoreIndexCount;
static uint8           BskStoreUntrackedWarned;
static char            BskStorePending[BSK_LINK_STORE_PENDING_MAX][BSK_LINK_STORE_PATH_MAX];
static uint32          BskStorePendingCount;

/* Seconds since the Unix epoch -> "YYYY-MM-DDTHH:MM:SSZ" via days-from-civil, without libc's timezone table.
 * Uses the container's wall clock, not mission time. */
static void BSK_Link_FormatUtc(int64 Seconds, char *Buf, size_t Len)
{
    int64 Days = Seconds / 86400;
    int64 Secs = Seconds % 86400;
    int64 Era, Doe, Yoe, Year, Doy, Mp, Day, Month;

    if (Secs < 0)
    {
        Secs += 86400;
        Days -= 1; /* floor division, correct before 1970 */
    }
    Days += 719468;
    Era   = (Days >= 0 ? Days : Days - 146096) / 146097;
    Doe   = Days - Era * 146097;                     /* day of era  [0,146096] */
    Yoe   = (Doe - Doe / 1460 + Doe / 36524 - Doe / 146096) / 365;
    Year  = Yoe + Era * 400;
    Doy   = Doe - (365 * Yoe + Yoe / 4 - Yoe / 100); /* day of year   [0,365] */
    Mp    = (5 * Doy + 2) / 153;                     /* month index   [0,11]  */
    Day   = Doy - (153 * Mp + 2) / 5 + 1;
    Month = Mp < 10 ? Mp + 3 : Mp - 9;
    Year += (Month <= 2);
    snprintf(Buf, Len, "%04llu-%02llu-%02lluT%02llu:%02llu:%02lluZ",
             (unsigned long long)Year, (unsigned long long)Month, (unsigned long long)Day,
             (unsigned long long)(Secs / 3600), (unsigned long long)((Secs / 60) % 60),
             (unsigned long long)(Secs % 60));
}

/* Ground inventory /cf/manifest.txt, rewritten by the store on every change. */
typedef struct
{
    char   Path[BSK_LINK_STORE_PATH_MAX];
    uint64 Size;
    int64  When; /* mtime seconds; ties broken by Path */
} BskManifestEntry_t;

static BskManifestEntry_t BskManifestWalk[BSK_LINK_STORE_INDEX_MAX];
static uint8              BskManifestPublished; /* one INFO per boot */

/* Sort by creation time, then name, so the listing is stable. */
static void BSK_Link_ManifestInsert(uint32 *Count, const char *Path, uint64 Size, int64 When)
{
    uint32 At = *Count;

    while (At > 0 && (BskManifestWalk[At - 1u].When > When ||
                      (BskManifestWalk[At - 1u].When == When && strcmp(BskManifestWalk[At - 1u].Path, Path) > 0)))
    {
        BskManifestWalk[At] = BskManifestWalk[At - 1u];
        At--;
    }
    snprintf(BskManifestWalk[At].Path, sizeof(BskManifestWalk[At].Path), "%s", Path);
    BskManifestWalk[At].Size = Size;
    BskManifestWalk[At].When = When;
    *Count += 1;
}

static void BSK_Link_ManifestWrite(void)
{
    char        Line[BSK_LINK_STORE_PATH_MAX + 64];
    osal_id_t   DirId;
    osal_id_t   Fd;
    os_dirent_t Entry;
    os_fstat_t  Stats;
    bool        Ok;
    uint32      Walked = 0;
    uint32      Files  = 0;

    if (OS_DirectoryOpen(&DirId, BSK_LINK_STORE_DIR) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory refused: %s unreadable - has the store ever run?", BSK_LINK_STORE_DIR);
        return;
    }
    while (OS_DirectoryRead(DirId, &Entry) == OS_SUCCESS)
    {
        char        Path[BSK_LINK_STORE_PATH_MAX];
        const char *Name = OS_DIRENTRY_NAME(Entry);

        if (Name[0] == '\0' || Name[0] == '.')
        {
            continue; /* store internals: .part files and the catalog */
        }
        snprintf(Path, sizeof(Path), "%s/%s", BSK_LINK_STORE_DIR, Name);
        if (OS_stat(Path, &Stats) != OS_SUCCESS)
        {
            /* Files that cannot be requested are skipped and reported. */
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "inventory skipped %s: status %d", Name, (int)OS_stat(Path, &Stats));
            continue;
        }
        if (Walked >= BSK_LINK_STORE_INDEX_MAX)
        {
            /* The sort buffer holds the store's file capacity; a larger store is refused, not truncated. */
            OS_DirectoryClose(DirId);
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "inventory refused: store holds over %u files (sort budget) - previous kept",
                              (unsigned int)BSK_LINK_STORE_INDEX_MAX);
            return;
        }
        BSK_Link_ManifestInsert(&Walked, Path, (uint64)OS_FILESTAT_SIZE(Stats), (int64)OS_FILESTAT_TIME(Stats));
    }
    OS_DirectoryClose(DirId);

    Ok = OS_OpenCreate(&Fd, BSK_LINK_STORE_MANIFEST_PART, OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE,
                       OS_WRITE_ONLY) == OS_SUCCESS;
    if (!Ok)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory unwriteable: %s refused creation", BSK_LINK_STORE_MANIFEST_PART);
        return;
    }
    snprintf(Line, sizeof(Line), "path,size_bytes,created_utc\n");
    if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
    {
        Ok = false;
    }
    for (uint32 At = 0; At < Walked && Ok; ++At)
    {
        char When[32];

        BSK_Link_FormatUtc(BskManifestWalk[At].When, When, sizeof(When));
        snprintf(Line, sizeof(Line), "%s,%llu,%s\n", BskManifestWalk[At].Path,
                 (unsigned long long)BskManifestWalk[At].Size, When);
        if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
        {
            Ok = false; /* no manifest rather than a partial one */
        }
        else
        {
            Files++;
        }
    }
    OS_close(Fd);

    if (Ok)
    {
        Ok = OS_mv(BSK_LINK_STORE_MANIFEST_PART, BSK_LINK_STORE_MANIFEST) == OS_SUCCESS;
    }
    if (!Ok)
    {
        OS_remove(BSK_LINK_STORE_MANIFEST_PART); /* the old inventory, if any, stays valid */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory write failed: %s may be telling yesterday", BSK_LINK_STORE_MANIFEST);
        return;
    }
    if (!BskManifestPublished)
    {
        BskManifestPublished = 1;
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "inventory published: %s - %u files standing", BSK_LINK_STORE_MANIFEST,
                          (unsigned int)Files);
    }
}

/* Store catalog: one CSV line per file (path, size, creation, acknowledged), rewritten via
 * .catalog.part and OS_mv. Boot trusts a line only for a file that is present on disk. */
static void BSK_Link_CatalogWrite(void)
{
    char      Line[BSK_LINK_STORE_PATH_MAX + 64];
    osal_id_t Fd;
    bool      Ok;

    if (OS_OpenCreate(&Fd, BSK_LINK_STORE_CATALOG_PART, OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE,
                      OS_WRITE_ONLY) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog unwriteable: receipts will not survive a restart");
        return;
    }
    Ok = true;
    if (OS_write(Fd, "path,size_bytes,created_utc,proven\n", strlen("path,size_bytes,created_utc,proven\n")) < 0)
    {
        Ok = false;
    }
    for (uint32 At = 0; At < BskStoreIndexCount && Ok; ++At)
    {
        snprintf(Line, sizeof(Line), "%s,%llu,%lld,%u\n", BskStoreIndex[At].Path,
                 (unsigned long long)BskStoreIndex[At].Size, (long long)BskStoreIndex[At].When,
                 (unsigned int)BskStoreIndex[At].Proven);
        if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
        {
            Ok = false;
        }
    }
    OS_close(Fd);
    if (!Ok || OS_mv(BSK_LINK_STORE_CATALOG_PART, BSK_LINK_STORE_CATALOG) != OS_SUCCESS)
    {
        OS_remove(BSK_LINK_STORE_CATALOG_PART); /* the old catalog, if any, stays valid */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog write failed: receipts stand for this boot only");
    }
    /* Rewrite the inventory with the catalog, even if the catalog write failed. */
    BSK_Link_ManifestWrite();
}

static uint64 BskCatalogNumber(const char **At, int64 *Signed) /* digits, optional sign */
{
    uint64 Acc = 0;
    bool   Neg = false;

    if (**At == '-')
    {
        Neg = true;
        (*At)++;
    }
    if (**At < '0' || **At > '9')
    {
        return 0xFFFFFFFFFFFFFFFFull; /* marker: not a number */
    }
    while (**At >= '0' && **At <= '9')
    {
        Acc = Acc * 10ull + (uint64)(**At - '0');
        (*At)++;
    }
    if (Signed != NULL)
    {
        *Signed = Neg ? -(int64)Acc : (int64)Acc;
    }
    return Acc;
}

static bool BskCatalogParseLine(char *Line, char *Path, uint64 *Size, int64 *When, uint32 *Proven)
{
    const char *At;
    char       *Comma = strchr(Line, ',');
    uint64      Value;

    if (Comma == NULL || Comma == Line || strlen(Line) >= BSK_LINK_STORE_PATH_MAX)
    {
        return false; /* header or garbage: ignored */
    }
    *Comma = '\0';
    snprintf(Path, BSK_LINK_STORE_PATH_MAX, "%s", Line);
    At = Comma + 1;
    Value = BskCatalogNumber(&At, NULL);
    if (Value == 0xFFFFFFFFFFFFFFFFull || *At != ',')
    {
        return false;
    }
    *Size = Value;
    At++;
    Value = BskCatalogNumber(&At, When);
    if (Value == 0xFFFFFFFFFFFFFFFFull || *At != ',')
    {
        return false;
    }
    At++;
    Value = BskCatalogNumber(&At, NULL);
    if (Value == 0xFFFFFFFFFFFFFFFFull || Value > 1u || *At != '\0')
    {
        return false;
    }
    *Proven = (uint32)Value;
    return true;
}

/* Boot: load the previous catalog; entries start Seen=0 until the directory walk finds the file. */
static void BSK_Link_CatalogLoad(void)
{
    char      Line[BSK_LINK_STORE_PATH_MAX + 64];
    char      Chunk[256];
    osal_id_t Fd;
    int32     Got;
    uint32    Len = 0;
    uint32    Garbage = 0;
    uint32    Skipped = 0;
    bool      Poison = false;

    os_fstat_t Probe;

    if (OS_stat(BSK_LINK_STORE_CATALOG, &Probe) != OS_SUCCESS)
    {
        return; /* no catalog yet */
    }
    if (OS_OpenCreate(&Fd, BSK_LINK_STORE_CATALOG, OS_FILE_FLAG_NONE, OS_READ_ONLY) != OS_SUCCESS)
    {
        return; /* exists but cannot be opened: start empty */
    }
    while ((Got = OS_read(Fd, Chunk, sizeof(Chunk))) > 0)
    {
        for (int32 At = 0; At < Got; ++At)
        {
            if (Chunk[At] == '\n')
            {
                char   Path[BSK_LINK_STORE_PATH_MAX];
                uint64 Size;
                int64  When;
                uint32 Proven;

                Line[Len] = '\0';
                Len = 0;
                if (Poison)
                {
                    /* line too long to be a path: ignored */
                }
                else if (BskStoreIndexCount >= BSK_LINK_STORE_INDEX_MAX)
                {
                    Skipped++;
                }
                else if (BskCatalogParseLine(Line, Path, &Size, &When, &Proven))
                {
                    snprintf(BskStoreIndex[BskStoreIndexCount].Path,
                             sizeof(BskStoreIndex[BskStoreIndexCount].Path), "%s", Path);
                    BskStoreIndex[BskStoreIndexCount].Size   = 0;
                    BskStoreIndex[BskStoreIndexCount].When   = 0;
                    BskStoreIndex[BskStoreIndexCount].Proven = (uint8)Proven;
                    BskStoreIndex[BskStoreIndexCount].Seen   = 0;
                    BskStoreIndexCount++;
                }
                else
                {
                    Garbage++; /* header, or a line that does not parse */
                }
                Poison = false;
                continue;
            }
            if (Len + 1u < sizeof(Line))
            {
                Line[Len++] = Chunk[At];
            }
            else
            {
                Poison = true; /* longer than the index path buffer: ignored */
            }
        }
    }
    if (Len > 0) /* final line without a newline */
    {
        Line[Len] = '\0';
        if (!Poison && BskStoreIndexCount < BSK_LINK_STORE_INDEX_MAX)
        {
            char   Path[BSK_LINK_STORE_PATH_MAX];
            uint64 Size;
            int64  When;
            uint32 Proven;

            if (BskCatalogParseLine(Line, Path, &Size, &When, &Proven))
            {
                snprintf(BskStoreIndex[BskStoreIndexCount].Path,
                         sizeof(BskStoreIndex[BskStoreIndexCount].Path), "%s", Path);
                BskStoreIndex[BskStoreIndexCount].Size   = 0;
                BskStoreIndex[BskStoreIndexCount].When   = 0;
                BskStoreIndex[BskStoreIndexCount].Proven = (uint8)Proven;
                BskStoreIndex[BskStoreIndexCount].Seen   = 0;
                BskStoreIndexCount++;
            }
            else
            {
                Garbage++;
            }
        }
    }
    OS_close(Fd);
    if (Garbage != 0u || Skipped != 0u)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog: %u lines unreadable, %u refused for reach - no claims taken from them",
                          (unsigned int)Garbage, (unsigned int)Skipped);
    }
}

/* Oldest by mtime, ties by path, so every scan picks the same file. */
static int BSK_Link_StoreOldestProven(void)
{
    int Pick = -1;

    for (uint32 At = 0; At < BskStoreIndexCount; ++At)
    {
        if (!BskStoreIndex[At].Proven)
        {
            continue;
        }
        if (Pick < 0 || BskStoreIndex[At].When < BskStoreIndex[Pick].When ||
            (BskStoreIndex[At].When == BskStoreIndex[Pick].When &&
             strcmp(BskStoreIndex[At].Path, BskStoreIndex[Pick].Path) < 0))
        {
            Pick = (int)At;
        }
    }
    return Pick;
}

static void BSK_Link_StoreIndexDrop(uint32 At)
{
    for (uint32 Shift = At; Shift + 1u < BskStoreIndexCount; ++Shift)
    {
        BskStoreIndex[Shift] = BskStoreIndex[Shift + 1u];
    }
    BskStoreIndexCount--;
}

static void BSK_Link_StoreUpdateState(void)
{
    uint64 Pct;
    uint8  State = BSK_LINK_STORE_NOMINAL;

    if (!BSK_LinkAppData.StoreClaimed)
    {
        return; /* no recorder: no bound, no percentages, no divide by zero */
    }
    Pct = (BSK_LinkAppData.StoreUsedBytes * 100u) / BSK_LinkAppData.StoreCapacityBytes;
    if (((uint64)BSK_LinkAppData.StoreFilesNow * 100u) / BSK_LinkAppData.StoreCapacityFiles > Pct)
    {
        Pct = ((uint64)BSK_LinkAppData.StoreFilesNow * 100u) / BSK_LinkAppData.StoreCapacityFiles;
    }
    if (Pct >= 100u)
    {
        State = BSK_LINK_STORE_FULL;
    }
    else if (Pct >= (uint64)BSK_LINK_STORE_WATERMARK)
    {
        State = BSK_LINK_STORE_NEAR_FULL;
    }
    if (State == BSK_LinkAppData.StoreState)
    {
        return; /* events mark transitions; telemetry goes out every call */
    }
    BSK_LinkAppData.StoreState = State;
    if (State == BSK_LINK_STORE_NEAR_FULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_WATERMARK_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder %llu%% full (WARN): files=%u/%u bytes=%llu/%llu - a pass is the time to transfer",
                          (unsigned long long)Pct, (unsigned)BSK_LinkAppData.StoreFilesNow,
                          (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                          (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                          (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
    }
    else if (State == BSK_LINK_STORE_FULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_FULL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "recorder FULL: files=%u/%u bytes=%llu/%llu - new captures refused until room is proven",
                          (unsigned)BSK_LinkAppData.StoreFilesNow, (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                          (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                          (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
    }
}

/* Delete the oldest ground-acknowledged file. A failed delete clears its acknowledged flag
 * so it is not retried. */
static void BSK_Link_StoreEvictOne(void)
{
    int At = BSK_Link_StoreOldestProven();

    if (At < 0)
    {
        return;
    }
    if (OS_remove(BskStoreIndex[At].Path) != OS_SUCCESS)
    {
        BskStoreIndex[At].Proven = 0;
        BSK_Link_CatalogWrite(); /* forget the acknowledgement for a file that failed to delete */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "recycle failed on %s: bytes stay, occupancy stands", BskStoreIndex[At].Path);
        return;
    }
    BSK_LinkAppData.StoreUsedBytes -= BskStoreIndex[At].Size;
    BSK_LinkAppData.StoreFilesNow--;
    BSK_LinkAppData.FilesEvicted++;
    BSK_LinkAppData.StoreGeneration++;
    CFE_EVS_SendEvent(BSK_LINK_STORE_EVICT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "recycled %s (%llu B): ground holds it - files=%u bytes=%llu",
                      BskStoreIndex[At].Path, (unsigned long long)BskStoreIndex[At].Size,
                      (unsigned)BSK_LinkAppData.StoreFilesNow,
                      (unsigned long long)BSK_LinkAppData.StoreUsedBytes);
    BSK_Link_StoreIndexDrop((uint32)At);
    BSK_Link_CatalogWrite();
    BSK_Link_StoreUpdateState();
    BSK_Link_EmitCamStorage(); /* store changed: rewrite the inventory */
}

/* Returns false when the store is full and no file has been acknowledged by the ground. */
static bool BSK_Link_StoreHasRoom(void)
{
    uint32 Guard = 0;

    while ((BSK_LinkAppData.StoreFilesNow >= BSK_LinkAppData.StoreCapacityFiles ||
            BSK_LinkAppData.StoreUsedBytes >= BSK_LinkAppData.StoreCapacityBytes) &&
           Guard++ < BSK_LINK_STORE_INDEX_MAX)
    {
        BSK_Link_StoreEvictOne();
    }
    return !(BSK_LinkAppData.StoreFilesNow >= BSK_LinkAppData.StoreCapacityFiles ||
             BSK_LinkAppData.StoreUsedBytes >= BSK_LinkAppData.StoreCapacityBytes);
}

/* Add a completed file to the index and update the bounds. */
static void BSK_Link_StoreLand(const char *Path, uint64 Size)
{
    os_fstat_t Stats;
    int64      When = 0;

    if (OS_stat(Path, &Stats) == OS_SUCCESS)
    {
        When = (int64)OS_FILESTAT_TIME(Stats);
    }
    BSK_LinkAppData.StoreFilesNow++;
    BSK_LinkAppData.StoreUsedBytes += Size;
    BSK_LinkAppData.StoreGeneration++;
    if (BskStoreIndexCount < BSK_LINK_STORE_INDEX_MAX)
    {
        snprintf(BskStoreIndex[BskStoreIndexCount].Path, sizeof(BskStoreIndex[BskStoreIndexCount].Path),
                 "%s", Path);
        BskStoreIndex[BskStoreIndexCount].Size   = Size;
        BskStoreIndex[BskStoreIndexCount].When   = When;
        BskStoreIndex[BskStoreIndexCount].Proven = 0;
        BskStoreIndex[BskStoreIndexCount].Seen   = 1;
        BskStoreIndexCount++;
        BSK_Link_CatalogWrite(); /* persist so the file survives a restart */
    }
    else if (!BskStoreUntrackedWarned)
    {
        /* Unreachable while the build keeps capacity_files within the index size; reported once. */
        BskStoreUntrackedWarned = 1;
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "index full at %u entries: further files occupy the store but cannot be recycled",
                          (unsigned)BSK_LINK_STORE_INDEX_MAX);
    }
    BSK_Link_StoreUpdateState();
}

/* Boot: load the catalog, then walk the directory. Known files keep their acknowledged flag,
 * unknown files join unacknowledged, and catalog lines without a file are dropped. */
static void BSK_Link_StoreSeed(void)
{
    osal_id_t   DirId;
    os_dirent_t Entry;
    os_fstat_t  Stats;
    uint32      Dropped = 0;
    uint32      Carried = 0;

    BSK_Link_CatalogLoad();

    if (OS_DirectoryOpen(&DirId, BSK_LINK_STORE_DIR) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder seeded empty: %s unreadable yet", BSK_LINK_STORE_DIR);
        return;
    }
    while (OS_DirectoryRead(DirId, &Entry) == OS_SUCCESS)
    {
        char        Path[BSK_LINK_STORE_PATH_MAX];
        const char *Name = OS_DIRENTRY_NAME(Entry);
        uint32      At;

        if (Name[0] == '\0' || Name[0] == '.')
        {
            continue; /* store internals: .part files and the catalog */
        }
        snprintf(Path, sizeof(Path), "%s/%s", BSK_LINK_STORE_DIR, Name);
        if (OS_stat(Path, &Stats) != OS_SUCCESS)
        {
            continue;
        }
        BSK_LinkAppData.StoreFilesNow++;
        BSK_LinkAppData.StoreUsedBytes += (uint64)OS_FILESTAT_SIZE(Stats);
        for (At = 0; At < BskStoreIndexCount; ++At)
        {
            if (strcmp(BskStoreIndex[At].Path, Path) == 0)
            {
                BskStoreIndex[At].Size = (uint64)OS_FILESTAT_SIZE(Stats);
                BskStoreIndex[At].When = (int64)OS_FILESTAT_TIME(Stats);
                BskStoreIndex[At].Seen = 1; /* file is present on disk */
                break;
            }
        }
        if (At == BskStoreIndexCount && BskStoreIndexCount < BSK_LINK_STORE_INDEX_MAX)
        {
            snprintf(BskStoreIndex[BskStoreIndexCount].Path, sizeof(BskStoreIndex[BskStoreIndexCount].Path),
                     "%s", Path);
            BskStoreIndex[BskStoreIndexCount].Size = (uint64)OS_FILESTAT_SIZE(Stats);
            BskStoreIndex[BskStoreIndexCount].When = (int64)OS_FILESTAT_TIME(Stats);
            BskStoreIndex[BskStoreIndexCount].Proven = 0; /* not in the catalog */
            BskStoreIndex[BskStoreIndexCount].Seen = 1;
            BskStoreIndexCount++;
        }
        else if (At == BskStoreIndexCount && !BskStoreUntrackedWarned)
        {
            BskStoreUntrackedWarned = 1;
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "seed hit the index's reach (%u entries): the rest is occupancy without an index",
                              (unsigned)BSK_LINK_STORE_INDEX_MAX);
        }
    }
    OS_DirectoryClose(DirId);

    for (uint32 At = BskStoreIndexCount; At > 0; --At)
    {
        if (!BskStoreIndex[At - 1u].Seen)
        {
            BSK_Link_StoreIndexDrop(At - 1u);
            Dropped++;
        }
    }
    for (uint32 At = 0; At < BskStoreIndexCount; ++At)
    {
        if (BskStoreIndex[At].Proven)
        {
            Carried++;
        }
    }
    if (Dropped != 0u)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog held %u paths no longer standing: dropped", (unsigned int)Dropped);
    }
    CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "recorder restored: files=%u bytes=%llu proven=%u carried",
                      (unsigned)BSK_LinkAppData.StoreFilesNow, (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                      (unsigned int)Carried);
    BSK_Link_StoreUpdateState();
    /* Publish the inventory as found at boot. */
    BSK_Link_ManifestWrite();
}

/* Find this vehicle's recorder row; without a vehicle name there is none. */
static void BSK_Link_StoreResolve(void)
{
    const char *Vehicle = getenv("ORRERY_VEHICLE");

    if (Vehicle == NULL)
    {
        Vehicle = "";
    }
    for (size_t At = 0; At < ORRERY_STORE_ROW_COUNT; ++At)
    {
        if (strcmp(OrreryStore_Rows[At].Vehicle, Vehicle) != 0 ||
            strcmp(OrreryStore_Rows[At].Payload, "cam") != 0)
        {
            continue;
        }
        if (OrreryStore_Rows[At].CapacityFiles > BSK_LINK_STORE_INDEX_MAX)
        {
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "recorder %s/cam claims %u files, the index reaches %u: unenforced",
                              Vehicle, (unsigned)OrreryStore_Rows[At].CapacityFiles,
                              (unsigned)BSK_LINK_STORE_INDEX_MAX);
            return;
        }
        BSK_LinkAppData.StoreClaimed       = 1;
        BSK_LinkAppData.StoreCapacityBytes = OrreryStore_Rows[At].CapacityBytes;
        BSK_LinkAppData.StoreCapacityFiles = OrreryStore_Rows[At].CapacityFiles;
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder %s/cam: %llu B, %u files (compiled from the flying scenario)",
                          Vehicle, (unsigned long long)BSK_LinkAppData.StoreCapacityBytes,
                          (unsigned)BSK_LinkAppData.StoreCapacityFiles);
        return;
    }
    CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "no recorder declared for vehicle '%s': the store writes unenforced", Vehicle);
}

/* CF transfer request. Only acknowledged (class 2, CF value 1) transfers are tracked;
 * an overflowing table drops the entry and the file stays unacknowledged. */
static void BSK_Link_WitnessCfCommand(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const CfTxFileCmd_t *Tx = (const CfTxFileCmd_t *)BufPtr;
    CFE_MSG_FcnCode_t    FcnCode = 0;

    if (Size != sizeof(CfTxFileCmd_t))
    {
        return; /* wrong length: ignored */
    }
    if (CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode) != CFE_SUCCESS || FcnCode != (CFE_MSG_FcnCode_t)CF_TX_FILE_CC)
    {
        return;
    }
    if (Tx->Payload.CfdpClass != 1u)
    {
        return; /* class 1 has no ground acknowledgement */
    }
    if (BskStorePendingCount == BSK_LINK_STORE_PENDING_MAX)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ACKWRN_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "ack-pending table full (NOTICE): dropped %s - its completion will prove nothing",
                          BskStorePending[0]);
        for (uint32 At = 1; At < BSK_LINK_STORE_PENDING_MAX; ++At)
        {
            memcpy(BskStorePending[At - 1u], BskStorePending[At], BSK_LINK_STORE_PATH_MAX);
        }
        BskStorePendingCount--;
    }
    snprintf(BskStorePending[BskStorePendingCount], BSK_LINK_STORE_PATH_MAX, "%s", Tx->Payload.SrcFilename);
    BskStorePendingCount++;
}

/* CF end-of-transaction. TX with NO_ERROR for a tracked path means the ground received the file. */
static void BSK_Link_WitnessEot(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const CfEotTlm_t *Eot = (const CfEotTlm_t *)BufPtr;
    uint32            Held = 0;
    bool              Acked = false;

    if (Size != sizeof(CfEotTlm_t))
    {
        return;
    }
    if (Eot->Payload.Direction != 1u || Eot->Payload.TxnStat != 0u)
    {
        return;
    }
    for (uint32 At = 0; At < BskStorePendingCount; ++At)
    {
        if (!Acked && strcmp(BskStorePending[At], Eot->Payload.SrcFile) == 0)
        {
            Acked = true; /* this entry is removed below */
        }
        else if (Held < BSK_LINK_STORE_PENDING_MAX)
        {
            if (Held != At)
            {
                memcpy(BskStorePending[Held], BskStorePending[At], BSK_LINK_STORE_PATH_MAX);
            }
            Held++;
        }
    }
    BskStorePendingCount = Held;
    if (!Acked)
    {
        return; /* not an acknowledged transfer: file stays unacknowledged */
    }
    for (uint32 At = 0; At < BskStoreIndexCount; ++At)
    {
        if (strcmp(BskStoreIndex[At].Path, Eot->Payload.SrcFile) == 0)
        {
            if (!BskStoreIndex[At].Proven)
            {
                BskStoreIndex[At].Proven = 1;
                BSK_LinkAppData.TransfersAcked++;
                BSK_Link_CatalogWrite(); /* persist the acknowledgement */
                /* Delete acknowledged files now, oldest first, and publish the updated store. */
                BSK_Link_StoreEvictOne();
                BSK_Link_EmitCamStorage();
            }
            return;
        }
    }
    /* Files the store does not track (manifest, uploads) are ignored. */
}

/* Image intake: the sim's IMG chunks become /cf/img files. Nothing is acknowledged;
 * an incomplete capture remains as a `.part` file. */
static void BSK_Link_EmitCamStorage(void)
{
    BSK_LinkAppData.CamStorageTlm.Payload.SimTimeS    = BSK_LinkAppData.LastSimTimeS;
    BSK_LinkAppData.CamStorageTlm.Payload.Frame       = BSK_LinkAppData.LastFrame;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesStored = BSK_LinkAppData.FilesStored;
    BSK_LinkAppData.CamStorageTlm.Payload.BytesStored = BSK_LinkAppData.BytesStored;
    BSK_LinkAppData.CamStorageTlm.Payload.CapacityBytes = BSK_LinkAppData.StoreCapacityBytes;
    BSK_LinkAppData.CamStorageTlm.Payload.CapacityFiles = BSK_LinkAppData.StoreCapacityFiles;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesNow      = BSK_LinkAppData.StoreFilesNow;
    BSK_LinkAppData.CamStorageTlm.Payload.UsedBytes     = BSK_LinkAppData.StoreUsedBytes;
    BSK_LinkAppData.CamStorageTlm.Payload.Generation    = BSK_LinkAppData.StoreGeneration;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesEvicted  = BSK_LinkAppData.FilesEvicted;
    BSK_LinkAppData.CamStorageTlm.Payload.CapturesLost  = BSK_LinkAppData.CapturesLost;
    BSK_LinkAppData.CamStorageTlm.Payload.TransfersAcked = BSK_LinkAppData.TransfersAcked;
    BSK_LinkAppData.CamStorageTlm.Payload.State =
        BSK_LinkAppData.StoreClaimed ? BSK_LinkAppData.StoreState : (uint8)BSK_LINK_STORE_UNCLAIMED;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader));
    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader), true) != CFE_SUCCESS)
    {
        BSK_LinkAppData.StorePublishFail++;
        if (BSK_LinkAppData.StorePublishFail == 1)
        {
            CFE_EVS_SendEvent(BSK_LINK_PUBLISH_ERR_EID, CFE_EVS_EventType_ERROR,
                              "cam storage index publish rejected");
        }
    }
}

static void BSK_Link_IngestImageChunk(const void* Data, size_t Size)
{
    BskImageChunkHeader_t Header;
    const uint8*          Slice = (const uint8*)Data;
    char                  PartPath[64];
    char                  FinalPath[64];
    int32                 OsStatus;
    size_t                SliceLen;

    BSK_LinkAppData.ImgChunkCount++;
    if (Size <= sizeof(Header) || Size - sizeof(Header) > (size_t)BSK_LINK_IMG_SLICE_MAX)
    {
        BSK_LinkAppData.ImgDropCount++;
        return;
    }
    memcpy(&Header, Data, sizeof(Header));
    SliceLen = Size - sizeof(Header);

    if (BSK_LinkAppData.RefusedActive && Header.CamId == BSK_LinkAppData.RefusedCam &&
        Header.Capture == BSK_LinkAppData.RefusedCapture)
    {
        /* Drop every remaining chunk of a refused capture. */
        BSK_LinkAppData.ImgDropCount++;
        return;
    }

    if (Header.Part == 0)
    {
        /* new capture: close any open stream but keep its .part file */
        if (OS_ObjectIdDefined(BSK_LinkAppData.StoreFd))
        {
            OS_close(BSK_LinkAppData.StoreFd);
            BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
        }
        if (BSK_LinkAppData.StoreClaimed && !BSK_Link_StoreHasRoom())
        {
            /* Store full with nothing acknowledged: refuse and count; report the first and every 100th. */
            BSK_LinkAppData.CapturesLost++;
            BSK_LinkAppData.RefusedActive   = 1;
            BSK_LinkAppData.RefusedCam      = Header.CamId;
            BSK_LinkAppData.RefusedCapture  = Header.Capture;
            BSK_LinkAppData.ImgDropCount++;
            if (BSK_LinkAppData.CapturesLost == 1 ||
                BSK_LinkAppData.CapturesLost % BSK_LINK_SENSOR_EVENT_EVERY == 0)
            {
                CFE_EVS_SendEvent(BSK_LINK_STORE_FULL_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "capture %llu/%llu refused: recorder full, nothing proven to recycle "
                                  "(lost=%llu files=%u/%u bytes=%llu/%llu)",
                                  (unsigned long long)Header.CamId, (unsigned long long)Header.Capture,
                                  (unsigned long long)BSK_LinkAppData.CapturesLost,
                                  (unsigned)BSK_LinkAppData.StoreFilesNow,
                                  (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                                  (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                                  (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
            }
            /* Publish store telemetry on every refusal so CapturesLost stays current. */
            BSK_Link_EmitCamStorage();
            return;
        }
        BSK_LinkAppData.RefusedActive = 0;
        snprintf(PartPath, sizeof(PartPath), "/cf/img/.%llu_%llu.part",
                 (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
        OsStatus = OS_OpenCreate(&BSK_LinkAppData.StoreFd, PartPath,
                                 OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE, OS_WRITE_ONLY);
        if (OsStatus != OS_SUCCESS)
        {
            BSK_LinkAppData.StoreFd     = OS_OBJECT_ID_UNDEFINED;
            BSK_LinkAppData.ImgDropCount++;
            if (BSK_LinkAppData.ImgDropCount == 1)
            {
                CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "store cannot open %s (status %d)", PartPath, (int)OsStatus);
            }
            return;
        }
        BSK_LinkAppData.StoreCam      = Header.CamId;
        BSK_LinkAppData.StoreCapture  = Header.Capture;
        BSK_LinkAppData.StoreTotal    = Header.Total;
        BSK_LinkAppData.StoreNextPart = 0;
        BSK_LinkAppData.StoreBytes    = 0;
    }
    else if (!OS_ObjectIdDefined(BSK_LinkAppData.StoreFd) ||
             Header.CamId != BSK_LinkAppData.StoreCam ||
             Header.Capture != BSK_LinkAppData.StoreCapture ||
             Header.Part != BSK_LinkAppData.StoreNextPart || Header.Total != BSK_LinkAppData.StoreTotal)
    {
        /* out of order, foreign, or inconsistent metadata: count and drop */
        BSK_LinkAppData.ImgDropCount++;
        return;
    }

    OsStatus = OS_write(BSK_LinkAppData.StoreFd, Slice + sizeof(Header), SliceLen);
    if (OsStatus != (int32)SliceLen)
    {
        OS_close(BSK_LinkAppData.StoreFd);
        BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
        BSK_LinkAppData.ImgDropCount++;
        if (BSK_LinkAppData.ImgDropCount == 1)
        {
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "store write refused (status %d, wanted %u)", (int)OsStatus,
                              (unsigned)SliceLen);
        }
        return;
    }
    BSK_LinkAppData.StoreBytes += (uint64)SliceLen;
    BSK_LinkAppData.StoreNextPart++;

    if (Header.Part + 1u < Header.Total)
    {
        return; /* mid-capture */
    }

    /* last chunk: rename the .part file to its final name */
    snprintf(PartPath, sizeof(PartPath), "/cf/img/.%llu_%llu.part",
             (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
    snprintf(FinalPath, sizeof(FinalPath), "/cf/img/frame_%llu_%llu.png",
             (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
    OS_close(BSK_LinkAppData.StoreFd);
    BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
    if (OS_mv(PartPath, FinalPath) != OS_SUCCESS)
    {
        BSK_LinkAppData.ImgDropCount++;
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "store rename failed into %s", FinalPath);
        return;
    }
    BSK_LinkAppData.FilesStored++;
    BSK_LinkAppData.BytesStored += BSK_LinkAppData.StoreBytes;
    if (BSK_LinkAppData.StoreClaimed)
    {
        BSK_Link_StoreLand(FinalPath, BSK_LinkAppData.StoreBytes);
    }
    else
    {
        /* With no recorder the files still appear in the ground inventory. */
        BSK_Link_ManifestWrite();
    }
    BSK_Link_EmitCamStorage();
    if (BSK_LinkAppData.FilesStored == 1 ||
        BSK_LinkAppData.FilesStored % BSK_LINK_SENSOR_EVENT_EVERY == 0)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "cam stored %s (%llu B) files=%llu bytes=%llu", FinalPath,
                          (unsigned long long)BSK_LinkAppData.StoreBytes,
                          (unsigned long long)BSK_LinkAppData.FilesStored,
                          (unsigned long long)BSK_LinkAppData.BytesStored);
    }
}

static void BSK_Link_DrainOneFrame(void)
{
    zmq_pollitem_t Item;
    zmq_msg_t      Topic;
    zmq_msg_t      Body;
    size_t         TopicLen;
    int            More;
    size_t         MoreLen;
    /* Sized past "SENSOR" so the NUL fits and the comparison can match. */
    char TopicText[32];

    memset(&Item, 0, sizeof(Item));
    Item.socket = BSK_LinkZmqSocket;
    Item.events = ZMQ_POLLIN;
    if (zmq_poll(&Item, 1, 0) <= 0)
    {
        return;
    }

    if (zmq_msg_init(&Topic) != 0)
    {
        return;
    }
    if (zmq_msg_recv(&Topic, BSK_LinkZmqSocket, ZMQ_DONTWAIT) <= 0)
    {
        zmq_msg_close(&Topic);
        return;
    }

    TopicLen = zmq_msg_size(&Topic);
    memset(TopicText, 0, sizeof(TopicText));
    if (TopicLen < sizeof(TopicText))
    {
        memcpy(TopicText, zmq_msg_data(&Topic), TopicLen);
    }
    zmq_msg_close(&Topic);

    /* Without RCVMORE the next read would take the next message's topic as this payload. */
    More    = 0;
    MoreLen = sizeof(More);
    if (zmq_getsockopt(BSK_LinkZmqSocket, ZMQ_RCVMORE, &More, &MoreLen) != 0 || !More)
    {
        BSK_LinkAppData.MalformedMsgCount++;
        return;
    }

    if (zmq_msg_init(&Body) != 0)
    {
        return;
    }
    if (zmq_msg_recv(&Body, BSK_LinkZmqSocket, ZMQ_DONTWAIT) <= 0)
    {
        zmq_msg_close(&Body);
        return;
    }

    /* Drain extra frames so they do not become the next message's topic. */
    for (;;)
    {
        zmq_msg_t Extra;

        More    = 0;
        MoreLen = sizeof(More);
        if (zmq_getsockopt(BSK_LinkZmqSocket, ZMQ_RCVMORE, &More, &MoreLen) != 0 || !More)
        {
            break;
        }
        if (zmq_msg_init(&Extra) != 0)
        {
            break;
        }
        if (zmq_msg_recv(&Extra, BSK_LinkZmqSocket, ZMQ_DONTWAIT) <= 0)
        {
            zmq_msg_close(&Extra);
            break;
        }
        zmq_msg_close(&Extra);
        BSK_LinkAppData.MalformedMsgCount++;
    }

    BSK_LinkAppData.MsgRecvCount++;

    if (strcmp(TopicText, BSK_LINK_EQUIPMENT_TOPIC) == 0)
    {
        /* Keep decoding while aborted for the console; the abort latches until restart. */
        if (!BSK_Link_DecodeEquipmentFrame(zmq_msg_data(&Body), zmq_msg_size(&Body)))
        {
            BSK_LinkAppData.MalformedMsgCount++;
        }
        zmq_msg_close(&Body);
        return;
    }

    if (strcmp(TopicText, BSK_LINK_SENSOR_TOPIC) == 0)
    {
        if (BSK_LinkAppData.EquipmentAbort)
        {
            /* Refuse the tick; the lockstep driver reports the stall. */
            BSK_LinkAppData.EquipmentRefusedTicks++;
            zmq_msg_close(&Body);
            return;
        }
        if (!BSK_Link_DecodeSensorFrame(zmq_msg_data(&Body), zmq_msg_size(&Body)))
        {
            BSK_LinkAppData.MalformedMsgCount++;
            zmq_msg_close(&Body);
            return;
        }

        BSK_LinkAppData.SensorMsgCount++;

        /* Set the clock before publishing so every consumer sees this frame's time (FOLLOW mode only). */
        if (BSK_LinkAppData.TimeFollowFrame)
        {
            BSK_Link_SyncMissionTime();
        }

        /* Publish the decoded frame; fcs and the downlink consume it. */
        BSK_Link_PublishSensorFrame();

        /* The equipment report is published on change only (BSK_Link_AnnounceEquipmentState). */

        /* Wake the sequencer on the same frame so ATS tags resolve against this frame's time. */
        BSK_Link_WakeSequencer();

        /* Event on the first frame, then once per N. */
        if ((BSK_LinkAppData.SensorMsgCount == 1) ||
            ((BSK_LinkAppData.SensorMsgCount % BSK_LINK_SENSOR_EVENT_EVERY) == 0))
        {
            CFE_EVS_SendEvent(BSK_LINK_SENSOR_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "basilisk sensor frame t=%.1fs frame=%llu wx=%+.5f wy=%+.5f wz=%+.5f total=%lu",
                              BSK_LinkAppData.LastSimTimeS, (unsigned long long)BSK_LinkAppData.LastFrame,
                              BSK_LinkAppData.OmegaBnB[0], BSK_LinkAppData.OmegaBnB[1], BSK_LinkAppData.OmegaBnB[2],
                              (unsigned long)BSK_LinkAppData.SensorMsgCount);
        }
    }
    else if (strcmp(TopicText, BSK_LINK_IMG_TOPIC) == 0)
    {
        /* Image chunks: counted and reported, never acknowledged. */
        BSK_Link_IngestImageChunk(zmq_msg_data(&Body), zmq_msg_size(&Body));
    }
    else
    {
        /* Observability frames: one generic consumer per row in orrery_frames.h; failures are counted. */
        const int RowIndex = BSK_Link_WorldFrameLookup(TopicText);

        if (RowIndex >= 0)
        {
            if (!BSK_Link_WorldFrame((unsigned)RowIndex, zmq_msg_data(&Body), zmq_msg_size(&Body)))
            {
                BSK_LinkAppData.MalformedMsgCount++;
            }
        }
        else
        {
            BSK_LinkAppData.TopicSkipCount++;
            if (BSK_LinkAppData.TopicSkipCount == 1)
            {
                CFE_EVS_SendEvent(BSK_LINK_TOPIC_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "link frame on unexpected topic '%s'", TopicText);
            }
        }
    }

    zmq_msg_close(&Body);
}

/* --------------------------------------------------------------------------
 */

static void BSK_Link_ResolveEndpoint(char *Buffer, const char *EnvName)
{
    const char *Env = getenv(EnvName);

    if (Env != NULL && Env[0] != '\0')
    {
        strncpy(Buffer, Env, BSK_LINK_ENDPOINT_MAX - 1);
        Buffer[BSK_LINK_ENDPOINT_MAX - 1] = '\0';
    }
    /* else: keep the compiled default */
}

static int32 BSK_Link_AppInit(void)
{
    CFE_Status_t Status;

    memset(&BSK_LinkAppData, 0, sizeof(BSK_LinkAppData));

    /* Resolve endpoints before any socket or EVS use. */
    BSK_Link_ResolveEndpoint(BSK_LinkSensorEndpoint, "ORRERY_ZMQ_SENSOR_ENDPOINT");
    BSK_Link_ResolveEndpoint(BSK_LinkCmdEndpoint, "ORRERY_ZMQ_CMD_ENDPOINT");

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    /* The clock follows the sim until the ground commands FREEZE. */
    BSK_LinkAppData.TimeFollowFrame = true;

    Status = CFE_SB_CreatePipe(&BSK_LinkAppData.CmdPipe, BSK_LINK_PIPE_DEPTH, "BSK_LINK.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed, status=%08x",
                          (unsigned int)Status);
        return Status;
    }

    /* bsk_link is fcs's only path to the sim; a failed subscribe fails init. */
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.SensorFrameTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_SENSOR_FRAME_TLM_MID), sizeof(BSK_LinkAppData.SensorFrameTlm));
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.EquipmentStateTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_EQUIPMENT_STATE_TLM_MID), sizeof(BSK_LinkAppData.EquipmentStateTlm));
    CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_CAM_STORAGE_TLM_MID), sizeof(BSK_LinkAppData.CamStorageTlm));
    /* Create the store directory (EEXIST is fine); errors surface on the first chunk. */
    BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
    OS_mkdir("/cf/img", 0);
    for (unsigned RowIndex = 0; RowIndex < BSK_LINK_FRAME_ROWS; ++RowIndex)
    {
        /* One pre-initialized message per registry row: 16 B header plus the declared container size. */
        CFE_MSG_Init(CFE_MSG_PTR(BSK_LinkAppData.WorldFrameTlm[RowIndex].TelemetryHeader),
                     CFE_SB_ValueToMsgId(BskLink_WorldFrames[RowIndex].Mid),
                     sizeof(CFE_MSG_TelemetryHeader_t) + BskLink_WorldFrames[RowIndex].Size);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TORQUE_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "torque subscribe failed, status=%08x; control egress DEAD", (unsigned int)Status);
    }
    /* A missing ack subscription stalls the sim, so it fails init. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_STEP_ACK_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "step ack subscribe failed, status=%08x; lockstep barrier DEAD", (unsigned int)Status);
    }
    /* Camera config egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_CAM_CONFIG_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "cam config subscribe failed, status=%08x; camera command surface DEAD",
                          (unsigned int)Status);
    }
    /* Burn frame egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_BURN_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "burn frame subscribe failed, status=%08x; burn egress DEAD", (unsigned int)Status);
    }
    /* Control mode egress: reported, not fatal. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_CONTROL_MODE_COMMAND_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "control-mode handover subscribe failed, status=%08x; control mode command surface DEAD",
                          (unsigned int)Status);
    }
    /* Time authority commands: reported, not fatal; the clock stays in FOLLOW. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TIME_SET_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SET subscribe failed, status=%08x; the clock stays with the frame",
                          (unsigned int)Status);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_TIME_SYNC_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "TIME SYNC subscribe failed, status=%08x; the clock stays with the frame",
                          (unsigned int)Status);
    }
    /* CF transfer request and EOT records: reported, not fatal; without them no file is deleted. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(CF_CMD_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "cf command witness subscribe failed, status=%08x; recorder cannot recycle",
                          (unsigned int)Status);
    }
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(CF_EOT_TLM_MID), BSK_LinkAppData.CmdPipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "eot witness subscribe failed, status=%08x; recorder cannot recycle",
                          (unsigned int)Status);
    }

    /* Find this vehicle's recorder row, then load the existing store. */
    BSK_Link_StoreResolve();
    BSK_Link_StoreSeed();

    /* Resolve the EDS database before accepting traffic. */
    EdsLib_Binding_Initialize();
    BSK_LinkSensorTypeId = EdsLib_DisplayDB_LookupTypeName(&ORRERY_DATABASE, BSK_LINK_SENSOR_TYPE_NAME);

    if (!EdsLib_Is_Valid(BSK_LinkSensorTypeId))
    {
        BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "EDS database has no %s; link decode disabled", BSK_LINK_SENSOR_TYPE_NAME);
    }
    else if (!EdsLib_Is_DataType(BSK_LinkSensorTypeId))
    {
        /* Resolved to something that is not a data type. */
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "%s is not an EDS data type (id=%lu); link decode disabled", BSK_LINK_SENSOR_TYPE_NAME,
                          (unsigned long)BSK_LinkSensorTypeId);
        BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;
    }

    if (EdsLib_Is_Valid(BSK_LinkSensorTypeId))
    {
        EdsLib_DataTypeDB_DerivedTypeInfo_t DerivInfo;

        if (EdsLib_DataTypeDB_GetDerivedInfo(&ORRERY_DATABASE, BSK_LinkSensorTypeId, &DerivInfo) != EDSLIB_SUCCESS)
        {
            DerivInfo.MaxSize.Bytes = 0;
        }
        BSK_LinkSensorFrameSize = DerivInfo.MaxSize.Bytes;
        BSK_LinkFrameBuffer = EdsLib_Binding_AllocManagedBuffer(DerivInfo.MaxSize.Bytes);
        if (BSK_LinkFrameBuffer == NULL)
        {
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "no memory for a %u byte sensor frame; link decode disabled",
                              (unsigned int)DerivInfo.MaxSize.Bytes);
            BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;
        }
    }

    /* Keeps a compile-time dependency on the generated BSK_LINK header. */
    if (EdsContainer_BSK_LINK_SensorFrame_DATADICTIONARY == EDS_PACKAGE_BSK_LINK_DATATYPEDB_RESERVED)
    {
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "compiled EDS schema has no SensorFrame; rebuild edslink/");
        BSK_LinkSensorTypeId = EDSLIB_ID_INVALID;
    }

    /* Resolve the EquipmentManifest schema; if absent, report once and skip the equipment check. */
    BSK_LinkEquipmentTypeId = EdsLib_DisplayDB_LookupTypeName(&ORRERY_DATABASE, BSK_LINK_EQUIPMENT_TYPE_NAME);
    if (EdsLib_Is_DataType(BSK_LinkEquipmentTypeId))
    {
        EdsLib_DataTypeDB_DerivedTypeInfo_t EquipmentInfo;

        if (EdsLib_DataTypeDB_GetDerivedInfo(&ORRERY_DATABASE, BSK_LinkEquipmentTypeId, &EquipmentInfo) == EDSLIB_SUCCESS)
        {
            BSK_LinkEquipmentFrameSize = EquipmentInfo.MaxSize.Bytes;
            BSK_LinkEquipmentBuffer    = EdsLib_Binding_AllocManagedBuffer(EquipmentInfo.MaxSize.Bytes);
        }
        if (BSK_LinkEquipmentBuffer == NULL)
        {
            BSK_LinkEquipmentTypeId = EDSLIB_ID_INVALID;
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "no memory for a %u byte equipment manifest; handshake disabled",
                              (unsigned int)BSK_LinkEquipmentFrameSize);
        }
    }
    else
    {
        BSK_LinkEquipmentTypeId = EDSLIB_ID_INVALID;
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "EDS database has no %s; equipment handshake disabled", BSK_LINK_EQUIPMENT_TYPE_NAME);
    }

    /* Resolve each registry row against the schema and disable, by name, any row whose
     * container size differs (re-run codegen/emit_frames.py). */
    for (unsigned RowIndex = 0; RowIndex < BSK_LINK_FRAME_ROWS; ++RowIndex)
    {
        const BskLink_WorldFrameDef_t     *Row       = &BskLink_WorldFrames[RowIndex];
        EdsLib_DataTypeDB_DerivedTypeInfo_t DerivInfo;

        BSK_LinkWorldTypeIds[RowIndex] = EdsLib_DisplayDB_LookupTypeName(&ORRERY_DATABASE, Row->Container);
        if (!EdsLib_Is_DataType(BSK_LinkWorldTypeIds[RowIndex]))
        {
            BSK_LinkWorldTypeIds[RowIndex] = EDSLIB_ID_INVALID;
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "EDS database has no %s; %s decode disabled", Row->Container, Row->Label);
            continue;
        }
        if (EdsLib_DataTypeDB_GetDerivedInfo(&ORRERY_DATABASE, BSK_LinkWorldTypeIds[RowIndex], &DerivInfo) !=
                EDSLIB_SUCCESS ||
            DerivInfo.MaxSize.Bytes != Row->Size)
        {
            BSK_LinkWorldTypeIds[RowIndex] = EDSLIB_ID_INVALID;
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "%s is %u bytes in schema but %u in the registry table - re-run emit_frames",
                              Row->Container, (unsigned int)DerivInfo.MaxSize.Bytes, (unsigned int)Row->Size);
            continue;
        }
        BSK_LinkWorldBuffers[RowIndex] = EdsLib_Binding_AllocManagedBuffer(DerivInfo.MaxSize.Bytes);
        if (BSK_LinkWorldBuffers[RowIndex] == NULL)
        {
            BSK_LinkWorldTypeIds[RowIndex] = EDSLIB_ID_INVALID;
            CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                              "no memory for a %u byte %s frame; decode disabled",
                              (unsigned int)DerivInfo.MaxSize.Bytes, Row->Label);
        }
    }

    CFE_ES_WaitForStartupSync(true);

    /* PUSH connects eagerly; the HWM bounds the queue if the sim never comes up. */
    if (BSK_LinkZmqContext == NULL)
    {
        BSK_LinkZmqContext = zmq_ctx_new();
    }
    if (BSK_LinkZmqContext == NULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "zmq_ctx_new failed");
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }
    BSK_LinkZmqPushSocket = zmq_socket(BSK_LinkZmqContext, ZMQ_PUSH);
    if (BSK_LinkZmqPushSocket == NULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "zmq PUSH socket failed: %s",
                          zmq_strerror(errno));
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }
    {
        int Hwm = BSK_LINK_EGRESS_HWM;
        zmq_setsockopt(BSK_LinkZmqPushSocket, ZMQ_SNDHWM, &Hwm, sizeof(Hwm));
    }
    zmq_connect(BSK_LinkZmqPushSocket, BSK_LinkCmdEndpoint);

    /* Start the reader last; it creates the SUB socket in its own task. */
    if (OS_MutSemCreate(&BSK_LinkDataMutex, "BSK_LinkData", 0) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "could not create the lock that keeps the reader and the bus apart");
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }

    BSK_LinkReaderRun = true;
    if (CFE_ES_CreateChildTask(&BSK_LinkReaderTaskID, "BSK_LinkReader", BSK_Link_ReaderTask,
                               CFE_ES_TASK_STACK_ALLOCATE, BSK_LINK_READER_STACK,
                               BSK_LINK_READER_PRIORITY, 0) != CFE_SUCCESS)
    {
        BSK_LinkReaderRun = false;
        CFE_EVS_SendEvent(BSK_LINK_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "could not start the world's reader task");
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }

    CFE_EVS_SendEvent(BSK_LINK_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "BSK_LINK initialized, basilisk feed %s -> tlm, %s <- commands, EDS decode %s",
                      BSK_LinkSensorEndpoint, BSK_LinkCmdEndpoint,
                      EdsLib_Is_Valid(BSK_LinkSensorTypeId) ? "ready" : "DISABLED");

    return CFE_SUCCESS;
}

/* --------------------------------------------------------------------------
 */

static void BSK_Link_ZmqTryConnect(void)
{
    int    ReconnectDelayMs = 250; /* ms; ZMQ_RECONNECT_IVL value, not the option id */
    int    OptionRc;

    if (BSK_LinkZmqConnected)
    {
        return;
    }

    if (BSK_LinkZmqContext == NULL)
    {
        BSK_LinkZmqContext = zmq_ctx_new();
        if (BSK_LinkZmqContext == NULL)
        {
            CFE_EVS_SendEvent(BSK_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "zmq_ctx_new failed");
            return;
        }
    }

    if (BSK_LinkZmqSocket == NULL)
    {
        BSK_LinkZmqSocket = zmq_socket(BSK_LinkZmqContext, ZMQ_SUB);
        if (BSK_LinkZmqSocket == NULL)
        {
            CFE_EVS_SendEvent(BSK_LINK_ZMQ_ERR_EID, CFE_EVS_EventType_ERROR, "zmq_socket failed: %s",
                              zmq_strerror(errno));
            return;
        }

        /* Subscribe to all topics and filter in code. */
        zmq_setsockopt(BSK_LinkZmqSocket, ZMQ_SUBSCRIBE, "", 0);
        /* Cap the reconnect interval so a late sim is picked up quickly. */
        zmq_setsockopt(BSK_LinkZmqSocket, ZMQ_RECONNECT_IVL, &ReconnectDelayMs, sizeof(ReconnectDelayMs));
    }

    OptionRc = zmq_connect(BSK_LinkZmqSocket, BSK_LinkSensorEndpoint);
    BSK_LinkAppData.ZmqConnectAttempts++;
    if (OptionRc == 0)
    {
        BSK_LinkZmqConnected = true;
        CFE_EVS_SendEvent(BSK_LINK_ZMQ_CONNECT_INF_EID, CFE_EVS_EventType_INFORMATION, "connected to basilisk feed %s",
                          BSK_LinkSensorEndpoint);
    }
}

/* --------------------------------------------------------------------------
 */

static void BSK_Link_DrainZmq(void)
{
    if (!BSK_LinkZmqConnected)
    {
        BSK_Link_ZmqTryConnect();
        if (!BSK_LinkZmqConnected)
        {
            return;
        }
    }

    if (!EdsLib_Is_Valid(BSK_LinkSensorTypeId))
    {
        return;
    }

    /* Bound the drain so the pipe is not starved. */
    for (uint32 Count = 0; Count < BSK_LINK_DRAIN_BUDGET; ++Count)
    {
        BSK_Link_DrainOneFrame();
    }
}

/* Reader task: blocks in zmq_poll until a frame arrives; the timeout bounds connect retry
 * and shutdown latency. */
static void BSK_Link_ReaderTask(void)
{
    zmq_pollitem_t Item;

    BSK_LinkReaderActive = true;
    while (BSK_LinkReaderRun)
    {
        if (BSK_LinkZmqSocket != NULL)
        {
            memset(&Item, 0, sizeof(Item));
            Item.socket = BSK_LinkZmqSocket;
            Item.events = ZMQ_POLLIN;
            (void)zmq_poll(&Item, 1, BSK_LINK_READER_WAIT_MS);
        }
        else
        {
            OS_TaskDelay(BSK_LINK_READER_WAIT_MS);
        }

        if (OS_MutSemTake(BSK_LinkDataMutex) == OS_SUCCESS)
        {
            BSK_Link_DrainZmq();
            BSK_Link_AnnounceEquipmentState();
            OS_MutSemGive(BSK_LinkDataMutex);
        }
    }
    BSK_LinkReaderActive = false;
}

/* --------------------------------------------------------------------------
 */

void BSK_LINK_AppMain(void)
{
    uint32          RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t    Status;

    Status = BSK_Link_AppInit();
    if (Status == CFE_SUCCESS)
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            /* Ground commands and fcs torque share one pipe; wait outside the lock. */
            Status = CFE_SB_ReceiveBuffer(&BufPtr, BSK_LinkAppData.CmdPipe, CFE_SB_PEND_FOREVER);
            if (Status == CFE_SUCCESS)
            {
                if (OS_MutSemTake(BSK_LinkDataMutex) != OS_SUCCESS)
                {
                    CFE_ES_WriteToSysLog("BSK_LINK exit: data lock unavailable\n");
                    RunStatus = CFE_ES_RunStatus_APP_ERROR;
                }
                else
                {
                    CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;
                    CFE_SB_MsgId_Atom_t MsgIdValue;
                    size_t          MsgSize = 0;

                    CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
                    CFE_MSG_GetSize(&BufPtr->Msg, &MsgSize);
                    MsgIdValue = CFE_SB_MsgIdToValue(MsgId);
                    if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TORQUE_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardTorque(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_STEP_ACK_TLM_MID)
                    {
                        BSK_Link_ForwardStepAck(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_CAM_CONFIG_TLM_MID)
                    {
                        BSK_Link_ForwardCamConfig(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_BURN_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardBurn(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_CONTROL_MODE_COMMAND_TLM_MID)
                    {
                        BSK_Link_ForwardControlMode(BufPtr);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TIME_SET_MID)
                    {
                        BSK_Link_HandleTimeSet(BufPtr, MsgSize);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)BSK_LINK_TIME_SYNC_MID)
                    {
                        BSK_Link_HandleTimeSync(BufPtr, MsgSize);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)CF_CMD_MID)
                    {
                        BSK_Link_WitnessCfCommand(BufPtr, MsgSize);
                    }
                    else if (MsgIdValue == (CFE_SB_MsgId_Atom_t)CF_EOT_TLM_MID)
                    {
                        BSK_Link_WitnessEot(BufPtr, MsgSize);
                    }
                    /* Other MsgIds are counted in MsgRecvCount only. */

                    OS_MutSemGive(BSK_LinkDataMutex);
                }
            }
            else
            {
                /* Stop on a pipe error rather than spin. */
                CFE_ES_WriteToSysLog("BSK_LINK exit: pipe read failed (%ld)\n", (long)Status);
                RunStatus = CFE_ES_RunStatus_APP_ERROR;
            }
        }
    }

    /* Stop the reader before reading its counters. */
    BSK_LinkReaderRun = false;
    for (uint32 Wait = 0; BSK_LinkReaderActive && Wait < BSK_LINK_READER_WAIT_MS; ++Wait)
    {
        OS_TaskDelay(1);
    }

    CFE_ES_WriteToSysLog("BSK_LINK exit: recv=%lu frames=%lu bad=%lu other_topic=%lu torque=%lu/%lu/%lu acks=%lu/%lu/%lu cam=%lu/%lu/%lu burn=%lu/%lu/%lu control mode=%lu/%lu/%lu store=%llu files/%llu B drops=%lu\n",
                         (unsigned long)BSK_LinkAppData.MsgRecvCount,
                         (unsigned long)BSK_LinkAppData.SensorMsgCount,
                         (unsigned long)BSK_LinkAppData.MalformedMsgCount,
                         (unsigned long)BSK_LinkAppData.TopicSkipCount,
                         (unsigned long)BSK_LinkAppData.TorqueRecvCount,
                         (unsigned long)BSK_LinkAppData.TorqueFwdCount,
                         (unsigned long)BSK_LinkAppData.TorqueDropCount,
                         (unsigned long)BSK_LinkAppData.AckRecvCount,
                         (unsigned long)BSK_LinkAppData.AckFwdCount,
                         (unsigned long)BSK_LinkAppData.AckDropCount,
                         (unsigned long)BSK_LinkAppData.CamRecvCount,
                         (unsigned long)BSK_LinkAppData.CamFwdCount,
                         (unsigned long)BSK_LinkAppData.CamDropCount,
                         (unsigned long)BSK_LinkAppData.BurnRecvCount,
                         (unsigned long)BSK_LinkAppData.BurnFwdCount,
                         (unsigned long)BSK_LinkAppData.BurnDropCount,
                         (unsigned long)BSK_LinkAppData.ControlModeRecvCount,
                         (unsigned long)BSK_LinkAppData.ControlModeFwdCount,
                         (unsigned long)BSK_LinkAppData.ControlModeDropCount,
                         (unsigned long long)BSK_LinkAppData.FilesStored,
                         (unsigned long long)BSK_LinkAppData.BytesStored,
                         (unsigned long)BSK_LinkAppData.ImgDropCount);

    CFE_ES_ExitApp(RunStatus);
}
