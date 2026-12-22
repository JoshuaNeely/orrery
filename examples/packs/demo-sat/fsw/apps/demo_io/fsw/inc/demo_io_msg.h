/* demo_io message layouts and ids: the mission's own, clear of cFE, the lab apps and demo_acs. */
#ifndef DEMO_IO_MSG_H
#define DEMO_IO_MSG_H

#include "cfe.h"

#define DEMO_IO_ATTITUDE_MID 0x08D4 /* the star tracker's latest attitude */

typedef struct
{
    uint32 Step;  /* the tracker's step count, offset 0 */
    uint32 Lines; /* attitude lines read, offset 4 */
    double Q[4];  /* body attitude quaternion, scalar first, offset 8 */
} DEMO_IO_Attitude_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t  TelemetryHeader;
    DEMO_IO_Attitude_Payload_t Payload;
} DEMO_IO_AttitudeTlm_t;

#endif /* DEMO_IO_MSG_H */
