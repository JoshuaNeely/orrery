/* Default FCS.Gains image: values come from the vehicle's orrery_tables.h (codegen/emit_tables.py). */
#include "cfe_tbl_filedef.h"
#include "fcs_tbl.h"
#include "orrery_tables.h"

FCS_GainsTbl_t FCS_Gains = {
    .Kp = ORRERY_FCS_GAINS_KP,
};

CFE_TBL_FILEDEF(FCS_Gains, FCS.Gains, FCS rate-damping gains, fcs_gains.tbl)
