/* SC message IDs from the mission topic map (eds/cfe-topicids.xml), using upstream's numbers.
 * Overrides the default sc_msgid_values.h so apps/sc stays unmodified.
 */
#ifndef ORRERY_SC_MSGID_VALUES_H
#define ORRERY_SC_MSGID_VALUES_H

#include "cfe_core_api_base_msgids.h"
#include "sc_topicids.h"
#include "orrery_msgids.h"

/* sc_msgids.h builds SC_CMD_MID, SC_SEND_HK_MID, SC_WAKEUP_MID and SC_HK_TLM_MID from these.
 * An unlisted command MID token fails the build. */
#define CFE_PLATFORM_SC_TLM_MIDVAL(x) CFE_PLATFORM_TLM_TOPICID_TO_MIDV(CFE_MISSION_SC_##x##_TOPICID)

#define CFE_PLATFORM_SC_CMD_MIDVAL(x) SC_ORRERY_CMD_MID_##x

#define SC_ORRERY_CMD_MID_CMD     CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_CMD_TOPICID)
#define SC_ORRERY_CMD_MID_SEND_HK CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_SEND_HK_TOPICID)
#define SC_ORRERY_CMD_MID_WAKEUP  CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_WAKEUP_TOPICID)

#endif /* ORRERY_SC_MSGID_VALUES_H */
