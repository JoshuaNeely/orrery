/*
 * fcs: flight control system. Applies rate-damping torque (-Kp * body rate) to
 * every sensor frame, runs the burn quota and the wheel/stall supervisor, and
 * acks every processed frame with BSK_LINK_STEP_ACK_TLM for the lockstep driver.
 * The loop starts DISABLED; ground enables it over the uplink (see fcs.xml).
 * Gains and limits come from the FCS.Gains and FCS.Limits tables (fcs_tbl.h).
 */

#ifndef FCS_APP_H
#define FCS_APP_H

#include "cfe.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
#include "fcs_tbl.h"

/** Command/data pipe depth (1 Hz sensor frames + a handful of commands). */
#define FCS_PIPE_DEPTH 8

/** SB receive timeout in ms. */
#define FCS_SB_TIMEOUT 500

/** Number of control axes. */
#define FCS_AXES 3

/** Registered tables, in handle order. */
#define FCS_TBL_GAINS  0
#define FCS_TBL_LIMITS 1
#define FCS_TBL_COUNT  2

/** Half-tick tolerance (s) so float rounding cannot close a burn quota one frame early. */
#define FCS_BURN_CLOSE_GUARD_S 0.05

/** Nominal thrust time per forwarded burn frame [s]: one simulation control period. */
#define FCS_BURN_TICK_S 1.0

typedef enum
{
    FCS_MODE_DISABLED = 0,
    FCS_MODE_ENABLED  = 1,
    FCS_MODE_SAFE     = 2 /* supervisor latch: loop stopped until ground recovers */
} FCS_Mode_t;

/* Control modes and their owners; values match the fcs.xml enumeration. */
#define FCS_CONTROL_MODE_POINTING        1 /* torque on the wheels  */
#define FCS_CONTROL_MODE_STATION_KEEPING 2 /* force on the thrusters */
#define FCS_OWNER_ONBOARD       1
#define FCS_OWNER_GROUND    2

typedef struct
{
    CFE_SB_PipeId_t Pipe;

    FCS_Mode_t Mode;

    /* Copies of the active tables, refreshed when table services report an update. */
    CFE_TBL_Handle_t TblHandles[FCS_TBL_COUNT];
    FCS_GainsTbl_t   Gains;
    FCS_LimitsTbl_t  Limits;

    /* Frame-stamped ENABLE/DISABLE, applied on PendingAuthFrame. */
    uint8  PendingMode;      /* FCS_Mode_t to enter */
    uint64 PendingAuthFrame;
    uint8  PendingAuthValid;

    /* Frame-stamped SET_CONTROL_MODE control-mode handover. SAFE and DISABLE keep it;
     * a simulation restart clears it. */
    uint8  PendingControlMode;       /* FCS_CONTROL_MODE_POINTING or FCS_CONTROL_MODE_STATION_KEEPING */
    uint8  PendingControlModeOwner;  /* FCS_OWNER_ONBOARD or FCS_OWNER_GROUND   */
    uint64 PendingControlModeFrame;
    uint8  PendingControlModeValid;

    uint32 CommandCounter;
    uint32 CommandErrorCounter;
    uint32 SensorFramesReceived;
    uint32 SensorFramesBadLen;   /* counted, never fatal */
    uint32 TorqueCommandsIssued;
    uint32 StepAcksIssued;       /* lockstep acks (every frame)               */
    uint32 StepAckFailCount;     /* failed ack publishes; the sim will hang  */
    uint32 StepAckResends;       /* re-acks of an already-processed frame    */
    uint64 LastFrameNumber;      /* highest frame this boot; a lower frame
                                  * means the simulation restarted           */
    uint32 TorquePublishFailCount;
    uint32 BurnPublishFailCount;

    double LastSimTimeS;
    double LastTorqueB[FCS_AXES];

    /* Supervisor: latest onboard snapshot. OnboardFrame is the sensor-frame
     * watermark of that snapshot (age in frames). */
    uint32 OnboardFramesReceived;
    uint32 OnboardBadLen;
    uint64 OnboardFrame;
    double OnboardWheelSpeeds[FCS_AXES];
    double OnboardSunCosine;
    uint32 ModeTrips; /* ENABLED -> SAFE transitions this boot */

    /* Stall watchdog: watermark at the last HK wake and wakes since it moved.
     * Trips only from ENABLED and latches SAFE. */
    uint64 StallLastFrame;
    uint32 SensorSilenceBeats;

    /* Burn quota, timed in sim time from the newest frame at acceptance.
     * BurnSeq is the onboard burn id (wire BurnId, HK LastBurnId). */
    uint8  BurnActive; /* 1 while a quota is open                    */
    double BurnForceN;
    double BurnDurationS;
    double BurnAxisB[FCS_AXES]; /* unit, normalized at acceptance      */
    double BurnStartSimTimeS;
    uint64 BurnSeq;
    uint32 BurnFramesForwarded; /* cumulative this boot         */
    double BurnImpulseReported;  /* force x nominal tick, summed */

    FcsHkTlm_t HkTlm;
} FCS_AppData_t;

extern FCS_AppData_t FCS_AppData;

void FCS_AppMain(void);

#endif /* FCS_APP_H */
