/*
 * EPS.Shed layout and the bounds its validator holds.
 *
 * The layout mirrors EPS/ShedTable in eps.xml and sim/fsw_tables.py; the bounds mirror
 * sim/fsw_tables.py (tests/test_fsw_tables.py fails on any drift).
 */
#ifndef EPS_TBL_H
#define EPS_TBL_H

#include "common_types.h"

#define EPS_SHED_TBL_NAME "Shed"
#define EPS_SHED_TBL_FILE "/cf/eps_shed.tbl"

/* Switch slots (BSK_LINK_MAX_SWITCHES). */
#define EPS_TBL_SWITCHES 8

#define EPS_TBL_ARM_TIMEOUT_MAX_S 600.0
#define EPS_TBL_PERSIST_MIN       1
#define EPS_TBL_PERSIST_MAX       3600

/* EPS.Shed: per switch slot, the shed order and the state-of-charge thresholds. */
typedef struct
{
    double ArmTimeoutS;                       /* seconds an ARM stays valid                    */
    double ShedBelowSoc[EPS_TBL_SWITCHES];    /* shed below this state of charge [0-1]         */
    double RestoreAboveSoc[EPS_TBL_SWITCHES]; /* close a shed switch above this; 0 = ground    */
    uint32 ShedEnable;                        /* 1 = load shedding on at boot                  */
    uint32 ShedPersistFrames;                 /* frames below a threshold before the shed      */
    uint32 ShedPriority[EPS_TBL_SWITCHES];    /* 1 sheds first; 0 never                        */
    uint32 CutoffRestore;                     /* 1 = restore cutoff-opened switches unshed     */
} __attribute__((packed)) EPS_ShedTbl_t;

_Static_assert(sizeof(EPS_ShedTbl_t) == 180, "Shed table drift vs eps.xml");

#endif /* EPS_TBL_H */
