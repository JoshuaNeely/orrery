/* demo_acs message ids: the mission's own, chosen clear of cFE and the lab apps. */
#ifndef DEMO_ACS_MSGIDS_H
#define DEMO_ACS_MSGIDS_H

#define DEMO_ACS_SENSOR_MID    0x08D0 /* body rate and wheel speeds, read by demo_io */
#define DEMO_ACS_WAKEUP_MID    0x18D1 /* demo_io: read the devices for one control step */
#define DEMO_ACS_WHEEL_CMD_MID 0x08D2 /* one motor torque per wheel */
#define DEMO_ACS_STEP_DONE_MID 0x08D3 /* the control step is done */

#endif /* DEMO_ACS_MSGIDS_H */
