/*
 * SC RTS 6, response to high wheel momentum: FCS_CMD UNLOAD_START.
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
} ORRERY_RtsTable006_t;

ORRERY_RtsTable006_t SC_Rts006 = {.Bytes = ORRERY_SC_RTS6_BYTES};

CFE_TBL_FILEDEF(SC_Rts006, SC.RTS_TBL006, orrery RTS 6, sc_rts006.tbl)
