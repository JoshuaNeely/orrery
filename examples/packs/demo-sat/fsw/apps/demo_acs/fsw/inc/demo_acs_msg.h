/* demo_acs message layouts; offsets in mapping.toml are bytes into each payload. */
#ifndef DEMO_ACS_MSG_H
#define DEMO_ACS_MSG_H

#include "cfe.h"

#define DEMO_ACS_WHEELS 3

typedef struct
{
    double OmegaB[3];                   /* body rate [rad/s], offset 0 */
    float  WheelSpeed[DEMO_ACS_WHEELS]; /* wheel speeds [rad/s], offset 24 */
    uint32 Frame;                       /* step number, offset 36 */
} DEMO_ACS_Sensor_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    DEMO_ACS_Sensor_Payload_t Payload;
} DEMO_ACS_SensorTlm_t;

typedef struct
{
    double TorqueNm[DEMO_ACS_WHEELS]; /* motor torque per wheel [N m], offset 0 */
} DEMO_ACS_WheelCmd_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t   TelemetryHeader;
    DEMO_ACS_WheelCmd_Payload_t Payload;
} DEMO_ACS_WheelCmdTlm_t;

typedef struct
{
    uint32 Frame;
    uint32 Spare;
} DEMO_ACS_StepDone_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t   TelemetryHeader;
    DEMO_ACS_StepDone_Payload_t Payload;
} DEMO_ACS_StepDoneTlm_t;

typedef struct
{
    CFE_MSG_CommandHeader_t CommandHeader;
} DEMO_ACS_WakeupCmd_t;

#endif /* DEMO_ACS_MSG_H */
