/*
 * SC RTS 1, boot after a power-on reset: enable RTS 3 and 4, set LC active.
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
} ORRERY_RtsTable001_t;

ORRERY_RtsTable001_t SC_Rts001 = {.Bytes = ORRERY_SC_RTS1_BYTES};

CFE_TBL_FILEDEF(SC_Rts001, SC.RTS_TBL001, orrery RTS 1, sc_rts001.tbl)
