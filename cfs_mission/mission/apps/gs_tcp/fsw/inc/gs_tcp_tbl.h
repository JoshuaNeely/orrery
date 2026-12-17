/*
 * GS_TCP.Filter layout and the bounds its validator holds.
 *
 * Each rule names a telemetry MsgId and sends one packet in Every; Every 0 holds that
 * packet back. A MsgId with no rule passes every packet. The layout mirrors
 * GS_TCP/FilterTable in gs_tcp.xml and sim/fsw_tables.py.
 */
#ifndef GS_TCP_TBL_H
#define GS_TCP_TBL_H

#include "common_types.h"

#define GS_TCP_FILTER_TBL_NAME "Filter"
#define GS_TCP_FILTER_TBL_FILE "/cf/gs_tcp_flt.tbl"

/* Packet rules (sim/fsw_tables.py FILTER_SLOTS). */
#define GS_TCP_FILTER_SLOTS 16

#define GS_TCP_FILTER_MSGID_MAX 0xFFFFu
#define GS_TCP_FILTER_EVERY_MAX 65535u

typedef struct
{
    uint32 MsgId[GS_TCP_FILTER_SLOTS]; /* telemetry MsgId value; 0 = unused rule */
    uint32 Every[GS_TCP_FILTER_SLOTS]; /* send one packet in Every; 0 = none     */
} __attribute__((packed)) GS_TCP_FilterTbl_t;

_Static_assert(sizeof(GS_TCP_FilterTbl_t) == 8 * GS_TCP_FILTER_SLOTS, "Filter table drift vs gs_tcp.xml");

#endif /* GS_TCP_TBL_H */
