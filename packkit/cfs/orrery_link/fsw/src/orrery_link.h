/*
 * orrery_link: a cFS app that flies a mission's own flight software against orrery's world
 * over the link contract (docs/link-contract.md), driven by orrery_link.map.
 */
#ifndef ORRERY_LINK_H
#define ORRERY_LINK_H

#include "cfe.h"
#include "orrery_link_map.h"

#define ORRERY_LINK_CONTRACT     1
#define ORRERY_LINK_MAP_PATH     "/cf/orrery_link.map"
#define ORRERY_LINK_MAP_MAX      65536
#define ORRERY_LINK_PIPE_DEPTH   32
#define ORRERY_LINK_PIPE_NAME    "ORRERY_LINK_PIPE"
#define ORRERY_LINK_FRAME_MAX    65536
#define ORRERY_LINK_POLL_MS      1
#define ORRERY_LINK_DRAIN_MAX    256
#define ORRERY_LINK_EVENT_EVERY  1000
#define ORRERY_LINK_SEND_TIMEOUT 1000
#define ORRERY_LINK_TIME_TOL_S   0.001
#define ORRERY_LINK_DEVICE_WAIT_MS 2000

/* Contract frame sizes (docs/link-contract.md). */
#define ORRERY_LINK_SENSOR_BYTES    40
#define ORRERY_LINK_STEP_BYTES      16
#define ORRERY_LINK_ACK_BYTES       24
#define ORRERY_LINK_CMD_BYTES       40
#define ORRERY_LINK_HELLO_BYTES     40
#define ORRERY_LINK_ACTUATORS_BYTES 288
#define ORRERY_LINK_DEVFAULTS_BYTES 536
#define ORRERY_LINK_DEVFAULTS_MAX   32
#define ORRERY_LINK_DEVTRACE_HEAD   16
#define ORRERY_LINK_DEVTRACE_MAX    65536
#define ORRERY_LINK_ACK_MODE_NONE   255

#define ORRERY_LINK_FLAG_WHEELS    1
#define ORRERY_LINK_FLAG_THRUSTERS 2
#define ORRERY_LINK_FLAG_RODS      4

/* Event ids. */
#define ORRERY_LINK_INIT_INF_EID    1
#define ORRERY_LINK_MAP_ERR_EID     2
#define ORRERY_LINK_ZMQ_ERR_EID     3
#define ORRERY_LINK_STEP_INF_EID    4
#define ORRERY_LINK_TIME_INF_EID    5
#define ORRERY_LINK_FRAME_ERR_EID   6
#define ORRERY_LINK_STRAY_ERR_EID   7
#define ORRERY_LINK_SEND_ERR_EID    8
#define ORRERY_LINK_RESTART_INF_EID 9
#define ORRERY_LINK_SB_ERR_EID      10
#define ORRERY_LINK_DEVICE_ERR_EID  11
#define ORRERY_LINK_DEVICE_INF_EID  12

/** Storage for one message the link app builds: header plus the largest payload. */
typedef union
{
    CFE_SB_Buffer_t Buffer;
    uint8           Bytes[sizeof(CFE_MSG_TelemetryHeader_t) + sizeof(CFE_MSG_CommandHeader_t) + OL_MAX_PAYLOAD];
} ORRERY_LINK_Message_t;

typedef struct
{
    OL_Map_t Map;

    void *Context;
    void *Sub;
    void *Push;

    CFE_SB_PipeId_t Pipe;

    ORRERY_LINK_Message_t Msgs[OL_MAX_MSGS];
    ORRERY_LINK_Message_t Wakes[OL_MAX_WAKES];

    /* The step: the newest frame number seen, the open step (0: none), the last acked. */
    uint64 SeenFrame;
    uint64 OpenStep;
    uint64 AckedStep;
    double OpenTimeS;
    double SensorTimeS;
    uint64 SensorFrame;
    uint8  LastAck[ORRERY_LINK_ACK_BYTES];

    /* Commands gathered for the open step. */
    double Torque[OL_TORQUE_AXES];
    double Wheels[OL_MAX_WHEELS];
    double Thrusters[OL_MAX_THRUSTERS];
    double Rods[OL_MAX_RODS];
    bool   TorqueTouched;
    uint32 GroupsTouched;

    /* Devices: their inputs as the frames left them, and the open step's wait on them. */
    bool   Devices;
    double DevIn[OL_MAX_DEV_INS];
    double DevOut[OL_MAX_DEV_OUTS];
    uint8  DevWritten[OL_MAX_DEV_OUTS];
    bool   EndSeen;
    int64  WaitSinceMs;
    bool   WaitReported;
    uint8  Trace[ORRERY_LINK_DEVTRACE_HEAD + ORRERY_LINK_DEVTRACE_MAX];

    bool ClockLinked;
    bool TimeFollowing;

    uint32 FramesReceived;
    uint32 StepsRun;
    uint32 AcksSent;
    uint32 AckResends;
    uint32 Malformed;
    uint32 Refused;
    uint32 SendFailures;
    uint32 TimeSyncs;
} ORRERY_LINK_Data_t;

extern ORRERY_LINK_Data_t ORRERY_LINK_Data;

void ORRERY_LINK_Main(void);

#endif /* ORRERY_LINK_H */
