/*
 * HK copy table: the fields HK copies into OBC_SUMMARY_TLM (registry/summary.toml),
 * generated into orrery_tables.h by codegen/emit_tables.py with byte offsets from the
 * mission EDS. Rows past the generated ones stay zero, which HK reads as unused.
 */
#include "cfe.h"
#include "cfe_tbl_filedef.h"
#include "cfe_sb_api_typedefs.h"
#include "hk_tbl.h"
#include "orrery_tables.h"

#define ORRERY_HK_COPY(InMid, InOffset, OutMid, OutOffset, Bytes) \
    {CFE_SB_MSGID_WRAP_VALUE(InMid), (InOffset), CFE_SB_MSGID_WRAP_VALUE(OutMid), (OutOffset), (Bytes)}

HK_CopyTable_Array_t HK_CopyTable = ORRERY_HK_COPY_ENTRIES;

CFE_TBL_FILEDEF(HK_CopyTable, HK.CopyTable, HK copy table, hk_cpy_tbl.tbl)
