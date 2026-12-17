/*
 * fcs table layouts and the bounds their validators hold.
 *
 * The layouts mirror FCS/GainsTable and FCS/LimitsTable in fcs.xml and sim/fsw_tables.py;
 * the bounds mirror sim/fsw_tables.py (tests/test_fsw_tables.py fails on any drift).
 * Images are raw little-endian structs behind the cFE file and table headers.
 */
#ifndef FCS_TBL_H
#define FCS_TBL_H

#include "common_types.h"

#define FCS_GAINS_TBL_NAME      "Gains"
#define FCS_GAINS_TBL_FILE      "/cf/fcs_gains.tbl"
#define FCS_LIMITS_TBL_NAME     "Limits"
#define FCS_LIMITS_TBL_FILE     "/cf/fcs_limits.tbl"

/* Gains: 0 < Kp <= FCS_TBL_KP_MAX on every axis [N m per rad/s]. */
#define FCS_TBL_KP_MAX 2000.0

/* Limits: 0 < WheelLimit <= max [rad/s]; beats, ages, burn caps and slew bounds within their ranges. */
#define FCS_TBL_WHEEL_LIMIT_MAX   10000.0
#define FCS_TBL_STALL_BEATS_MIN   1
#define FCS_TBL_STALL_BEATS_MAX   60
#define FCS_TBL_ONBOARD_AGE_MAX   60
#define FCS_TBL_BURN_FORCE_MAX_N  10000.0
#define FCS_TBL_BURN_DURATION_MAX_S 86400.0
#define FCS_TBL_SLEW_DONE_MAX_DEG 180.0
#define FCS_TBL_SLEW_RATE_MAX_DPS 10.0
#define FCS_TBL_SLEW_TIMEOUT_MAX_S 86400.0
#define FCS_TBL_SLEW_REARM_MAX_DEG 180.0

/* FCS.Gains: rate-damping gain, torque = -Kp * omega. */
typedef struct
{
    double Kp[3]; /* per-axis proportional gain [N m per rad/s] */
} __attribute__((packed)) FCS_GainsTbl_t;

/* FCS.Limits: supervisor trip points and burn caps. */
typedef struct
{
    double WheelLimit;       /* per-wheel |speed| that trips ENABLED -> SAFE [rad/s]        */
    uint32 SensorStallBeats; /* housekeeping requests without a new sensor frame before SAFE */
    uint32 OnboardMaxAge;    /* sensor frames an onboard snapshot stays usable             */
    double BurnMaxForceN;    /* largest BURN force accepted [N]                            */
    double BurnMaxDurationS; /* longest BURN duration accepted [s]                         */
    double SlewDoneDeg;      /* attitude error under which a slew is complete [deg]        */
    double SlewDoneRateDps;  /* rate error under which a slew is complete [deg/s]          */
    double SlewTimeoutS;     /* time off the reference before NOT_CONVERGING [s]           */
    double SlewRearmDeg;     /* error past SlewDoneDeg that ends a completed slew [deg]    */
} __attribute__((packed)) FCS_LimitsTbl_t;

_Static_assert(sizeof(FCS_GainsTbl_t) == 24, "Gains table drift vs fcs.xml");
_Static_assert(sizeof(FCS_LimitsTbl_t) == 64, "Limits table drift vs fcs.xml");

#endif /* FCS_TBL_H */
