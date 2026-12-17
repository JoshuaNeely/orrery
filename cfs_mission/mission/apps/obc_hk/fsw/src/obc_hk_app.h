/*
 * obc_hk: OBC health and status, built only from traffic on the software bus.
 * It never reads truth or another app's memory: a silent producer shows up as
 * frozen fields and climbing ages.
 *
 * Commands: OBC_HK_CMD (FC 0 NOOP), OBC_HK_SEND_HK (1 Hz scheduler tick).
 */

#ifndef OBC_HK_APP_H
#define OBC_HK_APP_H

#include "cfe.h"
#include "orrery_bus_msg.h"
#include "orrery_equipment_types.h" /* installed-equipment bit numbers (generated) */
#include "orrery_msgids.h"

/** Subscription pipe depth (1 Hz frames on several MsgIds + commands). */
#define OBC_HK_PIPE_DEPTH 12

/** SB receive timeout in ms. */
#define OBC_HK_SB_TIMEOUT 500

typedef struct
{
    CFE_SB_PipeId_t Pipe;

    uint8 CommandCounter;
    uint8 CommandErrorCounter;

    /* Counts of packets this app saw on the bus. */
    uint32 SensorFramesSeen;
    uint32 OnboardFramesSeen;
    uint32 TorquePacketsSeen;
    uint32 BadLenCount; /* packets with a size the schema rejects */
    uint32 UnknownMsgIdCount; /* packets on a MsgId this app does not handle */

    /* Freshest bus reports, mirrored for the HK image. */
    double LastSensorSimTimeS;
    double LastOnboardSimTimeS;
    double WheelSpeeds[ORRERY_MAX_WHEELS];
    double SunCosine;
    double MagFieldNormT;
    uint8  FcsMode;
    uint32 FcsTorquesIssued;

    /* Latest frame per source; HK ages are (newest - this source), 0 = never seen. */
    uint64 LastFrameSensor;
    uint64 LastFrameOnboard;
    uint64 LastFrameEquipment;

    ObcHkTlm_t HkTlm;
} OBC_HK_AppData_t;

extern OBC_HK_AppData_t OBC_HK_AppData;

void OBC_HK_AppMain(void);

#endif /* OBC_HK_APP_H */
