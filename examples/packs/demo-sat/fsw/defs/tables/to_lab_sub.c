/*
 * demo-sat's to_lab subscriptions: what reaches the ground through orrery's radio.
 * demo_acs's message IDs are literal: a table builds with to_lab's include path only.
 */

#include "cfe_tbl_filedef.h"
#include "cfe_sb_api_typedefs.h"
#include "to_lab_tbl.h"
#include "cfe_msgids.h"
#include "to_lab_msgids.h"

TO_LAB_Subs_t Subscriptions = {
    .Subs = {
        {CFE_SB_MSGID_WRAP_VALUE(TO_LAB_HK_TLM_MID), {0, 0}, 4},
        {CFE_SB_MSGID_WRAP_VALUE(CFE_ES_HK_TLM_MID), {0, 0}, 4},
        {CFE_SB_MSGID_WRAP_VALUE(CFE_EVS_HK_TLM_MID), {0, 0}, 4},
        {CFE_SB_MSGID_WRAP_VALUE(CFE_TIME_HK_TLM_MID), {0, 0}, 4},
        {CFE_SB_MSGID_WRAP_VALUE(CFE_EVS_LONG_EVENT_MSG_MID), {0, 0}, 32},
        {CFE_SB_MSGID_WRAP_VALUE(0x08D0), {0, 0}, 4}, /* DEMO_ACS_SENSOR_MID */
        {CFE_SB_MSGID_WRAP_VALUE(0x08D2), {0, 0}, 4}, /* DEMO_ACS_WHEEL_CMD_MID */
        {CFE_SB_MSGID_WRAP_VALUE(0x08D4), {0, 0}, 4}, /* DEMO_IO_ATTITUDE_MID */
        {CFE_SB_MSGID_RESERVED, {0, 0}, 0},
    }};

CFE_TBL_FILEDEF(Subscriptions, TO_LAB.Subscriptions, TO Lab Sub Tbl, to_lab_sub.tbl)
