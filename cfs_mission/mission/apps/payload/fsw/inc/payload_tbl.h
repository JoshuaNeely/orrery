/*
 * PAYLOAD.Targets layout and the bounds its validator holds.
 *
 * The layout mirrors PAYLOAD/TargetsTable in payload.xml and sim/fsw_tables.py.
 */
#ifndef PAYLOAD_TBL_H
#define PAYLOAD_TBL_H

#include "common_types.h"

#define PAYLOAD_TARGETS_TBL_NAME "Targets"
#define PAYLOAD_TARGETS_TBL_FILE "/cf/payload_tg.tbl"

/* Target slots, one storage partition each (BSK_LINK_MAX_PARTITIONS). */
#define PAYLOAD_TBL_TARGETS 8

#define PAYLOAD_TBL_ERROR_MAX_DEG   180.0
#define PAYLOAD_TBL_COLLECT_MAX_S   3600.0
#define PAYLOAD_TBL_MODE_MAX        255u

/* PAYLOAD.Targets: per target, the fcs pointing mode that points the boresight at it. */
typedef struct
{
    double MaxErrorDeg;                 /* collection runs within this attitude error [deg] */
    double MaxCollectS;                 /* longest collection before the app stops it [s]  */
    uint32 TargetCount;                 /* targets in use, from slot 0                      */
    uint32 ModeId[PAYLOAD_TBL_TARGETS]; /* pointing mode id, 1-based in scenario order      */
} __attribute__((packed)) PAYLOAD_TargetsTbl_t;

_Static_assert(sizeof(PAYLOAD_TargetsTbl_t) == 52, "Targets table drift vs payload.xml");

#endif /* PAYLOAD_TBL_H */
