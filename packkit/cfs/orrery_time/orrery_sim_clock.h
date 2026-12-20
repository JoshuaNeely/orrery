/*
 * The flight computer's local clock: the simulation time of the newest step. cFE TIME
 * latches it in place of the host clock (orrery_time.cmake), so MET does not move between
 * steps. orrery_link is the only writer.
 */
#ifndef ORRERY_SIM_CLOCK_H
#define ORRERY_SIM_CLOCK_H

#include "common_types.h"
#include "osapi.h"

/** Set the clock to a step's simulation time [s]; a negative, NaN or out-of-range value is ignored. */
void ORRERY_SimClock_Set(double SimTimeS);

/** Read the clock; cFE TIME's latch, linked in place of CFE_PSP_GetTime. */
void ORRERY_SimClock_Latch(OS_time_t *LocalTime);

#endif /* ORRERY_SIM_CLOCK_H */
