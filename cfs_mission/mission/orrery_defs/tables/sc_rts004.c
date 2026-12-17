/*
 * SC RTS 4, command-loss response: FCS_CMD SAFE.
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
} ORRERY_RtsTable004_t;

ORRERY_RtsTable004_t SC_Rts004 = {.Bytes = ORRERY_SC_RTS4_BYTES};

CFE_TBL_FILEDEF(SC_Rts004, SC.RTS_TBL004, orrery RTS 4, sc_rts004.tbl)
