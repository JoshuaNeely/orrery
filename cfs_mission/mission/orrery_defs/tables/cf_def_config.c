/************************************************************************
 * NASA Docket No. GSC-18,447-1, and identified as “CFS CFDP (CF)
 * Application version 3.0.0”
 *
 * Copyright (c) 2019 United States Government as represented by the
 * Administrator of the National Aeronautics and Space Administration.
 * All Rights Reserved.
 *
 * Licensed under the Apache License, Version 2.0 (the "License"); you may
 * not use this file except in compliance with the License. You may obtain
 * a copy of the License at http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 ************************************************************************/

/**
 * @file
 *  The CF Application default configuration table, with orrery's class 2 timers.
 *
 *  tick_sch wakes CF ten times a second of host time. A sender waits ORRERY_CF_ACK_TIMER_S
 *  (5 s plus twice the scenario's longest round trip) for each ACK and tries 12 times,
 *  and a receiver NAKs as often up to 12 times, so a class 2 transfer rides out a link
 *  outage of a minute or more; a transaction with no PDU for ORRERY_CF_INACTIVITY_S is
 *  abandoned. codegen/emit_tables.py writes the values into orrery_tables.h.
 */
#include "cfe.h"
#include "cfe_tbl_filedef.h"
#include "cf_tbldefs.h"
#include "cf_msgids.h"
#include "orrery_tables.h"

CF_ConfigTable_t CF_config_table = {
    10, /* ticks_per_second */
    16384, /* max number of bytes per wakeup to calculate r2 recv file CRC */
    25, /* local entity id */
    {      /* channel configuration for CF_NUM_CHANNELS */
      {
          /* channel 0 */
          5,             /* max number of outgoing messages per wakeup */
          5,             /* max number of rx messages per wakeup */
          ORRERY_CF_ACK_TIMER_S, /* ACK timer */
          ORRERY_CF_NAK_TIMER_S, /* NAK timer */
          ORRERY_CF_INACTIVITY_S, /* inactivity timer */
          ORRERY_CF_ACK_LIMIT, /* ACK limit */
          ORRERY_CF_NAK_LIMIT, /* NAK limit */
          CF_CH0_RX_MID, /* input message id */
          CF_CH0_TX_MID, /* output message id */
          16,            /* input pipe depth */
          {              /* polling directory configuration for CF_MAX_POLLING_DIR_PER_CHAN */
            {
                /* polling directory 0 */
                5,               /* interval seconds */
                25,              /* priority */
                CF_CFDP_CLASS_2, /* class to send */
                23,              /* destination entity id */
                "/cf/poll_dir",  /* source directory */
                "./poll_dir",    /* destination directory */
                0                /* polling directory enable flag (1 = enabled) */
            },
            {
                0 /* zero fill unused polling directory slots */
            } },
          "",            /* throttle sem, empty string means no throttle */
          1,             /* dequeue enable flag (1 = enabled) */
          .move_dir = "" /* If not empty, will attempt move instead of delete on TX file complete */
      }, {                /* channel 1 */
        5,             /* max number of outgoing messages per wakeup */
        5,             /* max number of rx messages per wakeup */
        ORRERY_CF_ACK_TIMER_S, /* ack timer */
        ORRERY_CF_NAK_TIMER_S, /* nak timer */
        ORRERY_CF_INACTIVITY_S, /* inactivity timer */
        ORRERY_CF_ACK_LIMIT, /* ack limit */
        ORRERY_CF_NAK_LIMIT, /* nak limit */
        CF_CH1_RX_MID, /* input message id */
        CF_CH1_TX_MID, /* output message id */
        16,            /* input pipe depth */
        {              /* polling directory configuration for CF_MAX_POOLING_DIR_PER_CHAN */
          {
              0 /* zero fill unused polling directory slots */
          } },
        "", /* throttle sem, empty string means no throttle */
        1,  /* dequeue enable flag (1 = enabled) */
        .move_dir = "" } },
    480, /* outgoing_file_chunk_size */
    "/cf/tmp", /* temporary file directory */
    "/cf/fail", /* Stores failed tx file for "polling directory" */
};
CFE_TBL_FILEDEF(CF_config_table, CF.config_table, CF config table, cf_def_config.tbl)
