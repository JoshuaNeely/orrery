/* Default PAYLOAD.Targets image: values come from the vehicle's orrery_tables.h (codegen/emit_tables.py). */
#include "cfe_tbl_filedef.h"
#include "payload_tbl.h"
#include "orrery_tables.h"

PAYLOAD_TargetsTbl_t PAYLOAD_Targets = {
    .MaxErrorDeg = ORRERY_PAYLOAD_TARGETS_MAX_ERROR_DEG,
    .MaxCollectS = ORRERY_PAYLOAD_TARGETS_MAX_COLLECT_S,
    .TargetCount = ORRERY_PAYLOAD_TARGETS_TARGET_COUNT,
    .ModeId      = ORRERY_PAYLOAD_TARGETS_MODE_ID,
};

CFE_TBL_FILEDEF(PAYLOAD_Targets, PAYLOAD.Targets, PAYLOAD ground targets, payload_tg.tbl)
