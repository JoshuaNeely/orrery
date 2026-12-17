/* Default FCS.Momentum image: values come from the vehicle's orrery_tables.h (codegen/emit_tables.py). */
#include "cfe_tbl_filedef.h"
#include "fcs_tbl.h"
#include "orrery_tables.h"

FCS_MomentumTbl_t FCS_Momentum = {
    .BdotGain            = ORRERY_FCS_MOMENTUM_BDOT_GAIN,
    .DetumbleExitRateDps = ORRERY_FCS_MOMENTUM_DETUMBLE_EXIT_RATE_DPS,
    .DetumbleExitFrames  = ORRERY_FCS_MOMENTUM_DETUMBLE_EXIT_FRAMES,
    .UnloadEnable        = ORRERY_FCS_MOMENTUM_UNLOAD_ENABLE,
    .UnloadGain          = ORRERY_FCS_MOMENTUM_UNLOAD_GAIN,
    .UnloadStopNms       = ORRERY_FCS_MOMENTUM_UNLOAD_STOP_NMS,
    .UnloadTargetNms     = ORRERY_FCS_MOMENTUM_UNLOAD_TARGET_NMS,
};

CFE_TBL_FILEDEF(FCS_Momentum, FCS.Momentum, FCS detumble and unloading, fcs_momentum.tbl)
