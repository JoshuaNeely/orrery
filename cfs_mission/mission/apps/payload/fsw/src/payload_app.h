/*
 * payload: runs the imaging instrument (see payload.xml). It starts and stops collection in
 * the simulation, holds collection to the target's pointing mode, writes each collection as
 * a product file under /cf/products and frees its data once the file is gone (CF deletes it
 * after the ground has it).
 *
 * Every simulation command carries the sensor frame its decision was taken on; the
 * simulation applies it at the boundary after the next frame.
 *
 * Commands: PAYLOAD_CMD (FC 0 NOOP, 1 RESET_COUNTERS, 2 STOP), PAYLOAD_COLLECT (target),
 * PAYLOAD_SEND_HK.
 */
#ifndef PAYLOAD_APP_H
#define PAYLOAD_APP_H

#include "cfe.h"
#include "payload_tbl.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"

/** Pipe depth: payload and guidance state per frame, ground commands and the HK request. */
#define PAYLOAD_PIPE_DEPTH 32

/** Products waiting for downlink. */
#define PAYLOAD_MAX_PRODUCTS 16

/** Frames a collection may run with no data before the app calls the instrument silent. */
#define PAYLOAD_SILENT_FRAMES 3u

#define PAYLOAD_PRODUCT_DIR "/cf/products"
#define PAYLOAD_PATH_LEN    64

/* HK State. */
#define PAYLOAD_STATE_IDLE       0u
#define PAYLOAD_STATE_COLLECTING 1u

/* PAYLOAD/HkTlm_Payload; field order mirrors payload.xml. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  State;
    uint8  Target;
    uint8  Pointed;
    uint8  Powered;
    uint8  FailedMask;
    uint8  TargetCount;
    uint32 CollectsStarted;
    uint32 CollectsRefused;
    uint32 PointingStops;
    uint32 ProductsWritten;
    uint32 ProductsDownlinked;
    uint32 ProductsPending;
    uint32 TargetsCrc;
    uint32 TargetsUpdates;
    double StoredBits;
    double CapacityBits;
    double StorageFillPercent;
    double DataRateBps;
    double AttErrorDeg;
    double LastProductBits;
} __attribute__((packed)) PAYLOAD_HkTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    PAYLOAD_HkTlm_Payload_t   Payload;
} PAYLOAD_HkTlm_t;

_Static_assert(sizeof(PAYLOAD_HkTlm_Payload_t) == 88, "HkTlm payload drift vs payload.xml");
_Static_assert(PAYLOAD_TBL_TARGETS == ORRERY_MAX_PARTITIONS, "PAYLOAD.Targets slots vs the storage wire");

/* PAYLOAD_COLLECT: one target, 1-based. */
typedef struct
{
    uint8 Target;
    uint8 Pad[7];
} __attribute__((packed)) PayloadCollect_Payload_t;

typedef struct
{
    CFE_MSG_CommandHeader_t  CommandHeader;
    PayloadCollect_Payload_t Payload;
} PayloadCollectCmd_t;

/* A product waiting for downlink: its file and the data it frees. */
typedef struct
{
    char   Path[PAYLOAD_PATH_LEN];
    uint32 Target;
    double Bits;
} PAYLOAD_Product_t;

typedef struct
{
    CFE_SB_PipeId_t      Pipe;
    CFE_TBL_Handle_t     TblHandle;
    PAYLOAD_TargetsTbl_t Targets;

    /* The newest payload and guidance state, and whether each has arrived. */
    BskPayloadState_Payload_t  State;
    BskGuidanceState_Payload_t Guidance;
    bool                       HaveState;
    bool                       HaveGuidance;

    /* The collection in progress: target, start time, partition fill at start. */
    uint32 Target;
    double StartS;
    double StartBits;
    uint32 SilentFrames;
    /* A stopped collection waits for the first state frame without data, then writes. */
    bool   Closing;
    uint64 StopFrame;

    PAYLOAD_Product_t Products[PAYLOAD_MAX_PRODUCTS];
    uint32            ProductSeq;
    bool              FullReported;

    BskPayloadCmdTlm_t Cmd;
    PAYLOAD_HkTlm_t    HkTlm;
} PAYLOAD_AppData_t;

extern PAYLOAD_AppData_t PAYLOAD_AppData;

void PAYLOAD_AppMain(void);

#endif /* PAYLOAD_APP_H */
