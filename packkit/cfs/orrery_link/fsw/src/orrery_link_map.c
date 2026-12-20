/*
 * Parser for orrery_link.map and the conversions its directives name.
 */
#include "orrery_link_map.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define OL_MAX_TOKENS 16

static const struct
{
    const char *Name;
    OL_Type_t   Type;
    size_t      Size;
} OL_Types[] = {
    {"u8", OL_U8, 1},   {"i8", OL_I8, 1},   {"u16", OL_U16, 2}, {"i16", OL_I16, 2}, {"u32", OL_U32, 4},
    {"i32", OL_I32, 4}, {"u64", OL_U64, 8}, {"i64", OL_I64, 8}, {"f32", OL_F32, 4}, {"f64", OL_F64, 8},
};

size_t OL_TypeSize(OL_Type_t Type)
{
    size_t i;

    for (i = 0; i < sizeof(OL_Types) / sizeof(OL_Types[0]); ++i)
    {
        if (OL_Types[i].Type == Type)
        {
            return OL_Types[i].Size;
        }
    }
    return 0;
}

static bool OL_ParseType(const char *Text, OL_Type_t *Type)
{
    size_t i;

    for (i = 0; i < sizeof(OL_Types) / sizeof(OL_Types[0]); ++i)
    {
        if (strcmp(OL_Types[i].Name, Text) == 0)
        {
            *Type = OL_Types[i].Type;
            return true;
        }
    }
    return false;
}

static bool OL_ParseUint(const char *Text, uint64_t Max, uint64_t *Value)
{
    char              *End = NULL;
    unsigned long long Parsed;

    if (Text[0] == '-' || Text[0] == '\0')
    {
        return false;
    }
    errno  = 0;
    Parsed = strtoull(Text, &End, 10);
    if (errno != 0 || *End != '\0' || Parsed > Max)
    {
        return false;
    }
    *Value = Parsed;
    return true;
}

static bool OL_ParseInt(const char *Text, int64_t *Value)
{
    char     *End = NULL;
    long long Parsed;

    if (Text[0] == '\0')
    {
        return false;
    }
    errno  = 0;
    Parsed = strtoll(Text, &End, 10);
    if (errno != 0 || *End != '\0')
    {
        return false;
    }
    *Value = Parsed;
    return true;
}

static bool OL_ParseReal(const char *Text, double *Value)
{
    char  *End = NULL;
    double Parsed;

    if (Text[0] == '\0')
    {
        return false;
    }
    errno  = 0;
    Parsed = strtod(Text, &End);
    if (errno != 0 || *End != '\0' || !isfinite(Parsed))
    {
        return false;
    }
    *Value = Parsed;
    return true;
}

static bool OL_ParseKind(const char *Text, bool *Cmd)
{
    if (strcmp(Text, "cmd") == 0)
    {
        *Cmd = true;
        return true;
    }
    if (strcmp(Text, "tlm") == 0)
    {
        *Cmd = false;
        return true;
    }
    return false;
}

static bool OL_ParseGroup(const char *Text, OL_Group_t *Group)
{
    static const struct
    {
        const char *Name;
        OL_Group_t  Group;
    } Groups[] = {{"wheel", OL_WHEEL}, {"thruster", OL_THRUSTER}, {"rod", OL_ROD}, {"torque", OL_TORQUE}};
    size_t i;

    for (i = 0; i < sizeof(Groups) / sizeof(Groups[0]); ++i)
    {
        if (strcmp(Groups[i].Name, Text) == 0)
        {
            *Group = Groups[i].Group;
            return true;
        }
    }
    return false;
}

/** Message IDs fit cFE's 32-bit MsgId value. */
static bool OL_ParseMid(const char *Text, uint32_t *Mid)
{
    uint64_t Value;

    if (!OL_ParseUint(Text, UINT32_MAX, &Value))
    {
        return false;
    }
    *Mid = (uint32_t)Value;
    return true;
}

static bool OL_ParseU16(const char *Text, uint16_t *Value)
{
    uint64_t Parsed;

    if (!OL_ParseUint(Text, UINT16_MAX, &Parsed))
    {
        return false;
    }
    *Value = (uint16_t)Parsed;
    return true;
}

static bool OL_Fail(char *Why, size_t WhySize, const char *Text)
{
    snprintf(Why, WhySize, "%s", Text);
    return false;
}

static uint32_t OL_GroupLimit(const OL_Map_t *Map, OL_Group_t Group)
{
    switch (Group)
    {
        case OL_WHEEL:
            return Map->Wheels;
        case OL_THRUSTER:
            return Map->Thrusters;
        case OL_ROD:
            return Map->Rods;
        default:
            return OL_TORQUE_AXES;
    }
}

/** The device lines: `device` and `dcfg` are the device host's; `din` and `dout` are read here. */
static bool OL_DeviceDirective(char **Tok, int Count, OL_Map_t *Map, char *Why, size_t WhySize)
{
    uint64_t Index;
    uint64_t Device;

    if (strcmp(Tok[0], "device") == 0)
    {
        if (Count != 9 || !OL_ParseUint(Tok[1], OL_MAX_DEVICES - 1, &Index))
        {
            return OL_Fail(Why, WhySize,
                           "device takes index (0-31), name, bus, path, address, closes, library and model");
        }
        if (Index != Map->DevCount)
        {
            return OL_Fail(Why, WhySize, "device indexes count from 0 in order");
        }
        Map->DevCount++;
        return true;
    }
    if (strcmp(Tok[0], "dcfg") == 0)
    {
        if (Count != 4 || !OL_ParseUint(Tok[1], UINT32_MAX, &Device) || Device >= Map->DevCount)
        {
            return OL_Fail(Why, WhySize, "dcfg takes a device declared above it, a key and a value");
        }
        return true;
    }
    if (strcmp(Tok[0], "din") == 0)
    {
        OL_DevIn_t *I;

        if (Map->DevInCount >= OL_MAX_DEV_INS)
        {
            return OL_Fail(Why, WhySize, "more din lines than the link app holds (256)");
        }
        I = &Map->DevIns[Map->DevInCount];
        memset(I, 0, sizeof(*I));
        if ((Count != 9 && Count != 12) || !OL_ParseUint(Tok[1], UINT32_MAX, &Index) ||
            !OL_ParseUint(Tok[2], UINT32_MAX, &Device) || strlen(Tok[4]) >= OL_TOPIC_MAX ||
            !OL_ParseU16(Tok[5], &I->SrcOff) || !OL_ParseType(Tok[6], &I->SrcType) ||
            !OL_ParseReal(Tok[7], &I->Scale) || !OL_ParseReal(Tok[8], &I->Bias))
        {
            return OL_Fail(Why, WhySize, "din takes index, device, name, topic, src offset, src type, scale and bias");
        }
        if (Count == 12)
        {
            if (!OL_ParseU16(Tok[9], &I->InstOff) || !OL_ParseType(Tok[10], &I->InstType) ||
                I->InstType == OL_F32 || I->InstType == OL_F64 || !OL_ParseInt(Tok[11], &I->Inst))
            {
                return OL_Fail(Why, WhySize, "a din line's instance takes offset, integer type and id");
            }
            I->HasInst = true;
        }
        if (Index != Map->DevInCount || Device >= Map->DevCount)
        {
            return OL_Fail(Why, WhySize, "din indexes count from 0 in order, for a device declared above");
        }
        snprintf(I->Topic, sizeof(I->Topic), "%s", Tok[4]);
        Map->DevInCount++;
        return true;
    }
    if (strcmp(Tok[0], "dout") == 0)
    {
        OL_DevOut_t *O;

        if (Map->DevOutCount >= OL_MAX_DEV_OUTS)
        {
            return OL_Fail(Why, WhySize, "more dout lines than the link app holds (64)");
        }
        O = &Map->DevOuts[Map->DevOutCount];
        if (Count != 8 || !OL_ParseUint(Tok[1], UINT32_MAX, &Index) || !OL_ParseUint(Tok[2], UINT32_MAX, &Device) ||
            !OL_ParseGroup(Tok[4], &O->Group) || !OL_ParseU16(Tok[5], &O->Slot) || !OL_ParseReal(Tok[6], &O->Scale) ||
            !OL_ParseReal(Tok[7], &O->Bias))
        {
            return OL_Fail(Why, WhySize, "dout takes index, device, name, group, slot, scale and bias");
        }
        if (Index != Map->DevOutCount || Device >= Map->DevCount)
        {
            return OL_Fail(Why, WhySize, "dout indexes count from 0 in order, for a device declared above");
        }
        if (O->Slot >= OL_GroupLimit(Map, O->Group))
        {
            return OL_Fail(Why, WhySize, "dout names a slot past the counts line");
        }
        Map->DevOutCount++;
        return true;
    }
    return OL_Fail(Why, WhySize, "unknown directive");
}

static bool OL_Directive(char **Tok, int Count, OL_Map_t *Map, bool *HaveCounts, char *Why, size_t WhySize)
{
    if (strcmp(Tok[0], "counts") == 0)
    {
        uint64_t W, T, R;

        if (Count != 4 || !OL_ParseUint(Tok[1], OL_MAX_WHEELS, &W) || !OL_ParseUint(Tok[2], OL_MAX_THRUSTERS, &T) ||
            !OL_ParseUint(Tok[3], OL_MAX_RODS, &R))
        {
            return OL_Fail(Why, WhySize, "counts takes wheels (0-8), thrusters (0-16) and rods (0-8)");
        }
        if (*HaveCounts || Map->OutCount != 0 || Map->DevOutCount != 0)
        {
            return OL_Fail(Why, WhySize, "counts comes once, before any out or dout line");
        }
        Map->Wheels    = (uint32_t)W;
        Map->Thrusters = (uint32_t)T;
        Map->Rods      = (uint32_t)R;
        *HaveCounts    = true;
        return true;
    }
    if (strcmp(Tok[0], "end") == 0)
    {
        if (Count != 2 || !OL_ParseMid(Tok[1], &Map->EndMid))
        {
            return OL_Fail(Why, WhySize, "end takes one message id");
        }
        if (Map->HaveEnd)
        {
            return OL_Fail(Why, WhySize, "a second end line");
        }
        Map->HaveEnd = true;
        return true;
    }
    if (strcmp(Tok[0], "wake") == 0)
    {
        OL_Wake_t *W;
        uint64_t   Every, Offset;

        if (Map->WakeCount >= OL_MAX_WAKES)
        {
            return OL_Fail(Why, WhySize, "more wake lines than the link app holds (32)");
        }
        W = &Map->Wakes[Map->WakeCount];
        if (Count != 6 || !OL_ParseMid(Tok[1], &W->Mid) || !OL_ParseKind(Tok[2], &W->Cmd) ||
            !OL_ParseU16(Tok[3], &W->Code) || !OL_ParseUint(Tok[4], UINT32_MAX, &Every) || Every == 0 ||
            !OL_ParseUint(Tok[5], UINT32_MAX, &Offset))
        {
            return OL_Fail(Why, WhySize, "wake takes mid, tlm|cmd, code, every (1 or more) and offset");
        }
        W->Every  = (uint32_t)Every;
        W->Offset = (uint32_t)Offset;
        Map->WakeCount++;
        return true;
    }
    if (strcmp(Tok[0], "msg") == 0)
    {
        OL_Msg_t *M;
        uint64_t  Index;

        if (Map->MsgCount >= OL_MAX_MSGS)
        {
            return OL_Fail(Why, WhySize, "more msg lines than the link app holds (32)");
        }
        M = &Map->Msgs[Map->MsgCount];
        if (Count != 6 || !OL_ParseUint(Tok[1], OL_MAX_MSGS, &Index) || !OL_ParseMid(Tok[2], &M->Mid) ||
            !OL_ParseKind(Tok[3], &M->Cmd) || !OL_ParseU16(Tok[4], &M->Size) || !OL_ParseU16(Tok[5], &M->Code))
        {
            return OL_Fail(Why, WhySize, "msg takes index, mid, tlm|cmd, size and code");
        }
        if (Index != Map->MsgCount)
        {
            return OL_Fail(Why, WhySize, "msg indexes count from 0 in order");
        }
        if (M->Size > OL_MAX_PAYLOAD)
        {
            return OL_Fail(Why, WhySize, "msg size exceeds the 1024 payload bytes the link app holds");
        }
        Map->MsgCount++;
        return true;
    }
    if (strcmp(Tok[0], "in") == 0)
    {
        OL_In_t *I;
        uint64_t Index;

        if (Map->InCount >= OL_MAX_INS)
        {
            return OL_Fail(Why, WhySize, "more in lines than the link app holds (512)");
        }
        I = &Map->Ins[Map->InCount];
        memset(I, 0, sizeof(*I));
        if ((Count != 9 && Count != 12) || !OL_ParseUint(Tok[1], OL_MAX_MSGS, &Index) ||
            strlen(Tok[2]) >= OL_TOPIC_MAX || !OL_ParseU16(Tok[3], &I->SrcOff) || !OL_ParseType(Tok[4], &I->SrcType) ||
            !OL_ParseU16(Tok[5], &I->DstOff) || !OL_ParseType(Tok[6], &I->DstType) ||
            !OL_ParseReal(Tok[7], &I->Scale) || !OL_ParseReal(Tok[8], &I->Bias))
        {
            return OL_Fail(Why, WhySize,
                           "in takes index, topic, src offset, src type, dst offset, dst type, scale and bias");
        }
        if (Count == 12)
        {
            if (!OL_ParseU16(Tok[9], &I->InstOff) || !OL_ParseType(Tok[10], &I->InstType) ||
                I->InstType == OL_F32 || I->InstType == OL_F64 || !OL_ParseInt(Tok[11], &I->Inst))
            {
                return OL_Fail(Why, WhySize, "an in line's instance takes offset, integer type and id");
            }
            I->HasInst = true;
        }
        if (Index >= Map->MsgCount)
        {
            return OL_Fail(Why, WhySize, "in names a msg not declared above it");
        }
        I->Msg = (uint16_t)Index;
        if ((size_t)I->DstOff + OL_TypeSize(I->DstType) > Map->Msgs[Index].Size)
        {
            return OL_Fail(Why, WhySize, "in writes past the end of its msg");
        }
        snprintf(I->Topic, sizeof(I->Topic), "%s", Tok[2]);
        Map->InCount++;
        return true;
    }
    if (strcmp(Tok[0], "out") == 0)
    {
        OL_Out_t *O;

        if (Map->OutCount >= OL_MAX_OUTS)
        {
            return OL_Fail(Why, WhySize, "more out lines than the link app holds (128)");
        }
        O = &Map->Outs[Map->OutCount];
        if (Count != 8 || !OL_ParseMid(Tok[1], &O->Mid) || !OL_ParseU16(Tok[2], &O->SrcOff) ||
            !OL_ParseType(Tok[3], &O->SrcType) || !OL_ParseGroup(Tok[4], &O->Group) ||
            !OL_ParseU16(Tok[5], &O->Slot) || !OL_ParseReal(Tok[6], &O->Scale) || !OL_ParseReal(Tok[7], &O->Bias))
        {
            return OL_Fail(Why, WhySize, "out takes mid, src offset, src type, group, slot, scale and bias");
        }
        if (O->Slot >= OL_GroupLimit(Map, O->Group))
        {
            return OL_Fail(Why, WhySize, "out names a slot past the counts line");
        }
        Map->OutCount++;
        return true;
    }
    return OL_DeviceDirective(Tok, Count, Map, Why, WhySize);
}

bool OL_MapParse(char *Text, OL_Map_t *Map, uint32_t *BadLine, char *Why, size_t WhySize)
{
    char    *Save = NULL;
    char    *Line;
    uint32_t LineNo     = 0;
    uint32_t LastLine   = 1;
    bool     HaveHeader = false;
    bool     HaveCounts = false;

    memset(Map, 0, sizeof(*Map));
    *BadLine = 0;
    Why[0]   = '\0';

    /* strtok_r skips empty lines, so count lines by hand. */
    Line = Text;
    while (Line != NULL)
    {
        char *Next = strchr(Line, '\n');
        char *Hash;
        char *Tok[OL_MAX_TOKENS];
        int   Count = 0;
        char *Word;

        if (Next != NULL)
        {
            *Next++ = '\0';
        }
        LineNo++;
        Hash = strchr(Line, '#');
        if (Hash != NULL)
        {
            *Hash = '\0';
        }
        for (Word = strtok_r(Line, " \t\r", &Save); Word != NULL; Word = strtok_r(NULL, " \t\r", &Save))
        {
            if (Count == OL_MAX_TOKENS)
            {
                *BadLine = LineNo;
                return OL_Fail(Why, WhySize, "too many fields");
            }
            Tok[Count++] = Word;
        }
        Line = Next;
        if (Count == 0)
        {
            continue;
        }
        LastLine = LineNo;
        if (!HaveHeader)
        {
            uint64_t Version;

            if (Count != 2 || strcmp(Tok[0], "orrery-link-map") != 0 || !OL_ParseUint(Tok[1], 1000, &Version))
            {
                *BadLine = LineNo;
                return OL_Fail(Why, WhySize, "the first line is 'orrery-link-map <version>'");
            }
            if (Version != OL_MAP_VERSION)
            {
                *BadLine = LineNo;
                snprintf(Why, WhySize, "map version %u; this link app reads %d", (unsigned)Version, OL_MAP_VERSION);
                return false;
            }
            HaveHeader = true;
            continue;
        }
        if (!OL_Directive(Tok, Count, Map, &HaveCounts, Why, WhySize))
        {
            *BadLine = LineNo;
            return false;
        }
    }
    if (!HaveHeader)
    {
        *BadLine = LastLine;
        return OL_Fail(Why, WhySize, "an empty map");
    }
    if (!Map->HaveEnd)
    {
        *BadLine = LastLine;
        return OL_Fail(Why, WhySize, "no end line: nothing would end a step");
    }
    return true;
}

static uint64_t OL_LoadLe(const uint8_t *Src, size_t Size)
{
    uint64_t Value = 0;
    size_t   i;

    for (i = 0; i < Size; ++i)
    {
        Value |= (uint64_t)Src[i] << (8 * i);
    }
    return Value;
}

static double OL_FromBits(uint64_t Bits, OL_Type_t Type)
{
    switch (Type)
    {
        case OL_U8:
            return (double)(uint8_t)Bits;
        case OL_I8:
            return (double)(int8_t)(uint8_t)Bits;
        case OL_U16:
            return (double)(uint16_t)Bits;
        case OL_I16:
            return (double)(int16_t)(uint16_t)Bits;
        case OL_U32:
            return (double)(uint32_t)Bits;
        case OL_I32:
            return (double)(int32_t)(uint32_t)Bits;
        case OL_U64:
            return (double)Bits;
        case OL_I64:
            return (double)(int64_t)Bits;
        case OL_F32:
        {
            uint32_t Narrow = (uint32_t)Bits;
            float    F;

            memcpy(&F, &Narrow, sizeof(F));
            return (double)F;
        }
        case OL_F64:
        default:
        {
            double D;

            memcpy(&D, &Bits, sizeof(D));
            return D;
        }
    }
}

double OL_ReadLe(const uint8_t *Src, OL_Type_t Type)
{
    return OL_FromBits(OL_LoadLe(Src, OL_TypeSize(Type)), Type);
}

int64_t OL_ReadLeInt(const uint8_t *Src, OL_Type_t Type)
{
    uint64_t Bits = OL_LoadLe(Src, OL_TypeSize(Type));

    switch (Type)
    {
        case OL_I8:
            return (int8_t)(uint8_t)Bits;
        case OL_I16:
            return (int16_t)(uint16_t)Bits;
        case OL_I32:
            return (int32_t)(uint32_t)Bits;
        default:
            return (int64_t)Bits;
    }
}

double OL_ReadNative(const uint8_t *Src, OL_Type_t Type)
{
    switch (Type)
    {
        case OL_U8:
            return (double)*Src;
        case OL_I8:
            return (double)(int8_t)*Src;
        case OL_U16:
        {
            uint16_t V;
            memcpy(&V, Src, sizeof(V));
            return (double)V;
        }
        case OL_I16:
        {
            int16_t V;
            memcpy(&V, Src, sizeof(V));
            return (double)V;
        }
        case OL_U32:
        {
            uint32_t V;
            memcpy(&V, Src, sizeof(V));
            return (double)V;
        }
        case OL_I32:
        {
            int32_t V;
            memcpy(&V, Src, sizeof(V));
            return (double)V;
        }
        case OL_U64:
        {
            uint64_t V;
            memcpy(&V, Src, sizeof(V));
            return (double)V;
        }
        case OL_I64:
        {
            int64_t V;
            memcpy(&V, Src, sizeof(V));
            return (double)V;
        }
        case OL_F32:
        {
            float V;
            memcpy(&V, Src, sizeof(V));
            return (double)V;
        }
        case OL_F64:
        default:
        {
            double V;
            memcpy(&V, Src, sizeof(V));
            return V;
        }
    }
}

/** Round to the nearest integer within [Lo, Hi]; NaN reads as zero. */
static double OL_Clamp(double Value, double Lo, double Hi)
{
    if (isnan(Value))
    {
        return 0.0;
    }
    Value = nearbyint(Value);
    if (Value < Lo)
    {
        return Lo;
    }
    if (Value > Hi)
    {
        return Hi;
    }
    return Value;
}

void OL_WriteNative(uint8_t *Dst, OL_Type_t Type, double Value)
{
    switch (Type)
    {
        case OL_U8:
        {
            uint8_t V = (uint8_t)OL_Clamp(Value, 0.0, (double)UINT8_MAX);
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_I8:
        {
            int8_t V = (int8_t)OL_Clamp(Value, (double)INT8_MIN, (double)INT8_MAX);
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_U16:
        {
            uint16_t V = (uint16_t)OL_Clamp(Value, 0.0, (double)UINT16_MAX);
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_I16:
        {
            int16_t V = (int16_t)OL_Clamp(Value, (double)INT16_MIN, (double)INT16_MAX);
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_U32:
        {
            uint32_t V = (uint32_t)OL_Clamp(Value, 0.0, (double)UINT32_MAX);
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_I32:
        {
            int32_t V = (int32_t)OL_Clamp(Value, (double)INT32_MIN, (double)INT32_MAX);
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_U64:
        {
            /* 2^64 is the first double past UINT64_MAX. */
            double   C = OL_Clamp(Value, 0.0, 18446744073709549568.0);
            uint64_t V = (uint64_t)C;
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_I64:
        {
            double  C = OL_Clamp(Value, (double)INT64_MIN, 9223372036854774784.0);
            int64_t V = (int64_t)C;
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_F32:
        {
            float V = (float)Value;
            memcpy(Dst, &V, sizeof(V));
            break;
        }
        case OL_F64:
        default:
            memcpy(Dst, &Value, sizeof(Value));
            break;
    }
}
