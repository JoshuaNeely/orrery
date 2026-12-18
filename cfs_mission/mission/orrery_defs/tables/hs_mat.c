/*
 * HS message action table: an ES START_APP command per restartable app, with the boot fields
 * of its registry/apps.toml row, generated into orrery_tables.h. HS sends one when the app has
 * stopped running, which restarts an app ES has deleted.
 */
#include "cfe.h"
#include "hs_mission_cfg.h"
#include "hs_tbl.h"
#include "hs_tbldefs.h"
#include "cfe_tbl_filedef.h"
#include "cfe_es_msg.h"
#include "cfe_msgids.h"
#include "orrery_tables.h"

/* HS sends an action at most once per this many HS cycles. */
#define ORRERY_HS_ACTION_COOLDOWN 10

typedef union
{
    CFE_ES_StartAppCmd_t StartApp;
    HS_MATMsgBuf_t       MsgBuf;
} ORRERY_HS_Message_t;

typedef struct
{
    uint16              EnableState;
    uint16              Cooldown;
    ORRERY_HS_Message_t Message;
} ORRERY_HS_MATEntry_t;

_Static_assert(sizeof(ORRERY_HS_MATEntry_t) == sizeof(HS_MATEntry_t), "MAT entry layout differs from HS's");
_Static_assert(sizeof(CFE_ES_StartAppCmd_t) <= HS_MAX_MSG_ACT_SIZE, "START_APP does not fit a message action");
_Static_assert(ORRERY_HS_START_APPS_COUNT <= HS_MAX_MSG_ACT_TYPES, "more restarts than HS message actions");

/* ES adds the /cf mount and the .so extension to the module name. */
#define ORRERY_HS_START_APP(AppName, Module, EntryName, AppPriority, AppStack)                              \
    {                                                                                                       \
        .EnableState = HS_MATState_ENABLED, .Cooldown = ORRERY_HS_ACTION_COOLDOWN,                         \
        .Message.StartApp = {                                                                               \
            .CommandHeader = CFE_MSG_CMD_HDR_INIT(CFE_ES_CMD_MID, sizeof(CFE_ES_StartAppCmd_t),            \
                                                  CFE_ES_START_APP_CC, 0),                                  \
            .Payload       = {.Application     = AppName,                                                   \
                              .AppEntryPoint   = EntryName,                                                 \
                              .AppFileName     = Module,                                                    \
                              .StackSize       = (AppStack),                                                \
                              .ExceptionAction = CFE_ES_ExceptionAction_RESTART_APP,                        \
                              .Priority        = (AppPriority)},                                            \
        }                                                                                                   \
    }

ORRERY_HS_MATEntry_t HS_MsgActs_Tbl[HS_MAX_MSG_ACT_TYPES] = {ORRERY_HS_START_APPS};

CFE_TBL_FILEDEF(HS_MsgActs_Tbl, HS.MsgActs_Tbl, HS MsgActs Table, hs_mat.tbl)
