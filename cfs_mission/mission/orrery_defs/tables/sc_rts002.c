/*
 * SC RTS 2, boot after a processor reset: enable RTS 3 and 4, set LC active.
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
} ORRERY_RtsTable002_t;

ORRERY_RtsTable002_t SC_Rts002 = {.Bytes = ORRERY_SC_RTS2_BYTES};

CFE_TBL_FILEDEF(SC_Rts002, SC.RTS_TBL002, orrery RTS 2, sc_rts002.tbl)
