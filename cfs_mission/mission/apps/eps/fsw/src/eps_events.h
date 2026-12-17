/* eps event IDs. Numbers are stable: COSMOS and the debrief decode them by number. */
#ifndef EPS_EVENTS_H
#define EPS_EVENTS_H

#define EPS_INIT_INF_EID        1  /* app initialized                                     */
#define EPS_NOOP_INF_EID        2  /* NOOP acknowledged                                   */
#define EPS_RESET_INF_EID       3  /* counters reset                                      */
#define EPS_CMD_ERR_EID         4  /* bad function code, length or MsgId                  */
#define EPS_PIPE_ERR_EID        5  /* pipe or subscribe failure at init                   */
#define EPS_TBL_ERR_EID         6  /* table register, load or address failure             */
#define EPS_TBL_REJECT_EID      7  /* table image refused: names the slot and the field   */
#define EPS_TBL_UPDATE_EID      8  /* new EPS.Shed in force                               */
#define EPS_SWITCH_INF_EID      9  /* switch command sent to the PDU                      */
#define EPS_SWITCH_ERR_EID      10 /* switch command refused                              */
#define EPS_SHED_INF_EID        11 /* LOAD SHED: a switch opened below its threshold      */
#define EPS_RESTORE_INF_EID     12 /* a shed switch closed above its restore threshold    */
#define EPS_CUTOFF_ERR_EID      13 /* the PDU reports an undervoltage cutoff              */
#define EPS_CUTOFF_INF_EID      14 /* the undervoltage cutoff released                    */
#define EPS_ARM_INF_EID         15 /* essential switch armed, or the arm expired          */
#define EPS_REQ_ERR_EID         16 /* onboard switch request refused                      */
#define EPS_SHED_MODE_INF_EID   17 /* load shedding enabled or disabled                   */

#endif /* EPS_EVENTS_H */
