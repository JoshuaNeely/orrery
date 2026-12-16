/*
 * fcs: flight control system. Applies rate-damping torque (-Kp * body rate) to
 * every sensor frame, runs the burn quota and the wheel/stall supervisor, and
 * acks every processed frame with BSK_LINK_STEP_ACK_TLM for the lockstep driver.
 * The loop starts DISABLED; ground enables it over the uplink (see fcs.xml).
 */

#ifndef FCS_APP_H
#define FCS_APP_H

#include "cfe.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"

/** Command/data pipe depth (1 Hz sensor frames + a handful of commands). */
#define FCS_PIPE_DEPTH 8

/** SB receive timeout in ms. */
#define FCS_SB_TIMEOUT 500

/** Number of control axes. */
#define FCS_AXES 3

/** Gain sanity bound for SET_GAIN uploads (N m per rad/s). */
#define FCS_KP_MAX 2000.0

/** Wheel-supervisor trip threshold (95% of the 628 rad/s wheel spec) and upload bound, rad/s. */
#define FCS_WHEEL_LIMIT_DEFAULT 596.6
#define FCS_WHEEL_LIMIT_MAX     10000.0

/** Knowledge staleness bound, in sensor frames. */
#define FCS_ONBOARD_MAX_AGE 5

/** Housekeeping wakes without a new sensor frame before the stall trip; two tolerates one late wake. */
#define FCS_SENSOR_STALL_BEATS 2

/** FCS_BURN argument bounds. */
#define FCS_BURN_MAX_FORCE_N    100.0
#define FCS_BURN_MAX_DURATION_S 900.0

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
    double     Kp[FCS_AXES];

    /* Frame-stamped SET_GAIN, applied when the sensor watermark reaches
     * PendingApplyFrame. DISABLE or a SAFE trip clears it. */
    double PendingKp[FCS_AXES];
    uint64 PendingApplyFrame;
    uint8  PendingValid;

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

    /* Supervisor: latest onboard snapshot and its threshold. OnboardFrame is
     * the sensor-frame watermark of that snapshot (age in frames). */
    double WheelLimit;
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
