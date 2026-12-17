/*
 * THERMAL.Setpoints layout and the bounds its validator holds.
 *
 * The layout mirrors THERMAL/SetpointsTable in thermal.xml and sim/fsw_tables.py; the bounds
 * mirror sim/fsw_tables.py (tests/test_fsw_tables.py fails on any drift).
 */
#ifndef THERMAL_TBL_H
#define THERMAL_TBL_H

#include "common_types.h"

#define THERMAL_SETPOINTS_TBL_NAME "Setpoints"
#define THERMAL_SETPOINTS_TBL_FILE "/cf/thermal_sp.tbl"

/* Heater slots, and the switch slots a heater may name. */
#define THERMAL_TBL_HEATERS  4
#define THERMAL_TBL_SWITCHES 8

#define THERMAL_TBL_TEMP_MIN_C -100.0
#define THERMAL_TBL_TEMP_MAX_C 150.0
#define THERMAL_TBL_GAUGE_MAX  255

/* THERMAL.Setpoints: per heater slot, the band, the PDU switch, the gauge and the control. */
typedef struct
{
    double LowC[THERMAL_TBL_HEATERS];    /* close the heater below this [deg C] */
    double HighC[THERMAL_TBL_HEATERS];   /* open the heater above this [deg C]  */
    uint32 Switch[THERMAL_TBL_HEATERS];  /* PDU switch slot, 1-based; 0 unused   */
    uint32 GaugeId[THERMAL_TBL_HEATERS]; /* gauge the thermostat reads           */
    uint32 Control[THERMAL_TBL_HEATERS]; /* 1 AUTO at boot, 0 MANUAL             */
} __attribute__((packed)) THERMAL_SetpointsTbl_t;

_Static_assert(sizeof(THERMAL_SetpointsTbl_t) == 112, "Setpoints table drift vs thermal.xml");

#endif /* THERMAL_TBL_H */
