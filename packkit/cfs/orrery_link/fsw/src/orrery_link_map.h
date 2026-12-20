/*
 * The compiled link map (docs/pack-mapping.md) and the value conversions it names.
 * Plain C with no cFE types, so the parser builds and tests on a host.
 */
#ifndef ORRERY_LINK_MAP_H
#define ORRERY_LINK_MAP_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define OL_MAP_VERSION   1
#define OL_MAX_MSGS      32
#define OL_MAX_INS       512
#define OL_MAX_OUTS      128
#define OL_MAX_WAKES     32
#define OL_MAX_PAYLOAD   1024
#define OL_TOPIC_MAX     32
#define OL_MAX_WHEELS    8
#define OL_MAX_THRUSTERS 16
#define OL_MAX_RODS      8
#define OL_TORQUE_AXES   3
#define OL_WHY_MAX       96
#define OL_MAX_DEVICES   32
#define OL_MAX_DEV_INS   256
#define OL_MAX_DEV_OUTS  64

typedef enum
{
    OL_U8,
    OL_I8,
    OL_U16,
    OL_I16,
    OL_U32,
    OL_I32,
    OL_U64,
    OL_I64,
    OL_F32,
    OL_F64
} OL_Type_t;

typedef enum
{
    OL_WHEEL,
    OL_THRUSTER,
    OL_ROD,
    OL_TORQUE
} OL_Group_t;

/** A message sent on the bus each due step to wake the pack's apps. */
typedef struct
{
    uint32_t Mid;
    bool     Cmd;
    uint16_t Code;
    uint32_t Every;
    uint32_t Offset;
} OL_Wake_t;

/** An ingress message: a pack message the link app builds from world frames. */
typedef struct
{
    uint32_t Mid;
    bool     Cmd;
    uint16_t Size;
    uint16_t Code;
} OL_Msg_t;

/** One world value copied into an ingress message. */
typedef struct
{
    uint16_t  Msg;
    char      Topic[OL_TOPIC_MAX];
    uint16_t  SrcOff;
    OL_Type_t SrcType;
    uint16_t  DstOff;
    OL_Type_t DstType;
    double    Scale;
    double    Bias;
    bool      HasInst;
    uint16_t  InstOff;
    OL_Type_t InstType;
    int64_t   Inst;
} OL_In_t;

/** One pack message value copied into a commanded actuator slot. */
typedef struct
{
    uint32_t   Mid;
    uint16_t   SrcOff;
    OL_Type_t  SrcType;
    OL_Group_t Group;
    uint16_t   Slot;
    double     Scale;
    double     Bias;
} OL_Out_t;

/** One world value a device model reads (docs/pack-devices.md). */
typedef struct
{
    char      Topic[OL_TOPIC_MAX];
    uint16_t  SrcOff;
    OL_Type_t SrcType;
    double    Scale;
    double    Bias;
    bool      HasInst;
    uint16_t  InstOff;
    OL_Type_t InstType;
    int64_t   Inst;
} OL_DevIn_t;

/** One device model output and the commanded slot it fills. */
typedef struct
{
    OL_Group_t Group;
    uint16_t   Slot;
    double     Scale;
    double     Bias;
} OL_DevOut_t;

typedef struct
{
    uint32_t  Wheels;
    uint32_t  Thrusters;
    uint32_t  Rods;
    bool      HaveEnd;
    uint32_t  EndMid;
    uint32_t  WakeCount;
    OL_Wake_t Wakes[OL_MAX_WAKES];
    uint32_t  MsgCount;
    OL_Msg_t  Msgs[OL_MAX_MSGS];
    uint32_t  InCount;
    OL_In_t   Ins[OL_MAX_INS];
    uint32_t  OutCount;
    OL_Out_t  Outs[OL_MAX_OUTS];

    /* Devices: the device host reads their placement; the link app their inputs and outputs. */
    uint32_t    DevCount;
    uint32_t    DevInCount;
    OL_DevIn_t  DevIns[OL_MAX_DEV_INS];
    uint32_t    DevOutCount;
    OL_DevOut_t DevOuts[OL_MAX_DEV_OUTS];
} OL_Map_t;

/** Width of a value type in bytes. */
size_t OL_TypeSize(OL_Type_t Type);

/**
 * Parse map text (modified in place) into Map. Returns false with the 1-based line and a
 * reason on the first error; a map without its header or `end` line is an error.
 */
bool OL_MapParse(char *Text, OL_Map_t *Map, uint32_t *BadLine, char *Why, size_t WhySize);

/** Read a little-endian value; the world sends every frame little-endian. */
double OL_ReadLe(const uint8_t *Src, OL_Type_t Type);

/** Read a value in this computer's byte order. */
double OL_ReadNative(const uint8_t *Src, OL_Type_t Type);

/** Write a value in this computer's byte order; integers round and saturate. */
void OL_WriteNative(uint8_t *Dst, OL_Type_t Type, double Value);

/** Read an integer field exactly (instance ids), little-endian. */
int64_t OL_ReadLeInt(const uint8_t *Src, OL_Type_t Type);

#endif /* ORRERY_LINK_MAP_H */
