/*
 * The simulation clock cFE TIME latches (see orrery_sim_clock.h). It reads 0 until the
 * first frame and never moves except when bsk_link sets it.
 */
#include "orrery_sim_clock.h"

#define ORRERY_SIM_CLOCK_NS_PER_S 1000000000LL

/* Largest settable time [s]: about 292 years, the int64 nanosecond range. */
#define ORRERY_SIM_CLOCK_MAX_S 9.2e9

/* Nanoseconds of simulation time; written by bsk_link's reader, read by any task. */
static int64 ORRERY_SimClockNs = 0;

void ORRERY_SimClock_Set(double SimTimeS)
{
    if (!(SimTimeS >= 0.0 && SimTimeS < ORRERY_SIM_CLOCK_MAX_S))
    {
        return;
    }
    __atomic_store_n(&ORRERY_SimClockNs, (int64)(SimTimeS * (double)ORRERY_SIM_CLOCK_NS_PER_S + 0.5),
                     __ATOMIC_RELEASE);
}

void ORRERY_SimClock_Latch(OS_time_t *LocalTime)
{
    int64 Ns = __atomic_load_n(&ORRERY_SimClockNs, __ATOMIC_ACQUIRE);

    *LocalTime = OS_TimeAssembleFromNanoseconds(Ns / ORRERY_SIM_CLOCK_NS_PER_S, Ns % ORRERY_SIM_CLOCK_NS_PER_S);
}
