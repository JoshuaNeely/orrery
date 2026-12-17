/*
 * SC RTS 3, fault response: FCS_CMD SAFE.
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
} ORRERY_RtsTable003_t;

ORRERY_RtsTable003_t SC_Rts003 = {.Bytes = ORRERY_SC_RTS3_BYTES};

CFE_TBL_FILEDEF(SC_Rts003, SC.RTS_TBL003, orrery RTS 3, sc_rts003.tbl)
