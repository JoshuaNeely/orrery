/*
 * eps: owns the PDU. It sends the ground's switch commands and the thermal app's heater
 * requests to the simulated PDU, sheds loads by EPS.Shed priority when the state of charge
 * falls below a switch's threshold, closes them above its restore threshold, and
 * reports the bus from BSK_LINK_PDU_STATE_TLM.
 *
 * Every PDU command carries the sensor frame its decision was taken on; the simulation
 * applies it at the boundary after the next frame.
 *
 * Commands: EPS_CMD (FC 0 NOOP, 1 RESET_COUNTERS, 2 SHED_ENABLE, 3 SHED_DISABLE),
 * EPS_SWITCH (OFF, ON, ARM), EPS_SWITCH_REQ (onboard), EPS_SEND_HK.
 */
#ifndef EPS_APP_H
#define EPS_APP_H

#include "cfe.h"
#include "eps_tbl.h"
#include "orrery_bus_msg.h"
#include "orrery_msgids.h"

/** Pipe depth: PDU state per frame, requests, ground commands and the HK request. */
#define EPS_PIPE_DEPTH 32

/** Frames a sent command has to show in PDU state before the shed logic acts on that switch. */
#define EPS_PENDING_FRAMES 5u

/* Switch states in housekeeping (EPS/HkTlm_Payload Switch<n>State). */
#define EPS_STATE_OFF     0u
#define EPS_STATE_ON      1u
#define EPS_STATE_SHED    2u
#define EPS_STATE_TRIPPED 3u

/* EPS/HkTlm_Payload; field order mirrors eps.xml. */
typedef struct
{
    uint8  CommandCounter;
    uint8  CommandErrorCounter;
    uint8  ShedEnable;
    uint8  Undervoltage;
    uint8  SwitchCount;
    uint8  ArmedSwitch;
    uint8  Spare[2];
    uint8  SwitchState[EPS_TBL_SWITCHES];
    uint32 ShedEvents;
    uint32 RestoreEvents;
    uint32 CutoffTrips;
    uint32 PduFrames;
    uint32 SwitchCommands;
    uint32 RequestsHonoured;
    uint32 RequestsRefused;
    uint32 ShedCrc;
    uint32 ShedUpdates;
    uint32 PduRefused;
    double BusVoltageV;
    double SocPercent;
    double NetPowerW;
    double SwitchCurrentA[EPS_TBL_SWITCHES];
} __attribute__((packed)) EPS_HkTlm_Payload_t;

typedef struct
{
    CFE_MSG_TelemetryHeader_t TelemetryHeader;
    EPS_HkTlm_Payload_t       Payload;
} EPS_HkTlm_t;

_Static_assert(sizeof(EPS_HkTlm_Payload_t) == 144, "HkTlm payload drift vs eps.xml");
_Static_assert(EPS_TBL_SWITCHES == ORRERY_MAX_SWITCHES, "EPS.Shed slots vs the PDU wire");

typedef struct
{
    CFE_SB_PipeId_t  Pipe;
    CFE_TBL_Handle_t TblHandle;
    EPS_ShedTbl_t    Shed;

    /* The newest PDU state, and whether one has arrived. */
    BskPduState_Payload_t Pdu;
    bool                  HavePdu;

    /* Per switch: held off by shedding, frames below its threshold, frame of the last command. */
    bool   HeldShed[EPS_TBL_SWITCHES];
    /* The undervoltage cutoff opened a held switch (EPS.Shed CutoffRestore). */
    bool   HeldByCutoff[EPS_TBL_SWITCHES];
    uint32 BelowFrames[EPS_TBL_SWITCHES];
    uint64 SentFrame[EPS_TBL_SWITCHES];
    bool   RequestRefusalReported[EPS_TBL_SWITCHES];

    /* Sim time of the ARM in HkTlm ArmedSwitch. */
    double ArmedAtS;

    BskPduCmdTlm_t PduCmd;
    EPS_HkTlm_t    HkTlm;
} EPS_AppData_t;

extern EPS_AppData_t EPS_AppData;

void EPS_AppMain(void);

#endif /* EPS_APP_H */
