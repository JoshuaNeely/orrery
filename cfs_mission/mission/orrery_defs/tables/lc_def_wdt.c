/*
 * LC watchpoint definition table: the vehicle's fault-protection watchpoints on
 * FCS_MON_TLM, generated into orrery_tables.h from registry/fault_protection.toml.
 * Offsets come from the FcsMonTlm_t mirror, so the table follows the packet layout.
 */
#include <stddef.h>

#include "cfe_tbl_filedef.h"
#include "cfe_sb_api_typedefs.h"
#include "lc_platform_cfg.h"
#include "lc_msgdefs.h"
#include "lc_tbl.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
#include "orrery_tables.h"

#define ORRERY_LC_WP(Type, Oper, Field, Member, Value)                                 \
    {                                                                                  \
        .DataType = (Type), .OperatorID = (Oper),                                      \
        .MessageID          = CFE_SB_MSGID_WRAP_VALUE(FCS_MON_TLM_MID),                \
        .WatchpointOffset   = offsetof(FcsMonTlm_t, Payload.Field),                    \
        .BitMask            = LC_BITMASK_NONE, .ComparisonValue.Member = (Value),      \
        .ResultAgeWhenStale = 0, .CustomFuncArgument = 0                               \
    }

#define ORRERY_LC_WP_UNUSED                                                            \
    {                                                                                  \
        .DataType = LC_DATA_WATCH_NOT_USED, .OperatorID = LC_OPER_NONE,                \
        .MessageID = CFE_SB_MSGID_RESERVED, .WatchpointOffset = 0,                     \
        .BitMask = LC_BITMASK_NONE, .ComparisonValue.Unsigned32 = 0,                   \
        .ResultAgeWhenStale = 0, .CustomFuncArgument = 0                               \
    }

/* sim/fault_protection.py packs ground images with this layout. */
_Static_assert(sizeof(LC_WDTEntry_t) == 28, "LC_WDTEntry_t differs from sim/fault_protection.py");
_Static_assert(offsetof(LC_WDTEntry_t, ComparisonValue) == 16, "LC_WDTEntry_t layout drift");
_Static_assert(offsetof(FcsMonTlm_t, Payload) == 16, "monitor header differs from sim/fault_protection.py");

CFE_TBL_FileDef_t CFE_TBL_FileDef = {"LC_WDT", LC_APP_NAME "." LC_WDT_TABLENAME, "LC watchpoint definition table",
                                     "lc_def_wdt.tbl", (sizeof(LC_WDTEntry_t) * LC_MAX_WATCHPOINTS)};

LC_WDTEntry_t LC_WDT[LC_MAX_WATCHPOINTS] = {ORRERY_LC_WATCHPOINTS};

_Static_assert(sizeof((LC_WDTEntry_t[]){ORRERY_LC_WATCHPOINTS}) == sizeof(LC_WDT),
               "orrery_tables.h must list every watchpoint slot");
