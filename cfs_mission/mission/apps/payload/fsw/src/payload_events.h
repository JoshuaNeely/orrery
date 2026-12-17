/* payload event IDs. Numbers are stable: COSMOS and the debrief decode them by number. */
#ifndef PAYLOAD_EVENTS_H
#define PAYLOAD_EVENTS_H

#define PAYLOAD_INIT_INF_EID     1  /* app initialized                                   */
#define PAYLOAD_NOOP_INF_EID     2  /* NOOP acknowledged                                 */
#define PAYLOAD_RESET_INF_EID    3  /* counters reset                                    */
#define PAYLOAD_CMD_ERR_EID      4  /* bad function code, length or MsgId                */
#define PAYLOAD_PIPE_ERR_EID     5  /* pipe or subscribe failure at init                 */
#define PAYLOAD_TBL_ERR_EID      6  /* table register, load or address failure           */
#define PAYLOAD_TBL_REJECT_EID   7  /* table image refused                               */
#define PAYLOAD_TBL_UPDATE_EID   8  /* new PAYLOAD.Targets in force                      */
#define PAYLOAD_COLLECT_INF_EID  9  /* collection started                                */
#define PAYLOAD_REFUSE_ERR_EID   10 /* COLLECT refused: names the reason                 */
#define PAYLOAD_STOP_INF_EID     11 /* collection stopped: names the reason              */
#define PAYLOAD_PRODUCT_INF_EID  12 /* product written to /cf/products                   */
#define PAYLOAD_PRODUCT_ERR_EID  13 /* product not written                               */
#define PAYLOAD_DOWNLINK_INF_EID 14 /* product gone from /cf/products: its data freed    */
#define PAYLOAD_FULL_ERR_EID     15 /* storage full                                      */

#endif /* PAYLOAD_EVENTS_H */
