/* cf_tcp: CFDP transport bridge between CF's channel PDUs and one ground socket.

   Each CF TX/RX SB message is one PDU. On the socket each PDU is framed as a
   4-byte big-endian length (covering stream id and PDU), a 4-byte stream id
   (value 1), then the raw PDU. CFDP reliability belongs to CF; this app only
   moves bytes and refuses any frame whose length disagrees.
*/
#ifndef CF_TCP_APP_H
#define CF_TCP_APP_H

#include "cfe.h"
#include "orrery_tables.h"

/* One ground connection at a time; a second client is refused. */
#define CF_TCP_MAX_CLIENTS      1

/* SB receive timeout (ms), so the socket is serviced while the bus is idle. */
#define CF_TCP_SB_TIMEOUT       100

/* Inbound segments injected per sensor frame: CF reads this many from its channel
 * pipe on the frame's wakeup (orrery_tables.h), so an upload burst cannot overflow
 * the pipe; held segments wait in the socket buffer under TCP flow control. */
#define CF_TCP_INJECT_BUDGET    ORRERY_CF_MAX_RX_PER_WAKEUP

/* Pipe depth, and the per-MsgId limit on CF's channel 0 output: about two wakeups'
 * PDUs, leaving room for the sensor frames that renew the uplink budget. */
#define CF_TCP_PIPE_DEPTH       50
#define CF_TCP_TX_LIMIT         46

/* Listener port; the env override lets several spacecraft share one host. */
#define CF_TCP_DEFAULT_PORT     5060
#define CF_TCP_PORT_ENV         "ORRERY_CF_PORT"

/* Mission framing rule: 4-byte length, 4-byte stream id, then the PDU. */
#define CF_TCP_LEN_BYTES        4
#define CF_TCP_ID_BYTES         4
#define CF_TCP_STREAM_ID        1u
#define CF_TCP_PDU_MAX          1024 /* CF_MAX_PDU_SIZE is 512 */

/* One accepted ground connection and its partial-read state. */
typedef struct
{
    int      Fd;
    uint32   RxPdus;         /* well-framed segments handed to the bus        */
    uint32   RxDropCount;    /* malformed or oversized segments refused       */
    uint64   RxPartial;      /* bytes buffered mid-segment (framing record)  */
    uint32   RxThrottle;     /* frames that held segments back: pipe pacing   */
    uint32   RxInjected;     /* segments handed to the bus since this frame   */
    bool     RxThrottled;    /* this frame's pipe budget is spent             */
    uint8    Rx[CF_TCP_LEN_BYTES + CF_TCP_ID_BYTES + CF_TCP_PDU_MAX];
    uint32   RxLen;          /* bytes currently held in Rx                    */
    uint32   RxWant;         /* total bytes the open segment needs            */
    bool     Used;
} CF_TCP_Client_t;

typedef struct
{
    CFE_SB_PipeId_t Pipe;
    int             ListenFd;
    CF_TCP_Client_t Client[CF_TCP_MAX_CLIENTS];

    uint32 TxPdus;           /* CF PDUs written to the socket                 */
    uint32 TxLinkDownDrops;  /* PDUs dropped because nobody was connected     */
    uint32 TxOversizeDrops;  /* PDUs dropped for exceeding CF_TCP_PDU_MAX     */
    uint32 TxErrCount;       /* socket writes that failed after connect       */
    uint32 ConnectCount;     /* ground peers accepted since boot              */
    uint32 LinkEvents;       /* up/down transitions, for event throttling */
} CF_TCP_AppData_t;

extern CF_TCP_AppData_t CF_TCP_AppData;

#endif /* CF_TCP_APP_H */
