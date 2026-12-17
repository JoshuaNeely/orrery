/*
 * DS packet filter table: the packets each recorder file keeps, generated into
 * orrery_tables.h by codegen/emit_tables.py. A filter {file, DS_BY_COUNT, 1, Every, 0}
 * keeps one packet in Every.
 */
#include "cfe_tbl_filedef.h"
#include "cfe_sb_api_typedefs.h"
#include "ds_platform_cfg.h"
#include "ds_tbl.h"
#include "ds_msg.h"
#include "orrery_tables.h"

#define ORRERY_DS_KEEP(File, Every) {(File), DS_BY_COUNT, 1, (Every), 0}

DS_FilterTable_t DS_FilterTable = {
    .Descriptor = "orrery recorder",
#ifdef ORRERY_DS_FILTERS
    .Packet = ORRERY_DS_FILTERS,
#endif
};

CFE_TBL_FILEDEF(DS_FilterTable, DS.FILTER_TBL, DS packet filter table, ds_filter_tbl.tbl)
