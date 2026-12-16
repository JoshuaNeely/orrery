/*
 * cam: camera payload commanding. Validates SET_CONFIG and SNAP, keeps the
 * commanded state, and forwards each accepted command to the simulation via
 * bsk_link. The confirmed device state comes back on BSK_LINK/CamState; cam
 * never waits on it, so imaging never blocks lockstep.
 *
 * Commands: CAM_CMD (FC 0 NOOP, FC 2 SNAP; FC 1 is unassigned), CAM_SET_CONFIG
 * (shutter, camera id, render rate), CAM_SEND_HK.
 */

#ifndef CAM_APP_H
#define CAM_APP_H

#include "cfe.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"

/** Command/data pipe depth (1 Hz sensor frames + a handful of commands). */
#define CAM_PIPE_DEPTH 8

/** SB receive timeout in ms. */
#define CAM_SB_TIMEOUT 500

/** Upper render-rate bound for SET_CONFIG, seconds; zero or negative is always refused. */
#define CAM_RENDER_RATE_MAX 3600.0

typedef struct
{
    CFE_SB_PipeId_t Pipe;

    /* Commanded state; CameraId 0 means no SET_CONFIG accepted this boot. */
    uint8  Shutter;          /* last commanded (1 open)        */
    uint8  CameraId;         /* 0 = never configured this boot */
    double RenderRateCmd;    /* last commanded image interval [s] */

    uint32 CommandCounter;
    uint32 CommandErrorCounter;
    uint32 ConfigFramesForwarded;  /* accepted configs sent to the sim  */
    uint32 ConfigFwdFailCount;     /* failed config publishes          */
    uint32 SnapshotsCmds;          /* accepted SNAP triggers           */

    /* Image counts reported by others: RECORDED by the simulation (CamState),
     * STORED by bsk_link in /cf/img (CamStorage), TRANSFERRED by CF. */
    uint64 FramesRecorded;
    uint64 FilesStored;
    uint64 FilesTransferred; /* CF EOT: files sent successfully */

    /* Stamp for forwarded configs, from the latest sensor frame. */
    double LastSimTimeS;
    uint64 LastFrame;

    CamHkTlm_t HkTlm;
} CAM_AppData_t;

extern CAM_AppData_t CAM_AppData;

void CAM_AppMain(void);

#endif /* CAM_APP_H */
