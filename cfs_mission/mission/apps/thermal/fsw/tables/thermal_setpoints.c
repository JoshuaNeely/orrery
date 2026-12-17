/* Default THERMAL.Setpoints image: values come from the vehicle's orrery_tables.h (codegen/emit_tables.py). */
#include "cfe_tbl_filedef.h"
#include "orrery_tables.h"
#include "thermal_tbl.h"

THERMAL_SetpointsTbl_t THERMAL_Setpoints = {
    .LowC    = ORRERY_THERMAL_SETPOINTS_LOW_C,
    .HighC   = ORRERY_THERMAL_SETPOINTS_HIGH_C,
    .Switch  = ORRERY_THERMAL_SETPOINTS_SWITCH,
    .GaugeId = ORRERY_THERMAL_SETPOINTS_GAUGE_ID,
    .Control = ORRERY_THERMAL_SETPOINTS_CONTROL,
};

CFE_TBL_FILEDEF(THERMAL_Setpoints, THERMAL.Setpoints, THERMAL heater thermostats, thermal_sp.tbl)
