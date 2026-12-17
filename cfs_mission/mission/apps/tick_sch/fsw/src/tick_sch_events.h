/* tick_sch event IDs. Numbers are stable: COSMOS decodes them by number. */
#ifndef TICK_SCH_EVENTS_H
#define TICK_SCH_EVENTS_H

#define TICK_SCH_INIT_INF_EID     1 /* app initialized                                  */
#define TICK_SCH_NOOP_INF_EID     2 /* NOOP acknowledged                                */
#define TICK_SCH_RESET_INF_EID    3 /* counters reset                                   */
#define TICK_SCH_CMD_ERR_EID      4 /* bad function code, length or MsgId               */
#define TICK_SCH_PIPE_ERR_EID     5 /* pipe or subscribe failure at init                */
#define TICK_SCH_TBL_ERR_EID      6 /* table register, load or address failure          */
#define TICK_SCH_TBL_REJECT_EID   7 /* table image refused: names the row and the field */
#define TICK_SCH_TBL_UPDATE_EID   8 /* new schedule in force                            */
#define TICK_SCH_SEND_ERR_EID     9 /* the bus refused a scheduled message (once per row) */
#define TICK_SCH_RESTART_INF_EID 10 /* sim time stepped back: schedule restarted        */

#endif /* TICK_SCH_EVENTS_H */
