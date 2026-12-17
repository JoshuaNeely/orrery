/*
 * The flight computer's local clock: the simulation time of the newest world frame.
 * cFE TIME latches this clock in place of the host clock (cpu1/install_custom.cmake), so
 * MET holds still between frames and through a pause. bsk_link is the only writer.
 */
#ifndef ORRERY_SIM_CLOCK_H
#define ORRERY_SIM_CLOCK_H

#include "common_types.h"
#include "osapi.h"

/** Set the clock to a frame's simulation time [s]; a negative, NaN or out-of-range value is ignored. */
void ORRERY_SimClock_Set(double SimTimeS);

/** Read the clock; cFE TIME's latch, linked in place of CFE_PSP_GetTime. */
void ORRERY_SimClock_Latch(OS_time_t *LocalTime);

#endif /* ORRERY_SIM_CLOCK_H */
