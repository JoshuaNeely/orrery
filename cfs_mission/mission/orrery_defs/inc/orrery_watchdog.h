/*
 * The flight computer's hardware watchdog, as HS sees it through the PSP watchdog calls the
 * hs build maps here. The world keeps the timer in simulated time: bsk_link reports the state
 * ahead of every step ack, and the world resets the processor when an enabled watchdog goes
 * unserviced for its timeout.
 */
#ifndef ORRERY_WATCHDOG_H
#define ORRERY_WATCHDOG_H

#include "common_types.h"

/* What bsk_link reports to the world: little-endian, as the world reads it (sim/watchdog.py). */
typedef struct
{
    uint32 Enabled;
    uint32 TimeoutMs; /* milliseconds of simulated time */
    uint32 Services;  /* services since boot */
} ORRERY_WatchdogState_t;

void   ORRERY_Watchdog_Set(uint32 TimeoutMs);
uint32 ORRERY_Watchdog_Get(void);
void   ORRERY_Watchdog_Enable(void);
void   ORRERY_Watchdog_Disable(void);
void   ORRERY_Watchdog_Service(void);

/* A consistent enough copy for the report: each word is read atomically. */
void ORRERY_Watchdog_Read(ORRERY_WatchdogState_t *State);

#endif /* ORRERY_WATCHDOG_H */
