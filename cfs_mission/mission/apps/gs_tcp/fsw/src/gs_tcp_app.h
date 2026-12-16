/*
 * gs_tcp application global data and constants. */

#ifndef GS_TCP_APP_H
#define GS_TCP_APP_H

#include <stdbool.h>
#include <time.h>

#include "cfe.h"
#include "rs_mid_table.h"

/**
 * \name Configuration \{ */

/** Downlink (telemetry) TCP port; accepts multiple clients */
#define GS_TCP_TLM_PORT 5050

/** Uplink TCP port; commands are accepted only here */
#define GS_TCP_CMD_PORT 5051

/** Max simultaneously served clients per direction */
#define GS_TCP_MAX_CLIENTS 4

/** SB receive timeout in ms before the sockets are serviced. */
#define GS_TCP_SB_TIMEOUT 50

/** SB pipe depth for the telemetry input. */
#define GS_TCP_PIPE_DEPTH 50

/** Pipes drained per pass: events, bsk_link rows and telemetry. */
#define GS_TCP_PIPE_COUNT 3

/** MsgId table names with this prefix go to the bsk_link (hot) pipe. */
#define GS_TCP_HOT_PREFIX "BSK_LINK_"

_Static_assert(GS_TCP_PIPE_DEPTH <= OS_QUEUE_MAX_DEPTH,
               "the downlink's pipe cannot be deeper than OSAL's queue ceiling");

/** Once-per-boot warning thresholds for the loop's pacing record.
 *  A large time away from the pipe means the app was starved; a large burst
 *  with a short work span means an arrival flood. */
#define GS_TCP_GAP_WRN_MS   1000
#define GS_TCP_BURST_WRN    16

/** Seconds between periodic pacing-record events. */
#define GS_TCP_PACE_EVENT_S 30

/** Rows forwarded per loop pass before the sockets get the turn. */
#define GS_TCP_DRAIN_MAX (GS_TCP_PIPE_DEPTH + 1)

/** Event message MsgIds; they get their own pipe so event bursts do not
 * consume the telemetry pipe, since OSAL caps each queue's depth. */
#define GS_TCP_EVT_LONG_MID  0x0808
#define GS_TCP_EVT_SHORT_MID 0x0809

/** Per-MsgId message limit on the pipe (the core default is 4). */
#define GS_TCP_MSG_LIMIT_PER_ID 32

/** Read chunk for one non-blocking recv() per client per cycle */
#define GS_TCP_RX_CHUNK 4096

/** CCSDS primary header length */
#define GS_TCP_PRIMARY_HDR 6

/**
 * Ground command count (gcc): a 4-byte prefix on every uplink frame, tag in
 * the leading nibble. A frame is accepted iff gcc == (vcc + 1) mod 2^28;
 * frames with a wrong count or no count are refused. */
#define GS_TCP_GCC_PREFIX_BYTES 4
#define GS_TCP_GCC_TAG          0xA0u /* leading nibble, tested under GS_TCP_GCC_TAG_MASK */
#define GS_TCP_GCC_TAG_MASK     0xF0u
#define GS_TCP_GCC_MAX          0x0FFFFFFFu /* 28-bit window, modular wrap */
#define GS_TCP_GCC_MSGID_MASK   0x3FFFu     /* message id out of the first two bytes */
#define GS_TCP_BARE_SEEN_MAX    8           /* msgids the no-count refusal event names
                                             * once per boot                          */
#define GS_TCP_VCC_ROW_SECS     5u          /* GS_TCP_VCC_TLM period; SEND_VCC and
                                             * resync send extra rows                 */

/** Max flag-file path length (env ORRERY_LINK_CONTACT_FILE) */
#define GS_TCP_FLAG_PATH_MAX 256

/** \} */

/* --------------------------------------------------------------------------
 */

/**
 * Downlink backlog: bounded FIFO of whole packets, one ring per telemetry client.
 */
#define GS_TCP_TX_SLOTS 8

typedef struct
{
    uint16 Len;  /* bytes queued in Data; 0 = slot free                     */
    uint16 Sent; /* bytes already handed to the socket (frame resumes here) */
    uint8  Data[CFE_MISSION_SB_MAX_SB_MSG_SIZE];
} GS_TCP_TxSlot_t;

typedef struct
{
    int  Fd;      /* -1 = slot free                                        */
    int  Backlog; /* bytes of a partially received packet (uplink only)    */
    uint8 Partial[CFE_MISSION_SB_MAX_SB_MSG_SIZE];

    /* Telemetry clients only. */
    GS_TCP_TxSlot_t TxQ[GS_TCP_TX_SLOTS];
    uint16          TxHead;       /* next slot to drain                      */
    uint16          TxTail;       /* next slot to fill                       */
    uint32          TxQueueHigh;  /* deepest backlog seen, in packets        */
    uint32          TxQueueDrops; /* whole rows dropped because it was full  */

    uint32 TxPackets; /* CCSDS packets streamed to this client (downlink)  */
    uint32 RxPackets; /* CCSDS packets injected from this client (uplink)  */
    uint32 RxBadCount;
} GS_TCP_Client_t;

typedef struct
{
    CFE_SB_PipeId_t TlmPipe;
    CFE_SB_PipeId_t EvtPipe;  /* event messages                             */
    CFE_SB_PipeId_t HotPipe;  /* bsk_link's per-step rows                    */
    CFE_SB_PipeId_t CmdPipe;  /* GS_TCP_CMD and GS_TCP_RESYNC                */

    /* Resolved ports (env override or compiled default); all logs and binds use these. */
    uint16   TlmPort;     /* from ORRERY_TLM_PORT or default */
    uint16   CmdPort;     /* from ORRERY_CMD_PORT or default */

    int      TlmListenFd; /* GS_TCP_TLM_PORT: writes only   */
    int      CmdListenFd; /* GS_TCP_CMD_PORT: reads only    */
    uint32   TlmClientCount;
    uint32   CmdClientCount;
    uint32   ConnectCount;
    uint32   RxTotalCount;      /* commands injected onto the SB (all peers) */
    uint32   RxBadTotal;
    uint32   StrayDownlinkRxBytes; /* bytes written to the telemetry port: ignored */
    uint32   DropNoClientCount;    /* telemetry dropped with no downlink peer  */

    /* --- ground contact: enforced only after the first contact row arrives.
     */
    bool     ContactSeen;    /* first contact row received                  */
    bool     ContactVisible; /* latest row: in contact (valid once ContactSeen) */
    uint64   ContactDark;    /* latest row's no-contact reason (0 LINK / 1 horizon / 2 margin) */
    bool     Bypass;         /* force-link debug override                   */
    uint8    BypassSource;   /* 0=enforce default 1=boot env 2=flag file     */
    char     FlagPath[GS_TCP_FLAG_PATH_MAX]; /* env ORRERY_LINK_CONTACT_FILE    */
    time_t   LastFlagCheck;  /* flag file is re-read at ~1 Hz                */
    time_t   LastBlackout;   /* rate-limits the refused-uplink event         */
    uint32   ContactRows;    /* contact rows read off the bus                 */
    uint32   ContactDrops;      /* telemetry packets dropped out of contact      */
    uint32   UplinkRefused;  /* command frames refused out of contact         */
    uint32   BlackoutCount;  /* transitions to loss of signal, this boot      */

    /* --- ground command count; RESYNC is exempt by msgid. */
    uint32 Vcc;              /* last count accepted                          */
    uint32 GccPrefixed;      /* frames with a count read                     */
    uint32 GccAccepted;      /* frames with a count accepted                 */
    uint32 GccRejected;      /* frames refused: count was not vcc+1          */
    uint32 GccBare;          /* frames refused for carrying no count         */
    uint32 StationNext;      /* modelled station count: +1 per frame written */
    uint32 GccStation;       /* no-count refusals                            */
    uint32 GccLost;          /* counted frames refused: out of window        */
    uint32 GccLast;          /* newest count read, refused or not            */
    uint32 GccLastBad;       /* count of the newest refusal                  */
    uint16 GccLastBadMsgId;  /* ... and its message id                       */
    uint16 GccResyncs;       /* resyncs granted                              */
    uint32 GccMetAtBoot;     /* MET when this boot opened the window         */
    uint32 GccRowSecs;       /* MET-seconds of the last VCC_TLM row          */
    bool   GccStampBeat;     /* the "first counted frame" event was sent     */
    uint8  BareSeenCount;    /* how many msgids the refusal event named      */
    uint16 BareSeenMsgIds[GS_TCP_BARE_SEEN_MAX];

    GS_TCP_Client_t TlmClients[GS_TCP_MAX_CLIENTS];
    GS_TCP_Client_t CmdClients[GS_TCP_MAX_CLIENTS];
} GS_TCP_AppData_t;

extern GS_TCP_AppData_t GS_TCP_AppData;

/**
 * \brief Application entry point (startup table: GS_TCP_AppMain). */
void GS_TCP_AppMain(void);

#endif /* GS_TCP_APP_H */
