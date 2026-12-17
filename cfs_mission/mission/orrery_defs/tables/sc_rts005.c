/*
 * SC RTS 5, response to a high body rate: FCS_CMD DETUMBLE.
 * The command images come from sim/fault_protection.py through orrery_tables.h.
 */
#include "cfe.h"
#include "cfe_tbl_filedef.h"

#include "sc_platform_cfg.h"
#include "orrery_tables.h"

typedef union
{
    uint8  Bytes[SC_RTS_BUFF_SIZE * 2];
    uint16 Words[SC_RTS_BUFF_SIZE];
} ORRERY_RtsTable005_t;

ORRERY_RtsTable005_t SC_Rts005 = {.Bytes = ORRERY_SC_RTS5_BYTES};

CFE_TBL_FILEDEF(SC_Rts005, SC.RTS_TBL005, orrery RTS 5, sc_rts005.tbl)
