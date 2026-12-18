/*
 * HS platform values for the orrery flight computer: the HS defaults, except that HS runs
 * only on its tick_sch wakeup, so its cycles and watchdog service follow simulated time and
 * a paused world triggers no action. The watchdog timeout is in milliseconds of simulated
 * time (orrery_watchdog.c); the aliveness dots and the CPU hogging check are off, and CPU
 * utilisation is reported but never acted on. HS resets without its host-time pause, in which
 * simulated time would run on with the watchdog unserviced.
 */
#ifndef ORRERY_HS_INTERNAL_CFG_VALUES_H
#define ORRERY_HS_INTERNAL_CFG_VALUES_H

#define HS_INTERNAL_CFGVAL(x) ORRERY_HS_##x

#define ORRERY_HS_WATCHDOG_TIMEOUT_VALUE              10000u
#define ORRERY_HS_POST_PROCESSING_DELAY               DEFAULT_HS_POST_PROCESSING_DELAY
#define ORRERY_HS_WAKEUP_TIMEOUT                      CFE_SB_PEND_FOREVER
#define ORRERY_HS_CPU_ALIVE_STRING                    DEFAULT_HS_CPU_ALIVE_STRING
#define ORRERY_HS_CPU_ALIVE_PERIOD                    DEFAULT_HS_CPU_ALIVE_PERIOD
#define ORRERY_HS_MAX_RESTART_ACTIONS                 DEFAULT_HS_MAX_RESTART_ACTIONS
#define ORRERY_HS_CMD_PIPE_DEPTH                      DEFAULT_HS_CMD_PIPE_DEPTH
#define ORRERY_HS_EVENT_PIPE_DEPTH                    DEFAULT_HS_EVENT_PIPE_DEPTH
#define ORRERY_HS_WAKEUP_PIPE_DEPTH                   DEFAULT_HS_WAKEUP_PIPE_DEPTH
#define ORRERY_HS_RESET_TASK_DELAY                    0
#define ORRERY_HS_STARTUP_SYNC_TIMEOUT                DEFAULT_HS_STARTUP_SYNC_TIMEOUT
#define ORRERY_HS_APPMON_DEFAULT_STATE                DEFAULT_HS_APPMON_DEFAULT_STATE
#define ORRERY_HS_EVENTMON_DEFAULT_STATE              HS_State_DISABLED
#define ORRERY_HS_ALIVENESS_DEFAULT_STATE             HS_State_DISABLED
#define ORRERY_HS_CPUHOG_DEFAULT_STATE                HS_State_DISABLED
#define ORRERY_HS_AMT_FILENAME                        DEFAULT_HS_AMT_FILENAME
#define ORRERY_HS_EMT_FILENAME                        DEFAULT_HS_EMT_FILENAME
#define ORRERY_HS_XCT_FILENAME                        DEFAULT_HS_XCT_FILENAME
#define ORRERY_HS_MAT_FILENAME                        DEFAULT_HS_MAT_FILENAME
#define ORRERY_HS_SYSTEM_MONITOR_DEVICE               DEFAULT_HS_SYSTEM_MONITOR_DEVICE
#define ORRERY_HS_SYSTEM_MONITOR_SUBSYSTEM_NAME       DEFAULT_HS_SYSTEM_MONITOR_SUBSYSTEM_NAME
#define ORRERY_HS_SYSTEM_MONITOR_SUBCHANNEL_NAME      DEFAULT_HS_SYSTEM_MONITOR_SUBCHANNEL_NAME
#define ORRERY_HS_CPU_UTILIZATION_CYCLES_PER_INTERVAL DEFAULT_HS_CPU_UTILIZATION_CYCLES_PER_INTERVAL
#define ORRERY_HS_CPU_UTILIZATION_MAX                 DEFAULT_HS_CPU_UTILIZATION_MAX
#define ORRERY_HS_UTIL_PER_INTERVAL_HOGGING           DEFAULT_HS_UTIL_PER_INTERVAL_HOGGING
#define ORRERY_HS_UTIL_HOGGING_TIMEOUT                DEFAULT_HS_UTIL_HOGGING_TIMEOUT
#define ORRERY_HS_UTIL_PEAK_NUM_INTERVAL              DEFAULT_HS_UTIL_PEAK_NUM_INTERVAL
#define ORRERY_HS_UTIL_AVERAGE_NUM_INTERVAL           DEFAULT_HS_UTIL_AVERAGE_NUM_INTERVAL
#define ORRERY_HS_MISSION_REV                         DEFAULT_HS_MISSION_REV

#endif /* ORRERY_HS_INTERNAL_CFG_VALUES_H */
