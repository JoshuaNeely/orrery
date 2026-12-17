/* cf_tcp: CFDP transport bridge between CF's channel MIDs and one ground socket.

   Each direction moves whole PDUs only: a frame that cannot be written whole
   resets the link, and a malformed inbound frame is refused and counted.
   Framing is described in cf_tcp_app.h. Bus-side PDUs start after the full
   CFE message header, including the secondary header. */

#include "cf_tcp_app.h"
#include "cf_tcp_events.h"

#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "cfe.h"
#include "cf_msgids.h"
#include "orrery_msgids.h"
#include "orrery_port.h"

CF_TCP_AppData_t CF_TCP_AppData;

/* Static buffer for inbound PDUs; the CCSDS header is built by hand. */
static union
{
    CFE_SB_Buffer_t Buf;
    uint8           Bytes[sizeof(CFE_SB_Buffer_t) + CF_TCP_ID_BYTES + CF_TCP_PDU_MAX];
} CF_TCP_RxScratch;

static uint8 CF_TCP_TxFrame[CF_TCP_LEN_BYTES + CF_TCP_ID_BYTES + CF_TCP_PDU_MAX];

/* PDU offsets: CF TX messages carry a telemetry header, RX messages a command header. */
#define CF_TCP_TX_HDR ((size_t)sizeof(CFE_MSG_TelemetryHeader_t))
#define CF_TCP_RX_HDR ((size_t)sizeof(CFE_MSG_CommandHeader_t))

/* --------------------------------------------------------------------------
 */

static int CF_TCP_BindListener(uint16 Port)
{
    int                Fd;
    int                One = 1;
    int                Flags;
    struct sockaddr_in Addr;

    Fd = socket(AF_INET, SOCK_STREAM, 0);
    if (Fd < 0)
    {
        CFE_EVS_SendEvent(CF_TCP_SOCKET_ERR_EID, CFE_EVS_EventType_ERROR, "socket failed: %s",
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
        CFE_EVS_SendEvent(CF_TCP_SOCKET_ERR_EID, CFE_EVS_EventType_ERROR, "bind :%u failed: %s",
                          (unsigned int)Port, strerror(errno));
        close(Fd);
        return -1;
    }
    if (listen(Fd, CF_TCP_MAX_CLIENTS) != 0)
    {
        CFE_EVS_SendEvent(CF_TCP_SOCKET_ERR_EID, CFE_EVS_EventType_ERROR, "listen :%u failed: %s",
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

/* --------------------------------------------------------------------------
 */

/**
 * Drop the peer and clear the slot. */
static void CF_TCP_CloseClient(CF_TCP_Client_t *Client, const char *Why)
{
    CFE_EVS_SendEvent(CF_TCP_CLIENT_LOST_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "cfdp link closed (%s): rx_pdus=%lu rx_bad=%lu throttled_ticks=%lu", Why,
                      (unsigned long)Client->RxPdus, (unsigned long)Client->RxDropCount,
                      (unsigned long)Client->RxThrottle);
    close(Client->Fd);
    memset(Client, 0, sizeof(*Client));
    Client->Fd  = -1;
    Client->Used = false;
    CF_TCP_AppData.LinkEvents++;
}

/**
 * Write one whole frame; a partial write closes the link, as the peer cannot resynchronise. */
static void CF_TCP_SendFrame(CF_TCP_Client_t *Client, const uint8 *Pdu, size_t PduLen)
{
    size_t LenField = CF_TCP_ID_BYTES + PduLen;
    size_t Total    = CF_TCP_LEN_BYTES + LenField;
    size_t Sent     = 0;

    CF_TCP_TxFrame[0] = (uint8)(LenField >> 24);
    CF_TCP_TxFrame[1] = (uint8)(LenField >> 16);
    CF_TCP_TxFrame[2] = (uint8)(LenField >> 8);
    CF_TCP_TxFrame[3] = (uint8)LenField;
    CF_TCP_TxFrame[4] = 0;
    CF_TCP_TxFrame[5] = 0;
    CF_TCP_TxFrame[6] = 0;
    CF_TCP_TxFrame[7] = CF_TCP_STREAM_ID;
    memcpy(&CF_TCP_TxFrame[CF_TCP_LEN_BYTES + CF_TCP_ID_BYTES], Pdu, PduLen);

    while (Sent < Total)
    {
        ssize_t Written = send(Client->Fd, &CF_TCP_TxFrame[Sent], Total - Sent, MSG_NOSIGNAL);
        if (Written <= 0)
        {
            CF_TCP_AppData.TxErrCount++;
            CFE_EVS_SendEvent(CF_TCP_TX_ERR_EID, CFE_EVS_EventType_ERROR,
                              "PDU write refused after %u/%u B (%s): link reset",
                              (unsigned)Sent, (unsigned)Total, strerror(errno));
            CF_TCP_CloseClient(Client, "partial frame");
            return;
        }
        Sent += (size_t)Written;
    }
    CF_TCP_AppData.TxPdus++;
}

/* --------------------------------------------------------------------------
 */

/**
 * Hand one complete inbound PDU to the bus on the CF channel RX MID. */
static void CF_TCP_InjectPdu(CF_TCP_Client_t *Client, const uint8 *Pdu, size_t PduLen)
{
    CFE_Status_t Status;

    memset(CF_TCP_RxScratch.Bytes, 0, CF_TCP_RX_HDR);
    CF_TCP_RxScratch.Bytes[0] = (uint8)(CF_CH0_RX_MID >> 8);
    CF_TCP_RxScratch.Bytes[1] = (uint8)(CF_CH0_RX_MID & 0xFF);
    CF_TCP_RxScratch.Bytes[2] = 0xC0; /* unsegmented, sequence 0 */
    memcpy(&CF_TCP_RxScratch.Bytes[CF_TCP_RX_HDR], Pdu, PduLen);
    CFE_MSG_SetSize(&CF_TCP_RxScratch.Buf.Msg, (CFE_MSG_Size_t)(CF_TCP_RX_HDR + PduLen));

    Status = CFE_SB_TransmitMsg(&CF_TCP_RxScratch.Buf.Msg, true);
    if (Status != CFE_SUCCESS)
    {
        Client->RxDropCount++;
        if (Client->RxDropCount == 1)
        {
            CFE_EVS_SendEvent(CF_TCP_PUBLISH_ERR_EID, CFE_EVS_EventType_ERROR,
                              "PDU inject rejected, status=%08X len=%u", (unsigned int)Status,
                              (unsigned)PduLen);
        }
    }
}

/**
 * Inject every whole segment in the buffer; a bad length or stream id resets the link.
 * Eof means the peer sent FIN, so a partial segment is dropped and the link closed. */
static void CF_TCP_DrainFrames(CF_TCP_Client_t *Client, bool Eof)
{
    for (;;)
    {
        uint32 LenField;

        if (Client->RxLen < CF_TCP_LEN_BYTES)
        {
            if (Eof)
            {
                if (Client->RxLen > 0)
                {
                    Client->RxDropCount++; /* partial header dropped */
                }
                CF_TCP_CloseClient(Client, "peer closed");
            }
            return; /* still waiting for the length itself */
        }
        LenField = ((uint32)Client->Rx[0] << 24) | ((uint32)Client->Rx[1] << 16) |
                   ((uint32)Client->Rx[2] << 8) | (uint32)Client->Rx[3];
        if (LenField < CF_TCP_ID_BYTES + 1 || LenField > CF_TCP_ID_BYTES + CF_TCP_PDU_MAX)
        {
            Client->RxDropCount++;
            CFE_EVS_SendEvent(CF_TCP_FRAME_ERR_EID, CFE_EVS_EventType_ERROR,
                              "bad segment length %lu (want %u..%u): link reset",
                              (unsigned long)LenField, (unsigned)(CF_TCP_ID_BYTES + 1),
                              (unsigned)(CF_TCP_ID_BYTES + CF_TCP_PDU_MAX));
            CF_TCP_CloseClient(Client, "framing violation");
            return;
        }
        if (Client->RxLen < CF_TCP_LEN_BYTES + LenField)
        {
            if (Eof)
            {
                Client->RxDropCount++; /* partial segment dropped */
                CF_TCP_CloseClient(Client, "peer died mid-segment");
                return;
            }
            Client->RxPartial = CF_TCP_LEN_BYTES + LenField - Client->RxLen;
            return; /* wait for the rest of the segment */
        }

        {
            const uint8 *Body  = &Client->Rx[CF_TCP_LEN_BYTES];
            uint32       Id    = ((uint32)Body[0] << 24) | ((uint32)Body[1] << 16) |
                                   ((uint32)Body[2] << 8) | (uint32)Body[3];
            size_t       PduLen = LenField - CF_TCP_ID_BYTES;

            if (Id != CF_TCP_STREAM_ID)
            {
                Client->RxDropCount++;
                CFE_EVS_SendEvent(CF_TCP_FRAME_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "unknown stream id %lu: link reset", (unsigned long)Id);
                CF_TCP_CloseClient(Client, "stream id violation");
                return;
            }
            if (Client->RxInjected >= CF_TCP_INJECT_BUDGET)
            {
                /* Budget spent: keep the segment buffered and stop reading, so TCP
                 * flow control holds the ground engine back instead of a pipe overflow. */
                if (!Client->RxThrottled)
                {
                    Client->RxThrottled = true;
                    Client->RxThrottle++;
                    if (Client->RxThrottle == 1 || Client->RxThrottle % 50 == 1)
                    {
                        CFE_EVS_SendEvent(CF_TCP_PACE_INF_EID, CFE_EVS_EventType_INFORMATION,
                                          "cfdp socket paced: %u segments to CF this frame, the "
                                          "rest waits on the socket (paced frame %lu)",
                                          (unsigned)CF_TCP_INJECT_BUDGET,
                                          (unsigned long)Client->RxThrottle);
                    }
                }
                return;
            }
            CF_TCP_InjectPdu(Client, &Body[CF_TCP_ID_BYTES], PduLen);
            Client->RxPdus++;
            Client->RxInjected++;

            Client->RxLen -= CF_TCP_LEN_BYTES + LenField;
            if (Client->RxLen > 0)
            {
                memmove(Client->Rx, &Client->Rx[CF_TCP_LEN_BYTES + LenField], Client->RxLen);
            }
            else
            {
                Client->RxPartial = 0;
            }
        }
    }
}

/* --------------------------------------------------------------------------
 */

/**
 * Read the socket and inject whole segments. Parsing precedes each read because
 * the buffer holds one maximum segment, and recv() into zero space returns 0 like a FIN. */
static void CF_TCP_ServiceRx(CF_TCP_Client_t *Client)
{
    bool Eof = false;

    while (Client->Used)
    {
        ssize_t Got;
        size_t  Space;

        CF_TCP_DrainFrames(Client, Eof);
        if (!Client->Used)
        {
            return; /* DrainFrames closed the link */
        }
        if (Client->RxThrottled)
        {
            return; /* budget spent until the next frame */
        }
        if (Eof)
        {
            return; /* FIN processed */
        }

        Space = sizeof(Client->Rx) - Client->RxLen;
        if (Space == 0)
        {
            return;
        }

        Got = recv(Client->Fd, &Client->Rx[Client->RxLen], Space, 0);
        if (Got > 0)
        {
            Client->RxLen += (uint32)Got;
            continue;
        }
        if (Got < 0)
        {
            return; /* EAGAIN: nothing to read */
        }
        Eof = true; /* FIN: parse what remains, then close */
    }
}

/* --------------------------------------------------------------------------
 */

static void CF_TCP_AcquirePeer(void)
{
    int ClientFd;

    while ((ClientFd = accept(CF_TCP_AppData.ListenFd, NULL, NULL)) >= 0)
    {
        int Flags = fcntl(ClientFd, F_GETFL, 0);
        int One   = 1;

        if (Flags >= 0)
        {
            fcntl(ClientFd, F_SETFL, Flags | O_NONBLOCK);
        }
        setsockopt(ClientFd, IPPROTO_TCP, TCP_NODELAY, &One, sizeof(One));
        /* Keepalive detects a peer that vanishes without a FIN. */
        setsockopt(ClientFd, SOL_SOCKET, SO_KEEPALIVE, &One, sizeof(One));

        if (!CF_TCP_AppData.Client[0].Used)
        {
            CF_TCP_Client_t *Client = &CF_TCP_AppData.Client[0];
            memset(Client, 0, sizeof(*Client));
            Client->Fd   = ClientFd;
            Client->Used = true;
            CF_TCP_AppData.ConnectCount++;
            CF_TCP_AppData.LinkEvents++;
            CFE_EVS_SendEvent(CF_TCP_CLIENT_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "cfdp engine connected (total %lu)",
                              (unsigned long)CF_TCP_AppData.ConnectCount);
        }
        else
        {
            /* One peer at a time: refuse the new client rather than displace the current one. */
            close(ClientFd);
            CFE_EVS_SendEvent(CF_TCP_REFUSE_INF_EID, CFE_EVS_EventType_INFORMATION,
                              "second cfdp dialer refused: link already has a peer");
        }
    }
}

static void CF_TCP_ServiceTcp(void)
{
    CF_TCP_AcquirePeer();
    if (CF_TCP_AppData.Client[0].Used)
    {
        CF_TCP_ServiceRx(&CF_TCP_AppData.Client[0]);
    }
}

/* --------------------------------------------------------------------------
 */

static int32 CF_TCP_AppInit(void)
{
    CFE_Status_t Status;
    uint16       Port;

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    /* Reset all state so an ES restart starts clean. */
    memset(&CF_TCP_AppData, 0, sizeof(CF_TCP_AppData));
    CF_TCP_AppData.Client[0].Fd = -1;
    CF_TCP_AppData.ListenFd     = -1;

    Status = CFE_SB_CreatePipe(&CF_TCP_AppData.Pipe, CF_TCP_PIPE_DEPTH, "CF_TCP.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(CF_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "pipe create failed, status=%08X", (unsigned int)Status);
        return Status;
    }

    Status = CFE_SB_SubscribeEx(CFE_SB_ValueToMsgId(CF_CH0_TX_MID), CF_TCP_AppData.Pipe, CFE_SB_DEFAULT_QOS,
                                CF_TCP_TX_LIMIT);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(CF_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "subscribe CF CH0 TX (0x%04X) failed, status=%08X",
                          (unsigned int)CF_CH0_TX_MID, (unsigned int)Status);
        return Status;
    }

    /* Each sensor frame renews the uplink budget, so CF sees segments only as fast as it wakes. */
    Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(BSK_LINK_SENSOR_FRAME_TLM_MID), CF_TCP_AppData.Pipe);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(CF_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "subscribe sensor frame (0x%04X) failed, status=%08X",
                          (unsigned int)BSK_LINK_SENSOR_FRAME_TLM_MID, (unsigned int)Status);
        return Status;
    }

    Port                      = ORRERY_PortFromEnv(CF_TCP_PORT_ENV, CF_TCP_DEFAULT_PORT);
    CF_TCP_AppData.ListenFd   = CF_TCP_BindListener(Port);
    if (CF_TCP_AppData.ListenFd < 0)
    {
        CFE_EVS_SendEvent(CF_TCP_INIT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "no cfdp listener on :%u: app exits", (unsigned int)Port);
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }

    CFE_EVS_SendEvent(CF_TCP_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "cfdp bridge up: listening :%u, channel %04X -> socket, socket -> %04X",
                      (unsigned int)Port, (unsigned int)CF_CH0_TX_MID,
                      (unsigned int)CF_CH0_RX_MID);
    return CFE_SUCCESS;
}

/* --------------------------------------------------------------------------
 */

void CF_TCP_AppMain(void)
{
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_MSG_Size_t   MsgSize;
    CFE_Status_t     Status;

    Status = CF_TCP_AppInit();
    if (Status != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }
    else
    {
        while (CFE_ES_RunLoop(&RunStatus))
        {
            Status = CFE_SB_ReceiveBuffer(&BufPtr, CF_TCP_AppData.Pipe, CF_TCP_SB_TIMEOUT);
            if (Status == CFE_SUCCESS)
            {
                CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;

                CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
                CFE_MSG_GetSize(&BufPtr->Msg, &MsgSize);
                if (CFE_SB_MsgIdToValue(MsgId) == BSK_LINK_SENSOR_FRAME_TLM_MID)
                {
                    CF_TCP_AppData.Client[0].RxInjected  = 0;
                    CF_TCP_AppData.Client[0].RxThrottled = false;
                }
                else if (MsgSize > CF_TCP_TX_HDR)
                {
                    size_t PduLen = (size_t)MsgSize - CF_TCP_TX_HDR;

                    if (PduLen > CF_TCP_PDU_MAX)
                    {
                        CF_TCP_AppData.TxOversizeDrops++;
                        if (CF_TCP_AppData.TxOversizeDrops == 1)
                        {
                            CFE_EVS_SendEvent(CF_TCP_TX_ERR_EID, CFE_EVS_EventType_ERROR,
                                              "CF PDU of %u B exceeds the %u B frame limit: dropped",
                                              (unsigned)PduLen, (unsigned)CF_TCP_PDU_MAX);
                        }
                    }
                    else if (CF_TCP_AppData.Client[0].Used)
                    {
                        CF_TCP_SendFrame(&CF_TCP_AppData.Client[0],
                                         &((const uint8 *)&BufPtr->Msg)[CF_TCP_TX_HDR], PduLen);
                    }
                    else
                    {
                        CF_TCP_AppData.TxLinkDownDrops++;
                    }
                }
            }

            CF_TCP_ServiceTcp();
        }
    }

    CFE_ES_WriteToSysLog("CF_TCP exit: connects=%lu tx=%lu linkdown_drops=%lu oversize_drops=%lu "
                         "tx_err=%lu rx_pdus=%lu rx_bad=%lu link_events=%lu\n",
                         (unsigned long)CF_TCP_AppData.ConnectCount,
                         (unsigned long)CF_TCP_AppData.TxPdus,
                         (unsigned long)CF_TCP_AppData.TxLinkDownDrops,
                         (unsigned long)CF_TCP_AppData.TxOversizeDrops,
                         (unsigned long)CF_TCP_AppData.TxErrCount,
                         (unsigned long)CF_TCP_AppData.Client[0].RxPdus,
                         (unsigned long)CF_TCP_AppData.Client[0].RxDropCount,
                         (unsigned long)CF_TCP_AppData.LinkEvents);

    CFE_ES_ExitApp(RunStatus);
}
