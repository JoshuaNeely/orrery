/*
 * thermal: heater thermostats. Each heater of THERMAL.Setpoints under AUTO control reads its
 * zone's gauge from BSK_LINK_THERMAL_STATE_TLM and asks eps to close the heater below LowC and
 * open it above HighC; in between it holds. eps owns the switch and may refuse.
 *
 * Commands: THERMAL_CMD (FC 0 NOOP, 1 RESET_COUNTERS), THERMAL_SET_CONTROL, THERMAL_SEND_HK.
 */
#ifndef THERMAL_APP_H
#define THERMAL_APP_H

#include "cfe.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"
#include "thermal_tbl.h"

/** Pipe depth: one gauge reading per gauge and the PDU state per frame, plus commands. */
#define THERMAL_PIPE_DEPTH 32

/** Frames between repeats of a request the PDU has not carried out. */
#define THERMAL_REREQUEST_FRAMES 10u

/* THERMAL/HkTlm_Payload; field order mirrors thermal.xml. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  HeaterCount;
    uint8  Spare;
    uint8  HeaterState[THERMAL_TBL_HEATERS];
    uint8  HeaterControl[THERMAL_TBL_HEATERS];
    uint32 Spare2;
    uint32 GaugeFrames;
    uint32 RequestsSent;
    uint32 SetpointsCrc;
    uint32 SetpointsUpdates;
    double ZoneTempC[THERMAL_TBL_HEATERS];
    double LowC[THERMAL_TBL_HEATERS];
    double HighC[THERMAL_TBL_HEATERS];
} __attribute__((packed)) THERMAL_HkTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    THERMAL_HkTlm_Payload_t   Payload;
} THERMAL_HkTlm_t;

_Static_assert(sizeof(THERMAL_HkTlm_Payload_t) == 128, "HkTlm payload drift vs thermal.xml");
_Static_assert(THERMAL_TBL_SWITCHES == ORRERY_MAX_SWITCHES, "THERMAL.Setpoints switch slots vs the PDU wire");
_Static_assert(THERMAL_TBL_HEATERS == ORRERY_MAX_HEATERS, "THERMAL.Setpoints heater slots");

typedef struct
{
    CFE_SB_PipeId_t        Pipe;
    CFE_TBL_Handle_t       TblHandle;
    THERMAL_SetpointsTbl_t Setpoints;

    /* The PDU's switch positions, and whether a PDU state has arrived. */
    uint64 OnMask;
    bool   HavePdu;

    /* Per heater: the position the thermostat wants (-1 undecided) and the frame of its last request. */
    int8   Wanted[THERMAL_TBL_HEATERS];
    uint64 RequestFrame[THERMAL_TBL_HEATERS];

    EpsSwitchReqCmd_t Request;
    THERMAL_HkTlm_t   HkTlm;
} THERMAL_AppData_t;

extern THERMAL_AppData_t THERMAL_AppData;

void THERMAL_AppMain(void);

#endif /* THERMAL_APP_H */
