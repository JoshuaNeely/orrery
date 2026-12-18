/*
 * gs_tcp: ground station TCP gateway (COSMOS <-> software bus).
 *
 * Subscribes to every MsgId in the EDS-generated table (rs_mid_table.h),
 * streams complete CCSDS packets out over TCP as they hit the bus, and injects
 * complete CCSDS command packets from the ground onto the SB. New messages
 * reach COSMOS by regenerating the table, not by editing this app.
 *
 * A plain radio interface: uplink and downlink are separate ports, reached by
 * the ground link emulator, which decides what crosses the space link. Bytes
 * received on the downlink port are counted and discarded. Framing is plain
 * CCSDS, using the primary header length field. The only payload read is the
 * uplink command-count prefix. After each read, an uplink client receives a
 * 4-byte big-endian receipt: the whole frames read on its connection so far,
 * each already on the bus or refused.
 */

#include "gs_tcp_app.h"

#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "cfe.h"
#include "gs_tcp_events.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
#include "orrery_port.h"
#include "orrery_critical_tbl.h"
#include "cfe_time.h"

GS_TCP_AppData_t GS_TCP_AppData;

/* scratch copy of one injected command (never bigger than the SB max) */
static union
{
    CFE_SB_Buffer_t Buf;
    uint8           Bytes[CFE_MISSION_SB_MAX_SB_MSG_SIZE];
} GS_TCP_TxScratch;

/* -------------------------------------------------------------------------- */

/**
 * Queue one whole telemetry row for one downlink client.
 */
static void GS_TCP_TxEnqueue(GS_TCP_Client_t *Client, const uint8 *Packet, size_t Len)
{
    uint16 Next = (uint16)((Client->TxTail + 1) % GS_TCP_TX_SLOTS);
    uint16 Depth;

    if (Len == 0 || Len > sizeof(((GS_TCP_TxSlot_t *)0)->Data))
    {
        return;
    }
    if (Next == Client->TxHead)
    {
        /* Backlog full: drop the whole row and report once. */
        Client->TxQueueDrops++;
        if (Client->TxQueueDrops == 1)
        {
            CFE_EVS_SendEvent(GS_TCP_TX_STALL_ERR_EID, CFE_EVS_EventType_ERROR,
                              "downlink backlog full at %u rows (peak %u): shedding whole "
                              "rows, reader is behind",
                              (unsigned int)GS_TCP_TX_SLOTS, (unsigned int)Client->TxQueueHigh);
        }
        return;
    }
    memcpy(Client->TxQ[Client->TxTail].Data, Packet, Len);
    Client->TxQ[Client->TxTail].Len  = (uint16)Len;
    Client->TxQ[Client->TxTail].Sent = 0;
    Client->TxTail                   = Next;

    Depth = (uint16)((Client->TxTail + GS_TCP_TX_SLOTS - Client->TxHead) % GS_TCP_TX_SLOTS);
    if (Depth > Client->TxQueueHigh)
    {
        Client->TxQueueHigh = Depth;
    }
}

/**
 * Write this client's backlog until the socket blocks; partial rows resume at their offset.
 */
static void GS_TCP_TxDrain(GS_TCP_Client_t *Client)
{
    while (Client->TxHead != Client->TxTail)
    {
        GS_TCP_TxSlot_t *Slot   = &Client->TxQ[Client->TxHead];
        size_t           Remain = (size_t)(Slot->Len - Slot->Sent);
        ssize_t          Sent   = send(Client->Fd, Slot->Data + Slot->Sent, Remain, MSG_NOSIGNAL);

        if (Sent > 0)
        {
            Slot->Sent += (uint16)Sent;
            if ((size_t)Slot->Sent >= Slot->Len)
            {
                Client->TxPackets++;
                Slot->Len  = 0;
                Slot->Sent = 0;
                Client->TxHead = (uint16)((Client->TxHead + 1) % GS_TCP_TX_SLOTS);
            }
            continue;
        }
        if (Sent < 0 && errno == EINTR)
        {
            continue;
        }
        if (Sent < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
        {
            return; /* resume on the next pass */
        }
        /* Hard error: discard the backlog; ServiceTcp closes the socket. */
        Client->TxHead = 0;
        Client->TxTail = 0;
        return;
    }
}

/** Abandon everything queued for one client (peer closed). */
static void GS_TCP_TxClear(GS_TCP_Client_t *Client)
{
    Client->TxHead = 0;
    Client->TxTail = 0;
}

/* -------------------------------------------------------------------------- */

/** Refuse a MsgId or rate out of range, and a MsgId with two rules. */
static int32 GS_TCP_ValidateFilter(void *TblPtr)
{
    const GS_TCP_FilterTbl_t *Tbl = (const GS_TCP_FilterTbl_t *)TblPtr;

    for (uint32 Rule = 0; Rule < GS_TCP_FILTER_SLOTS; ++Rule)
    {
        if (Tbl->MsgId[Rule] > GS_TCP_FILTER_MSGID_MAX || Tbl->Every[Rule] > GS_TCP_FILTER_EVERY_MAX)
        {
            CFE_EVS_SendEvent(GS_TCP_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "Filter refused: rule %lu MsgId 0x%lX or Every %lu out of range", (unsigned long)Rule,
                              (unsigned long)Tbl->MsgId[Rule], (unsigned long)Tbl->Every[Rule]);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
        for (uint32 Other = 0; Other < Rule && Tbl->MsgId[Rule] != 0; ++Other)
        {
            if (Tbl->MsgId[Other] == Tbl->MsgId[Rule])
            {
                CFE_EVS_SendEvent(GS_TCP_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                                  "Filter refused: MsgId 0x%04lX has rules %lu and %lu",
                                  (unsigned long)Tbl->MsgId[Rule], (unsigned long)Other, (unsigned long)Rule);
                return CFE_STATUS_VALIDATION_FAILURE;
            }
        }
    }
    return CFE_SUCCESS;
}

/** Serve table services; a newly committed GS_TCP.Filter applies from the next packet. Returns true on an update. */
static bool GS_TCP_ManageFilter(bool Boot)
{
    void          *TblPtr  = NULL;
    bool           Updated = false;
    CFE_Status_t   Status;
    CFE_TBL_Info_t Info;
    uint32         Rules = 0;

    if (!GS_TCP_AppData.FilterLoaded)
    {
        return false;
    }
    CFE_TBL_Manage(GS_TCP_AppData.FilterHandle);
    Status = CFE_TBL_GetAddress(&TblPtr, GS_TCP_AppData.FilterHandle);
    if (Status == CFE_TBL_INFO_UPDATED || (Boot && Status == CFE_SUCCESS))
    {
        memcpy(&GS_TCP_AppData.Filter, TblPtr, sizeof(GS_TCP_AppData.Filter));
        memset(GS_TCP_AppData.FilterSeen, 0, sizeof(GS_TCP_AppData.FilterSeen));
        GS_TCP_AppData.FilterUpdates++;
        Updated = true;
        if (CFE_TBL_GetInfo(&Info, "GS_TCP." GS_TCP_FILTER_TBL_NAME) == CFE_SUCCESS)
        {
            GS_TCP_AppData.FilterCrc = Info.Crc;
        }
        for (uint32 Rule = 0; Rule < GS_TCP_FILTER_SLOTS; ++Rule)
        {
            Rules += GS_TCP_AppData.Filter.MsgId[Rule] != 0;
        }
        CFE_EVS_SendEvent(GS_TCP_TBL_UPDATE_EID, CFE_EVS_EventType_INFORMATION,
                          "Filter in force: %lu packet rules", (unsigned long)Rules);
    }
    else if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_TBL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "Filter address unavailable: 0x%08X; the last good copy runs", (unsigned int)Status);
    }
    if (TblPtr != NULL)
    {
        CFE_TBL_ReleaseAddress(GS_TCP_AppData.FilterHandle);
    }
    return Updated;
}

/** Whether GS_TCP.Filter lets this packet down: one in Every for a ruled MsgId, all others. */
static bool GS_TCP_FilterPass(const CFE_MSG_Message_t *Msg)
{
    CFE_SB_MsgId_t Id;
    uint32         Value;

    CFE_MSG_GetMsgId(Msg, &Id);
    Value = CFE_SB_MsgIdToValue(Id);
    for (uint32 Rule = 0; Rule < GS_TCP_FILTER_SLOTS; ++Rule)
    {
        if (GS_TCP_AppData.Filter.MsgId[Rule] != Value)
        {
            continue;
        }
        uint32 Every = GS_TCP_AppData.Filter.Every[Rule];
        bool   Pass  = Every != 0 && GS_TCP_AppData.FilterSeen[Rule] % Every == 0;

        GS_TCP_AppData.FilterSeen[Rule]++;
        GS_TCP_AppData.Filtered += !Pass;
        return Pass;
    }
    return true;
}

/* -------------------------------------------------------------------------- */

static void GS_TCP_Broadcast(const uint8 *Packet, size_t Len)
{
    bool   HadPeer = false;
    size_t Slot;

    for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
    {
        GS_TCP_Client_t *Client = &GS_TCP_AppData.TlmClients[Slot];
        if (Client->Fd >= 0)
        {
            HadPeer = true;
            GS_TCP_TxEnqueue(Client, Packet, Len);
            GS_TCP_TxDrain(Client);
        }
    }

    if (!HadPeer)
    {
        GS_TCP_AppData.DropNoClientCount++;
        if (GS_TCP_AppData.DropNoClientCount == 1)
        {
            CFE_EVS_SendEvent(GS_TCP_NO_CLIENT_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "telemetry pending but no downlink client connected");
        }
    }
}

/* -------------------------------------------------------------------------- */

static void GS_TCP_InjectCommand(GS_TCP_Client_t *Client, const uint8 *Packet, size_t Len)
{
    CFE_Status_t Status;

    memcpy(GS_TCP_TxScratch.Bytes, Packet, Len);
    Status = CFE_SB_TransmitMsg(&GS_TCP_TxScratch.Buf.Msg, true);
    if (Status == CFE_SUCCESS)
    {
        Client->RxPackets++;
        GS_TCP_AppData.RxTotalCount++;
    }
    else
    {
        Client->RxBadCount++;
        GS_TCP_AppData.RxBadTotal++;
        CFE_EVS_SendEvent(GS_TCP_CMD_INJECT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "command inject failed, status=%08X msgid=%04X len=%u",
                          (unsigned int)Status,
                          (unsigned int)((Packet[0] << 8) | Packet[1]), (unsigned int)Len);
    }
}

/* CCSDS length field: octets in the packet AFTER the primary header. */
static size_t GS_TCP_PacketLength(const uint8 *Header)
{
    return (((size_t)Header[4] << 8) | (size_t)Header[5]) + GS_TCP_PRIMARY_HDR + 1;
}

/* -------------------------------------------------------------------------- */

/**
 * Close one client and free its slot; \p Role names uplink or downlink in the event.
 */
static void GS_TCP_CloseClient(GS_TCP_Client_t *Client, const char *Role, const char *Why,
                               uint32 *PoolCount)
{
    CFE_EVS_SendEvent(GS_TCP_CLIENT_DISCONNECT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "%s client closed (%s, rx=%lu)", Role, Why, (unsigned long)Client->RxPackets);
    close(Client->Fd);
    Client->Fd      = -1;
    Client->Backlog = 0;
    GS_TCP_TxClear(Client);
    (*PoolCount)--;
}

/* -------------------------------------------------------------------------- */

/**
 * Discard and count bytes received on a downlink client; the connection stays open.
 */
static void GS_TCP_ServiceDownlinkRx(GS_TCP_Client_t *Client)
{
    uint8   Chunk[GS_TCP_RX_CHUNK];
    ssize_t Got = recv(Client->Fd, Chunk, sizeof(Chunk), 0);

    if (Got > 0)
    {
        GS_TCP_AppData.StrayDownlinkRxBytes += (uint32)Got;
        if (GS_TCP_AppData.StrayDownlinkRxBytes == (uint32)Got)
        {
            CFE_EVS_SendEvent(GS_TCP_STRAY_RX_ERR_EID, CFE_EVS_EventType_ERROR,
                              "command bytes on the downlink port :%u are ignored; uplink is :%u",
                              (unsigned int)GS_TCP_AppData.TlmPort, (unsigned int)GS_TCP_AppData.CmdPort);
        }
        return;
    }
    if (Got == 0)
    {
        GS_TCP_CloseClient(Client, "downlink", "peer closed", &GS_TCP_AppData.TlmClientCount);
    }
    else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)
    {
        GS_TCP_CloseClient(Client, "downlink", strerror(errno), &GS_TCP_AppData.TlmClientCount);
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Return true if the no-count refusal event already named this msgid this boot, else record it.
 */
static bool GS_TCP_BareNamed(uint16 MsgId)
{
    uint8 I;
    for (I = 0; I < GS_TCP_AppData.BareSeenCount; I++)
    {
        if (GS_TCP_AppData.BareSeenMsgIds[I] == MsgId)
        {
            return true;
        }
    }
    if (GS_TCP_AppData.BareSeenCount < GS_TCP_BARE_SEEN_MAX)
    {
        GS_TCP_AppData.BareSeenMsgIds[GS_TCP_AppData.BareSeenCount++] = MsgId;
    }
    return false;
}

/* -------------------------------------------------------------------------- */

/**
 * Publish GS_TCP_VCC_TLM: at boot, on resync, on SEND_VCC and every GS_TCP_VCC_ROW_SECS.
 */
static void GS_TCP_EmitVccTlm(void)
{
    GsTcpVccTlm_t Row;

    memset(&Row, 0, sizeof(Row));
    CFE_MSG_Init(CFE_MSG_PTR(Row.TelemetryHeader),
                 CFE_SB_ValueToMsgId(GS_TCP_VCC_TLM_MID), sizeof(Row));
    Row.Payload.Vcc            = GS_TCP_AppData.Vcc;
    Row.Payload.Accepted       = GS_TCP_AppData.GccAccepted;
    Row.Payload.RejectedTagged = GS_TCP_AppData.GccRejected;
    Row.Payload.RejectedBare   = GS_TCP_AppData.GccBare;
    Row.Payload.StationNext    = GS_TCP_AppData.StationNext;
    Row.Payload.GccStation     = GS_TCP_AppData.GccStation;
    Row.Payload.GccLost        = GS_TCP_AppData.GccLost;
    Row.Payload.LastBadGcc     = GS_TCP_AppData.GccLastBad;
    Row.Payload.LastBadMsgId   = GS_TCP_AppData.GccLastBadMsgId;
    Row.Payload.Resyncs        = GS_TCP_AppData.GccResyncs;
    Row.Payload.MetSecsAtBoot  = GS_TCP_AppData.GccMetAtBoot;
    Row.Payload.Enforcement    = 1; /* always strict */
    Row.Payload.Filtered       = GS_TCP_AppData.Filtered;
    Row.Payload.FilterUpdates  = GS_TCP_AppData.FilterUpdates;
    Row.Payload.FilterCrc      = GS_TCP_AppData.FilterCrc;

    GS_TCP_AppData.GccRowSecs = CFE_TIME_GetMETseconds();
    CFE_SB_TransmitMsg(CFE_MSG_PTR(Row.TelemetryHeader), true);
}

/* -------------------------------------------------------------------------- */

/**
 * Dispatch gs_tcp's own commands. RESYNC takes effect in ServiceUplinkRx; here it
 * only publishes the VCC row.
 */
static void GS_TCP_ServiceCommands(void)
{
    CFE_SB_Buffer_t       *BufPtr;
    CFE_SB_MsgId_t         Id;
    CFE_SB_MsgId_Atom_t    IdValue;
    CFE_MSG_FcnCode_t      FcnCode = 0;

    while (CFE_SB_ReceiveBuffer(&BufPtr, GS_TCP_AppData.CmdPipe, CFE_SB_POLL) == CFE_SUCCESS)
    {
        CFE_MSG_GetMsgId(&BufPtr->Msg, &Id);
        IdValue = CFE_SB_MsgIdToValue(Id);
        switch (IdValue)
        {
            case GS_TCP_RESYNC_MID:
                GS_TCP_EmitVccTlm();
                break;

            case GS_TCP_CMD_MID:
                CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
                if (FcnCode == 1) /* SEND_VCC */
                {
                    GS_TCP_EmitVccTlm();
                }
                else
                {
                    CFE_EVS_SendEvent(GS_TCP_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION,
                                      "GS_TCP No-op: vcc=%lu accepted=%lu rejected=%lu bare=%lu"
                                      " resyncs=%lu",
                                      (unsigned long)GS_TCP_AppData.Vcc,
                                      (unsigned long)GS_TCP_AppData.GccAccepted,
                                      (unsigned long)GS_TCP_AppData.GccRejected,
                                      (unsigned long)GS_TCP_AppData.GccBare,
                                      (unsigned long)GS_TCP_AppData.GccResyncs);
                }
                break;

            default:
                /* nothing else is subscribed on this pipe */
                break;
        }
    }
}

/* -------------------------------------------------------------------------- */

/*
 * Drop the byte at the head of the uplink buffer and everything up to the next
 * command-count tag, where the next stamped frame starts.
 */
static void GS_TCP_ResyncUplink(GS_TCP_Client_t *Client)
{
    size_t Skip = 1;

    while (Skip < (size_t)Client->Backlog &&
           (Client->Partial[Skip] & GS_TCP_GCC_TAG_MASK) != GS_TCP_GCC_TAG)
    {
        Skip++;
    }
    Client->RxBadCount++;
    Client->Backlog -= (int)Skip;
    if (Client->Backlog > 0)
    {
        memmove(Client->Partial, &Client->Partial[Skip], (size_t)Client->Backlog);
    }
}

/*
 * Service one UPLINK client: accumulate frames, inject every whole one.
 */
static void GS_TCP_ServiceUplinkRx(GS_TCP_Client_t *Client)
{
    ssize_t Got;
    size_t  Need;
    size_t  Total;
    size_t  Space;

    if ((size_t)Client->Backlog == sizeof(Client->Partial))
    {
        GS_TCP_ResyncUplink(Client); /* a full buffer holds no whole frame */
    }
    Space = sizeof(Client->Partial) - (size_t)Client->Backlog;
    if (Space > GS_TCP_RX_CHUNK)
    {
        Space = GS_TCP_RX_CHUNK;
    }
    Got = recv(Client->Fd, &Client->Partial[Client->Backlog], Space, 0);
    if (Got > 0)
    {
        Client->Backlog += (int)Got;
    }
    else if (Got == 0)
    {
        GS_TCP_CloseClient(Client, "uplink", "peer closed", &GS_TCP_AppData.CmdClientCount);
        return;
    }
    else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)
    {
        GS_TCP_CloseClient(Client, "uplink", strerror(errno), &GS_TCP_AppData.CmdClientCount);
        return;
    }

    /* inject every complete packet in the buffer */
    while ((size_t)Client->Backlog >= GS_TCP_PRIMARY_HDR)
    {
        bool   Stamped  = false; /* frame carried a count */
        bool   Obey     = true;  /* forward to the SB            */
        uint32 Gcc      = 0;
        uint16 ControlModeMsgId;

        /*
         * Strip the command-count prefix before reading the CCSDS length. The tag
         * nibble cannot collide with a frame's first byte, which is at most 0x3F.
         */
        if (((Client->Partial[0] & GS_TCP_GCC_TAG_MASK) == GS_TCP_GCC_TAG) &&
            ((size_t)Client->Backlog >= GS_TCP_GCC_PREFIX_BYTES))
        {
            GS_TCP_AppData.GccLast = ((uint32)(Client->Partial[0] & 0x0Fu) << 24) |
                                      ((uint32)Client->Partial[1] << 16) |
                                      ((uint32)Client->Partial[2] << 8) | (uint32)Client->Partial[3];
            GS_TCP_AppData.GccPrefixed++;
            Stamped = true;
            Gcc     = GS_TCP_AppData.GccLast;
            memmove(Client->Partial, &Client->Partial[GS_TCP_GCC_PREFIX_BYTES],
                    (size_t)Client->Backlog - GS_TCP_GCC_PREFIX_BYTES);
            Client->Backlog -= GS_TCP_GCC_PREFIX_BYTES;
            if (!GS_TCP_AppData.GccStampBeat)
            {
                /* Report the first counted frame read this boot (not necessarily accepted). */
                GS_TCP_AppData.GccStampBeat = true;
                CFE_EVS_SendEvent(GS_TCP_GCC_STAMP_EID, CFE_EVS_EventType_INFORMATION,
                                  "ground command count: first stamped uplink frame read "
                                  "(gcc=%lu, stamped so far=%lu)",
                                  (unsigned long)GS_TCP_AppData.GccLast,
                                  (unsigned long)GS_TCP_AppData.GccPrefixed);
            }
            if ((size_t)Client->Backlog < GS_TCP_PRIMARY_HDR)
            {
                return; /* wait for the frame header */
            }
        }

        Total = GS_TCP_PacketLength(Client->Partial);
        if (Total > sizeof(Client->Partial))
        {
            GS_TCP_ResyncUplink(Client); /* cannot be a real packet */
            continue;
        }
        if ((size_t)Client->Backlog < Total)
        {
            return; /* wait for the rest */
        }
        ControlModeMsgId = (uint16)(((uint16)Client->Partial[0] << 8 | Client->Partial[1]) &
                            GS_TCP_GCC_MSGID_MASK);

        Client->RxFrames++;

        /* The modelled station count advances once per frame read, accepted or refused.
         * tests/test_gcc_link.py counts the assignments to it. */
        GS_TCP_AppData.StationNext =
            (GS_TCP_AppData.StationNext + 1u) & GS_TCP_GCC_MAX;

        if (!Stamped)
        {
            /* Frames without a count are refused; the event names each msgid once per boot. */
            GS_TCP_AppData.GccBare++;
            GS_TCP_AppData.GccStation++;
            if (!GS_TCP_BareNamed(ControlModeMsgId))
            {
                CFE_EVS_SendEvent(GS_TCP_GCC_BARE_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "uplink frame carried no ground command count (msgid=%04X):"
                                  " refused, no count no obey (bare=%lu stamped=%lu)",
                                  (unsigned int)ControlModeMsgId,
                                  (unsigned long)GS_TCP_AppData.GccBare,
                                  (unsigned long)GS_TCP_AppData.GccPrefixed);
            }
            Obey = false;
        }
        else if (ControlModeMsgId == (GS_TCP_RESYNC_MID & GS_TCP_GCC_MSGID_MASK))
        {
            /* RESYNC (exempt by msgid) sets vcc from its own count and is still forwarded. */
            uint32 Old = GS_TCP_AppData.Vcc;
            GS_TCP_AppData.Vcc = Gcc;
            GS_TCP_AppData.GccResyncs++;
            GS_TCP_AppData.StationNext = (Gcc + 1u) & GS_TCP_GCC_MAX;
            CFE_EVS_SendEvent(GS_TCP_GCC_RESYNC_ERR_EID, CFE_EVS_EventType_ERROR,
                              "ground command count re-baselined: vcc=%lu -> %lu (resync=%lu),"
                              " next frame must carry %lu",
                              (unsigned long)Old, (unsigned long)Gcc,
                              (unsigned long)GS_TCP_AppData.GccResyncs,
                              (unsigned long)((Gcc + 1u) & GS_TCP_GCC_MAX));
        }
        else if (Gcc != ((GS_TCP_AppData.Vcc + 1u) & GS_TCP_GCC_MAX))
        {
            /* Duplicate or skipped count: refuse, with an ERROR event every time. */
            GS_TCP_AppData.GccRejected++;
            GS_TCP_AppData.GccLost++;
            GS_TCP_AppData.GccLastBad    = Gcc;
            GS_TCP_AppData.GccLastBadMsgId = ControlModeMsgId;
            CFE_EVS_SendEvent(GS_TCP_GCC_REJ_ERR_EID, CFE_EVS_EventType_ERROR,
                              "CMD REJECTED gcc=%lu vcc=%lu (msgid=%04X): expected %lu (rejected=%lu)",
                              (unsigned long)Gcc, (unsigned long)GS_TCP_AppData.Vcc,
                              (unsigned int)ControlModeMsgId,
                              (unsigned long)((GS_TCP_AppData.Vcc + 1u) & GS_TCP_GCC_MAX),
                              (unsigned long)GS_TCP_AppData.GccRejected);
            Obey = false;
        }
        else
        {
            GS_TCP_AppData.Vcc = Gcc;
            GS_TCP_AppData.GccAccepted++;
        }

        if (Obey)
        {
            GS_TCP_InjectCommand(Client, Client->Partial, Total);
        }
        Need = (size_t)Client->Backlog - Total;
        if (Need > 0)
        {
            memmove(Client->Partial, &Client->Partial[Total], Need);
        }
        Client->Backlog = (int)Need;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Send an uplink client its receipt when it has frames not yet receipted; a full socket retries
 * on the next pass.
 */
static void GS_TCP_SendReceipt(GS_TCP_Client_t *Client)
{
    uint8   Receipt[4];
    ssize_t Sent;

    if (Client->Fd < 0 || Client->RxFrames == Client->RxReceipted)
    {
        return;
    }
    Receipt[0] = (uint8)(Client->RxFrames >> 24);
    Receipt[1] = (uint8)(Client->RxFrames >> 16);
    Receipt[2] = (uint8)(Client->RxFrames >> 8);
    Receipt[3] = (uint8)Client->RxFrames;
    Sent       = send(Client->Fd, Receipt, sizeof(Receipt), MSG_NOSIGNAL | MSG_DONTWAIT);
    if (Sent == (ssize_t)sizeof(Receipt))
    {
        Client->RxReceipted = Client->RxFrames;
    }
}

/* -------------------------------------------------------------------------- */

/**
 * Drain one listener's accept backlog into a client pool.
 */
static void GS_TCP_AcquireClients(int ListenFd, GS_TCP_Client_t *Pool, const char *Role,
                                  uint32 *PoolCount)
{
    int ClientFd;

    /* nonblocking accept: drain the backlog */
    while ((ClientFd = accept(ListenFd, NULL, NULL)) >= 0)
    {
        size_t Slot;
        int    Flags = fcntl(ClientFd, F_GETFL, 0);
        int    One   = 1;

        if (Flags >= 0)
        {
            fcntl(ClientFd, F_SETFL, Flags | O_NONBLOCK);
        }
        setsockopt(ClientFd, IPPROTO_TCP, TCP_NODELAY, &One, sizeof(One));

        for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
        {
            if (Pool[Slot].Fd < 0)
            {
                Pool[Slot].Fd          = ClientFd;
                Pool[Slot].Backlog     = 0;
                Pool[Slot].RxFrames    = 0;
                Pool[Slot].RxReceipted = 0;
                (*PoolCount)++;
                GS_TCP_AppData.ConnectCount++;
                CFE_EVS_SendEvent(GS_TCP_CLIENT_CONNECT_INF_EID, CFE_EVS_EventType_INFORMATION,
                                  "%s client connected on slot %u (total %lu)", Role,
                                  (unsigned int)Slot, (unsigned long)GS_TCP_AppData.ConnectCount);
                break;
            }
        }
        if (Slot == GS_TCP_MAX_CLIENTS)
        {
            close(ClientFd); /* no free slot */
        }
    }
}

/* -------------------------------------------------------------------------- */

static void GS_TCP_ServiceTcp(void)
{
    size_t Slot;

    GS_TCP_AcquireClients(GS_TCP_AppData.TlmListenFd, GS_TCP_AppData.TlmClients, "downlink",
                          &GS_TCP_AppData.TlmClientCount);
    GS_TCP_AcquireClients(GS_TCP_AppData.CmdListenFd, GS_TCP_AppData.CmdClients, "uplink",
                          &GS_TCP_AppData.CmdClientCount);

    /* Drain downlink backlogs every pass, even if no new row arrived. */
    for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
    {
        if (GS_TCP_AppData.TlmClients[Slot].Fd >= 0)
        {
            GS_TCP_TxDrain(&GS_TCP_AppData.TlmClients[Slot]);
        }
    }

    for (Slot = 0; Slot < GS_TCP_MAX_CLIENTS; Slot++)
    {
        if (GS_TCP_AppData.TlmClients[Slot].Fd >= 0)
        {
            GS_TCP_ServiceDownlinkRx(&GS_TCP_AppData.TlmClients[Slot]);
        }
        if (GS_TCP_AppData.CmdClients[Slot].Fd >= 0)
        {
            GS_TCP_ServiceUplinkRx(&GS_TCP_AppData.CmdClients[Slot]);
            GS_TCP_SendReceipt(&GS_TCP_AppData.CmdClients[Slot]);
        }
    }
}

/* -------------------------------------------------------------------------- */

/** Bind a nonblocking listener; returns the fd, or -1 after an error event. */
static int GS_TCP_BindListener(uint16 Port)
{
    int                Fd;
    int                One = 1;
    int                Flags;
    struct sockaddr_in Addr;

    Fd = socket(AF_INET, SOCK_STREAM, 0);
    if (Fd < 0)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "socket failed: %s",
                          strerror(errno));
        return -1;
    }
    setsockopt(Fd, SOL_SOCKET, SO_REUSEADDR, &One, sizeof(One));

    memset(&Addr, 0, sizeof(Addr));
    Addr.sin_family      = AF_INET;
    Addr.sin_addr.s_addr = htonl(INADDR_ANY);
    Addr.sin_port        = htons(Port);
    if (bind(Fd, (struct sockaddr *)&Addr, sizeof(Addr)) != 0)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "bind :%u failed: %s",
                          (unsigned int)Port, strerror(errno));
        close(Fd);
        return -1;
    }
    if (listen(Fd, GS_TCP_MAX_CLIENTS) != 0)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR, "listen :%u failed: %s",
                          (unsigned int)Port, strerror(errno));
        close(Fd);
        return -1;
    }
    Flags = fcntl(Fd, F_GETFL, 0);
    if (Flags >= 0)
    {
        fcntl(Fd, F_SETFL, Flags | O_NONBLOCK);
    }
    return Fd;
}

/* -------------------------------------------------------------------------- */

static int32 GS_TCP_AppInit(void)
{
    CFE_Status_t Status;
    bool         Recovered = false;
    size_t       i;
    uint32       Subscribed = 0;
    CFE_SB_PipeId_t Sink;

    memset(&GS_TCP_AppData, 0, sizeof(GS_TCP_AppData));
    GS_TCP_AppData.TlmListenFd = -1;
    GS_TCP_AppData.CmdListenFd = -1;
    for (i = 0; i < GS_TCP_MAX_CLIENTS; i++)
    {
        GS_TCP_AppData.TlmClients[i].Fd = -1;
        GS_TCP_AppData.CmdClients[i].Fd = -1;
    }

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    Status = CFE_SB_CreatePipe(&GS_TCP_AppData.TlmPipe, GS_TCP_PIPE_DEPTH, "GS_TCP.TlmPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }

    /* Separate event pipe (see GS_TCP_EVT_LONG_MID). */
    Status = CFE_SB_CreatePipe(&GS_TCP_AppData.EvtPipe, GS_TCP_PIPE_DEPTH, "GS_TCP.EvtPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "event pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }

    /* Separate pipe for bsk_link's per-step rows, selected by the BSK_LINK_ name prefix. */
    Status = CFE_SB_CreatePipe(&GS_TCP_AppData.HotPipe, GS_TCP_PIPE_DEPTH, "GS_TCP.HotPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "hot pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }

    for (i = 0; i < ORRERY_MID_COUNT; i++)
    {
        /* SubscribeEx to raise the per-MsgId limit (GS_TCP_MSG_LIMIT_PER_ID). */
        if (ORRERY_MID_TABLE[i].MsgId == GS_TCP_EVT_LONG_MID ||
            ORRERY_MID_TABLE[i].MsgId == GS_TCP_EVT_SHORT_MID)
        {
            Sink = GS_TCP_AppData.EvtPipe;
        }
        else if (strncmp(ORRERY_MID_TABLE[i].Name, GS_TCP_HOT_PREFIX, sizeof(GS_TCP_HOT_PREFIX) - 1) == 0)
        {
            Sink = GS_TCP_AppData.HotPipe;
        }
        else
        {
            Sink = GS_TCP_AppData.TlmPipe;
        }
        Status = CFE_SB_SubscribeEx(CFE_SB_ValueToMsgId(ORRERY_MID_TABLE[i].MsgId), Sink,
                                    CFE_SB_DEFAULT_QOS, GS_TCP_MSG_LIMIT_PER_ID);
        if (Status == CFE_SUCCESS)
        {
            Subscribed++;
        }
        else
        {
            CFE_EVS_SendEvent(GS_TCP_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "subscribe 0x%04X (%s) failed, status=%08X",
                              (unsigned int)ORRERY_MID_TABLE[i].MsgId,
                              ORRERY_MID_TABLE[i].Name, (unsigned int)Status);
        }
    }

    /* gs_tcp's own commands; the generated table lists telemetry only. */
    Status = CFE_SB_CreatePipe(&GS_TCP_AppData.CmdPipe, GS_TCP_PIPE_DEPTH, "GS_TCP.CmdPipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "command pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }
    for (i = 0; i < 2; i++)
    {
        CFE_SB_MsgId_t CmdId = CFE_SB_ValueToMsgId(i == 0 ? GS_TCP_CMD_MID : GS_TCP_RESYNC_MID);
        Status = CFE_SB_SubscribeEx(CmdId, GS_TCP_AppData.CmdPipe, CFE_SB_DEFAULT_QOS,
                                    GS_TCP_MSG_LIMIT_PER_ID);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(GS_TCP_SUBSCRIBE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "command subscribe 0x%04X failed, status=%08X",
                              (unsigned int)(i == 0 ? GS_TCP_CMD_MID : GS_TCP_RESYNC_MID),
                              (unsigned int)Status);
        }
    }

    /* A missing filter table passes every packet: the downlink never depends on it. */
    Status = ORRERY_CriticalTblRegister(&GS_TCP_AppData.FilterHandle, GS_TCP_FILTER_TBL_NAME,
                                        sizeof(GS_TCP_FilterTbl_t), GS_TCP_ValidateFilter, GS_TCP_FILTER_TBL_FILE,
                                        &Recovered);
    if (Recovered)
    {
        CFE_EVS_SendEvent(GS_TCP_TBL_UPDATE_EID, CFE_EVS_EventType_INFORMATION,
                          "GS_TCP.Filter recovered from the critical data store");
    }
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(GS_TCP_TBL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "Filter %s not in force: 0x%08X; every packet goes down", GS_TCP_FILTER_TBL_FILE,
                          (unsigned int)Status);
    }
    else
    {
        GS_TCP_AppData.FilterLoaded = true;
        GS_TCP_ManageFilter(true);
    }

    /* The boot MET in every VCC row lets the ground tell a reboot from a lost frame. */
    GS_TCP_AppData.GccMetAtBoot = CFE_TIME_GetMETseconds();
    GS_TCP_EmitVccTlm();

    GS_TCP_AppData.TlmPort = ORRERY_PortFromEnv("ORRERY_TLM_PORT", GS_TCP_TLM_PORT);
    GS_TCP_AppData.CmdPort = ORRERY_PortFromEnv("ORRERY_CMD_PORT", GS_TCP_CMD_PORT);

    GS_TCP_AppData.TlmListenFd = GS_TCP_BindListener(GS_TCP_AppData.TlmPort);
    GS_TCP_AppData.CmdListenFd = GS_TCP_BindListener(GS_TCP_AppData.CmdPort);
    if (GS_TCP_AppData.TlmListenFd < 0 || GS_TCP_AppData.CmdListenFd < 0)
    {
        CFE_EVS_SendEvent(GS_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "no ground listener on :%u/:%u: app exits",
                          (unsigned int)GS_TCP_AppData.TlmPort,
                          (unsigned int)GS_TCP_AppData.CmdPort);
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }

    CFE_ES_WaitForStartupSync(true);

    CFE_EVS_SendEvent(GS_TCP_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "gs_tcp downlink :%u uplink :%u, subscribed %lu/%u MsgIds from EDS table",
                      (unsigned int)GS_TCP_AppData.TlmPort, (unsigned int)GS_TCP_AppData.CmdPort,
                      (unsigned long)Subscribed, (unsigned int)ORRERY_MID_COUNT);

    return CFE_SUCCESS;
}

/* -------------------------------------------------------------------------- */

/** Forward everything the event pipe holds; returns the rows sent. */
static int GS_TCP_ForwardEvents(int Timeout, uint64 *Empty, uint64 *Odd);

/**
 * Forward up to GS_TCP_DRAIN_MAX rows from one pipe; returns the rows handled.
 * With \p PrecedeEvents, pending events are sent before each row to preserve
 * emission order (FCS emits its event before the torque row it authorises).
 */
static int GS_TCP_ServicePipe(CFE_SB_PipeId_t Pipe, int Timeout, uint64 *Empty, uint64 *Odd,
                              bool PrecedeEvents)
{
    CFE_SB_Buffer_t *BufPtr;
    CFE_MSG_Size_t   PacketSize;
    CFE_Status_t     Status;
    int              Rows = 0;

    while (Rows < GS_TCP_DRAIN_MAX)
    {
        Status = CFE_SB_ReceiveBuffer(&BufPtr, Pipe, Rows == 0 ? Timeout : CFE_SB_POLL);
        if (Status != CFE_SUCCESS)
        {
            /* TIME_OUT and NO_MESSAGE mean empty; any other status may leave rows queued. */
            if (Status == CFE_SB_TIME_OUT || Status == CFE_SB_NO_MESSAGE)
            {
                (*Empty)++;
            }
            else
            {
                (*Odd)++;
                if (*Odd == 1)
                {
                    CFE_EVS_SendEvent(GS_TCP_PACE_ERR_EID, CFE_EVS_EventType_ERROR,
                                      "downlink drain stopped on status %08X after %d rows: neither a "
                                      "wait timeout nor an empty poll, so the queue may still hold "
                                      "rows, and a full queue drops them without asking",
                                      (unsigned int)Status, Rows);
                }
            }
            break;
        }

        CFE_MSG_GetSize(&BufPtr->Msg, &PacketSize);
        if (PacketSize >= GS_TCP_PRIMARY_HDR && PacketSize <= CFE_MISSION_SB_MAX_SB_MSG_SIZE)
        {
            if (PrecedeEvents)
            {
                GS_TCP_ForwardEvents(CFE_SB_POLL, Empty, Odd);
            }

            if (GS_TCP_FilterPass(&BufPtr->Msg))
            {
                GS_TCP_Broadcast((const uint8 *)&BufPtr->Msg, (size_t)PacketSize);
            }
        }
        Rows++;
    }

    return Rows;
}

static int GS_TCP_ForwardEvents(int Timeout, uint64 *Empty, uint64 *Odd)
{
    return GS_TCP_ServicePipe(GS_TCP_AppData.EvtPipe, Timeout, Empty, Odd, false);
}

void GS_TCP_AppMain(void)
{
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_Status_t     Status;
    int              Rows;
    int              EvtRows;
    int              TlmRows;
    int              HotRows;
    uint32           SpanPeakMs   = 0;  /* longest in-pass span, idle wait included  */
    uint32           AwayPeakMs  = 0;  /* longest span with the pipe NOT in hand    */
    uint32           WorkPeakMs  = 0;  /* longest post-read work span              */
    uint64           RowsDrained = 0;  /* rows taken from both queues overall      */
    uint64           EvtTotal    = 0;  /* ... of which were event messages         */
    uint64           TlmTotal    = 0;  /* ... and telemetry rows                   */
    uint64           Empties     = 0;  /* drains that ended on an empty queue      */
    uint64           OddStops    = 0;  /* drains that ended for any other reason   */
    uint32           BurstPeak   = 0;  /* most rows taken from one queue at once   */
    uint32           GapWarned   = 0;  /* thresholds already reported              */
    uint32           BurstWarned = 0;
    uint32           PaceEventAt   = 0;  /* MET second of the next pacing event     */
    uint64           PaceEventBase = 0;  /* rows drained at the last pacing event      */
    struct timespec  Tdone;            /* when the previous pass finished            */
    bool             First       = true;
    struct timespec  T0;
    struct timespec  Tread;
    struct timespec  T1;

    Status = GS_TCP_AppInit();
    if (Status != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }
    else
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            clock_gettime(CLOCK_MONOTONIC, &T0);
            if (!First)
            {
                uint32 Away = (uint32)((T0.tv_sec - Tdone.tv_sec) * 1000 +
                                       (T0.tv_nsec - Tdone.tv_nsec) / 1000000);
                if (Away > AwayPeakMs)
                {
                    AwayPeakMs = Away;
                }
                if (Away >= GS_TCP_GAP_WRN_MS && GapWarned == 0)
                {
                    GapWarned = 1;
                    CFE_EVS_SendEvent(GS_TCP_PACE_INF_EID, CFE_EVS_EventType_INFORMATION,
                                      "downlink was away from its pipe for %u ms (threshold %u, burst "
                                      "peak %u rows): rows piled up while something else held the "
                                      "process, not while this app worked",
                                      (unsigned int)Away, (unsigned int)GS_TCP_GAP_WRN_MS,
                                      (unsigned int)BurstPeak);
                }
            }
            First = false;

            /* Drain all three pipes, then service the sockets. Only the hot pipe, which
             * fills every frame, blocks: a wait on a quiet pipe lets a fast world
             * overflow the hot one. */
            HotRows = GS_TCP_ServicePipe(GS_TCP_AppData.HotPipe, GS_TCP_SB_TIMEOUT, &Empties,
                                         &OddStops, true);
            EvtRows = GS_TCP_ServicePipe(GS_TCP_AppData.EvtPipe, CFE_SB_POLL, &Empties,
                                         &OddStops, false);
            TlmRows = GS_TCP_ServicePipe(GS_TCP_AppData.TlmPipe, CFE_SB_POLL, &Empties,
                                         &OddStops, true);

            Rows = EvtRows;
            if (HotRows > Rows)
            {
                Rows = HotRows;
            }
            if (TlmRows > Rows)
            {
                Rows = TlmRows;
            }
            EvtTotal += (uint64)EvtRows;
            TlmTotal += (uint64)(HotRows + TlmRows);

            clock_gettime(CLOCK_MONOTONIC, &Tread);

            GS_TCP_ServiceTcp();
            GS_TCP_ServiceCommands();
            /* periodic VCC row, and one as soon as a new GS_TCP.Filter is in force */
            if (GS_TCP_ManageFilter(false) ||
                (uint32)(CFE_TIME_GetMETseconds() - GS_TCP_AppData.GccRowSecs) >=
                GS_TCP_VCC_ROW_SECS)
            {
                GS_TCP_EmitVccTlm();
            }

            /* Pacing record: report each threshold once per boot (see GS_TCP_GAP_WRN_MS). */
            clock_gettime(CLOCK_MONOTONIC, &T1);
            {
                uint32 Ms = (uint32)((T1.tv_sec - T0.tv_sec) * 1000 +
                                     (T1.tv_nsec - T0.tv_nsec) / 1000000);
                uint32 WorkMs = (uint32)((T1.tv_sec - Tread.tv_sec) * 1000 +
                                         (T1.tv_nsec - Tread.tv_nsec) / 1000000);

                RowsDrained += (uint64)(EvtRows + HotRows + TlmRows);
                if (WorkMs > WorkPeakMs)
                {
                    WorkPeakMs = WorkMs;
                }

                if (Ms > SpanPeakMs)
                {
                    SpanPeakMs = Ms;
                }
                if ((uint32)Rows > BurstPeak)
                {
                    BurstPeak = Rows;
                }
                if (Rows >= GS_TCP_BURST_WRN && BurstWarned == 0)
                {
                    BurstWarned = 1;
                    CFE_EVS_SendEvent(GS_TCP_PACE_INF_EID, CFE_EVS_EventType_INFORMATION,
                                      "downlink took %u rows from one queue in one wake (threshold %u, "
                                      "work peak %u ms): arrivals outran that queue's %u slots while "
                                      "the loop was healthy",
                                      (unsigned int)Rows, (unsigned int)GS_TCP_BURST_WRN,
                                      (unsigned int)WorkPeakMs, (unsigned int)GS_TCP_PIPE_DEPTH);
                }
            }

            clock_gettime(CLOCK_MONOTONIC, &Tdone);

            /* Periodic pacing event on MET, so a paused world sends none: rows since the
             * last event, cumulative peaks. */
            {
                uint32 Now = CFE_TIME_GetMETseconds();
                if (PaceEventAt == 0)
                {
                    PaceEventAt = Now + GS_TCP_PACE_EVENT_S;
                }
                else if (Now >= PaceEventAt)
                {
                    CFE_EVS_SendEvent(GS_TCP_PACE_INF_EID, CFE_EVS_EventType_INFORMATION,
                                      "downlink monitor: +%llu rows in %us (evt %llu, tlm %llu, burst %u, "
                                      "away peak %u ms, span peak %u ms, work peak %u ms, room %u, "
                                      "drains empty=%llu "
                                      "odd=%llu)",
                                      (unsigned long long)(RowsDrained - PaceEventBase),
                                      (unsigned)GS_TCP_PACE_EVENT_S, (unsigned long long)EvtTotal,
                                      (unsigned long long)TlmTotal, (unsigned int)BurstPeak,
                                      (unsigned int)AwayPeakMs, (unsigned int)SpanPeakMs,
                                      (unsigned int)WorkPeakMs,
                                      (unsigned int)(GS_TCP_PIPE_DEPTH * GS_TCP_PIPE_COUNT),
                                      (unsigned long long)Empties, (unsigned long long)OddStops);
                    PaceEventBase = RowsDrained;
                    PaceEventAt   = Now + GS_TCP_PACE_EVENT_S;
                }
            }
        }
    }

    CFE_ES_WriteToSysLog("GS_TCP exit: connects=%lu injected=%lu bad=%lu stray_downlink=%lu "
                         "loop[drained=%llu burst=%u away_peak_ms=%u span_peak_ms=%u "
                         "work_peak_ms=%u]\n",
                         (unsigned long)GS_TCP_AppData.ConnectCount,
                         (unsigned long)GS_TCP_AppData.RxTotalCount,
                         (unsigned long)GS_TCP_AppData.RxBadTotal,
                         (unsigned long)GS_TCP_AppData.StrayDownlinkRxBytes,
                         (unsigned long long)RowsDrained, (unsigned int)BurstPeak,
                         (unsigned int)AwayPeakMs, (unsigned int)SpanPeakMs,
                         (unsigned int)WorkPeakMs);

    CFE_ES_ExitApp(RunStatus);
}
