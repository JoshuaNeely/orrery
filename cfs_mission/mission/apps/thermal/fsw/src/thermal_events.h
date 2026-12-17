/* thermal event IDs. Numbers are stable: COSMOS and the debrief decode them by number. */
#ifndef THERMAL_EVENTS_H
#define THERMAL_EVENTS_H

#define THERMAL_INIT_INF_EID       1 /* app initialized                                   */
#define THERMAL_NOOP_INF_EID       2 /* NOOP acknowledged                                 */
#define THERMAL_RESET_INF_EID      3 /* counters reset                                    */
#define THERMAL_CMD_ERR_EID        4 /* bad function code, length, heater or MsgId        */
#define THERMAL_PIPE_ERR_EID       5 /* pipe or subscribe failure at init                 */
#define THERMAL_TBL_ERR_EID        6 /* table register, load or address failure           */
#define THERMAL_TBL_REJECT_EID     7 /* table image refused: names the heater and field   */
#define THERMAL_TBL_UPDATE_EID     8 /* new THERMAL.Setpoints in force                    */
#define THERMAL_HEATER_INF_EID     9 /* thermostat asked eps to switch a heater           */
#define THERMAL_CONTROL_INF_EID   10 /* a heater went to AUTO or MANUAL                   */

#endif /* THERMAL_EVENTS_H */
