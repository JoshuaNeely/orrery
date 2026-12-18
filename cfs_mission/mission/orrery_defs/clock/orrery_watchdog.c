/*
 * The watchdog state HS sets and services (see orrery_watchdog.h). Nothing here counts
 * time: the world expires the watchdog against simulated time.
 */
#include "orrery_watchdog.h"

static uint32 ORRERY_WatchdogEnabled   = 0;
static uint32 ORRERY_WatchdogTimeoutMs = 0;
static uint32 ORRERY_WatchdogServices  = 0;

void ORRERY_Watchdog_Set(uint32 TimeoutMs)
{
    __atomic_store_n(&ORRERY_WatchdogTimeoutMs, TimeoutMs, __ATOMIC_RELEASE);
}

uint32 ORRERY_Watchdog_Get(void)
{
    return __atomic_load_n(&ORRERY_WatchdogTimeoutMs, __ATOMIC_ACQUIRE);
}

void ORRERY_Watchdog_Enable(void)
{
    __atomic_store_n(&ORRERY_WatchdogEnabled, 1u, __ATOMIC_RELEASE);
}

void ORRERY_Watchdog_Disable(void)
{
    __atomic_store_n(&ORRERY_WatchdogEnabled, 0u, __ATOMIC_RELEASE);
}

void ORRERY_Watchdog_Service(void)
{
    __atomic_add_fetch(&ORRERY_WatchdogServices, 1u, __ATOMIC_ACQ_REL);
}

void ORRERY_Watchdog_Read(ORRERY_WatchdogState_t *State)
{
    State->Enabled   = __atomic_load_n(&ORRERY_WatchdogEnabled, __ATOMIC_ACQUIRE);
    State->TimeoutMs = __atomic_load_n(&ORRERY_WatchdogTimeoutMs, __ATOMIC_ACQUIRE);
    State->Services  = __atomic_load_n(&ORRERY_WatchdogServices, __ATOMIC_ACQUIRE);
}
