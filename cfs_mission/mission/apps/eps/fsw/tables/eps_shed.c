/* Default EPS.Shed image: values come from the vehicle's orrery_tables.h (codegen/emit_tables.py). */
#include "cfe_tbl_filedef.h"
#include "eps_tbl.h"
#include "orrery_tables.h"

EPS_ShedTbl_t EPS_Shed = {
    .ArmTimeoutS       = ORRERY_EPS_SHED_ARM_TIMEOUT_S,
    .ShedBelowSoc      = ORRERY_EPS_SHED_SHED_BELOW_SOC,
    .RestoreAboveSoc   = ORRERY_EPS_SHED_RESTORE_ABOVE_SOC,
    .ShedEnable        = ORRERY_EPS_SHED_SHED_ENABLE,
    .ShedPersistFrames = ORRERY_EPS_SHED_SHED_PERSIST_FRAMES,
    .ShedPriority      = ORRERY_EPS_SHED_SHED_PRIORITY,
    .CutoffRestore     = ORRERY_EPS_SHED_CUTOFF_RESTORE,
};

CFE_TBL_FILEDEF(EPS_Shed, EPS.Shed, EPS load shedding, eps_shed.tbl)
