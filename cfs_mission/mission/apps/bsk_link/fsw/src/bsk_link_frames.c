/*
 * bsk_link frame decode: SensorFrame, observability rows and the equipment manifest,
 * unpacked and checked against the mission EDS schema. */

#include "bsk_link_internal.h"

#include <stdio.h> /* snprintf, for the per-slot id field names */
#include <string.h>

#include "bsk_link_events.h"
#include "edslib_binding_objects.h"
#include "edslib_displaydb.h"

/* Compiled mission EDS database, linked whole-archive and referenced only by this symbol. */
extern const EdsLib_DatabaseObject_t ORRERY_DATABASE;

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
bool BSK_Link_DecodeSensorFrame(const void *Payload, size_t Size)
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
void BSK_Link_PublishSensorFrame(void)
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
bool BSK_Link_WorldFrame(unsigned RowIndex, const void *Payload, size_t Size)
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

int BSK_Link_WorldFrameLookup(const char *Topic)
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

/**
 * Decode and check one BSK_LINK/EquipmentManifest (declared mask, registry digest, instance ids). */
bool BSK_Link_DecodeEquipmentFrame(const void *Payload, size_t Size)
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
 */

/**
 * Resolve the sensor, equipment and registry-row schemas and allocate their decode buffers. */
void BSK_Link_FrameInit(void)
{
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
}

/**
 * True when the SensorFrame schema resolved and its decode buffer exists. */
bool BSK_Link_SensorDecodeReady(void)
{
    return EdsLib_Is_Valid(BSK_LinkSensorTypeId);
}
