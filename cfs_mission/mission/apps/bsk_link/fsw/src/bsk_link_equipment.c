/*
 * bsk_link equipment check: compare the sim's declared manifest, the registry digest built
 * into this binary and the rows streaming on the bus, and publish the result. */

#include "bsk_link_internal.h"

#include <stdio.h> /* snprintf, for naming installed rows in an event line */

#include "bsk_link_events.h"

/* --------------------------------------------------------------------------
 */

/**
 * Publish the equipment state on the bus for obc_hk. */
void BSK_Link_AnnounceEquipmentState(void)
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
 * Label of the registry row that carries instance-id slot Slot. */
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

/**
 * Lowest instance id set in Mask, 1-based; 0 when none is. */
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

/**
 * Compare declared (manifest), built (registry digest) and streaming equipment. */
void BSK_Link_EvaluateEquipment(void)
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
