/*
 * LC actionpoint definition table: one actionpoint per fault-protection rule, generated
 * into orrery_tables.h from registry/fault_protection.toml. A failing actionpoint starts
 * its SC RTS, which sends FCS_CMD SAFE.
 */
#include <stddef.h>

#include "cfe_tbl_filedef.h"
#include "cfe_evs_extern_typedefs.h"
#include "lc_platform_cfg.h"
#include "lc_msgdefs.h"
#include "lc_tbl.h"
#include "orrery_tables.h"

/* LC sends this many of each actionpoint event before filtering them. */
#define ORRERY_LC_AP_EVENT_LIMIT 5

#define ORRERY_LC_AP(State, Rts, Fails, EventId, Text, ...)                            \
    {                                                                                  \
        .DefaultState = (State), .MaxPassiveEvents = ORRERY_LC_AP_EVENT_LIMIT,         \
        .MaxPassFailEvents = ORRERY_LC_AP_EVENT_LIMIT,                                 \
        .MaxFailPassEvents = ORRERY_LC_AP_EVENT_LIMIT, .RTSId = (Rts),                 \
        .MaxFailsBeforeRTS = (Fails), .RPNEquation = {__VA_ARGS__},                    \
        .EventType = CFE_EVS_EventType_ERROR, .EventID = (EventId), .EventText = Text   \
    }

#define ORRERY_LC_AP_UNUSED                                                            \
    {                                                                                  \
        .DefaultState = LC_APSTATE_NOT_USED, .MaxPassiveEvents = 0,                    \
        .MaxPassFailEvents = 0, .MaxFailPassEvents = 0, .RTSId = 0,                    \
        .MaxFailsBeforeRTS = 0, .RPNEquation = {0}, .EventType = 0, .EventID = 0,      \
        .EventText = ""                                                                \
    }

/* sim/fault_protection.py packs ground images with this layout. */
_Static_assert(sizeof(LC_ADTEntry_t) == 84, "LC_ADTEntry_t differs from sim/fault_protection.py");
_Static_assert(offsetof(LC_ADTEntry_t, EventText) == 52, "LC_ADTEntry_t layout drift");

CFE_TBL_FileDef_t CFE_TBL_FileDef = {"LC_ADT", LC_APP_NAME "." LC_ADT_TABLENAME, "LC actionpoint definition table",
                                     "lc_def_adt.tbl", (sizeof(LC_ADTEntry_t) * LC_MAX_ACTIONPOINTS)};

LC_ADTEntry_t LC_ADT[LC_MAX_ACTIONPOINTS] = {ORRERY_LC_ACTIONPOINTS};

_Static_assert(sizeof((LC_ADTEntry_t[]){ORRERY_LC_ACTIONPOINTS}) == sizeof(LC_ADT),
               "orrery_tables.h must list every actionpoint slot");
