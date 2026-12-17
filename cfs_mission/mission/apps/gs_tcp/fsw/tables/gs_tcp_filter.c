/* Default GS_TCP.Filter image: values come from the vehicle's orrery_tables.h (codegen/emit_tables.py). */
#include "cfe_tbl_filedef.h"
#include "gs_tcp_tbl.h"
#include "orrery_tables.h"

GS_TCP_FilterTbl_t GS_TCP_Filter = {
    .MsgId = ORRERY_GS_TCP_FILTER_MSG_ID,
    .Every = ORRERY_GS_TCP_FILTER_EVERY,
};

CFE_TBL_FILEDEF(GS_TCP_Filter, GS_TCP.Filter, GS_TCP downlink packet filter, gs_tcp_flt.tbl)
