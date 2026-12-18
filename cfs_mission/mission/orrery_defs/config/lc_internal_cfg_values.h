/*
 * LC platform values for the orrery flight computer: the LC defaults, with its tables and
 * state kept in the critical data store, so a processor reset resumes the fault protection
 * the ground left in force.
 */
#ifndef ORRERY_LC_INTERNAL_CFG_VALUES_H
#define ORRERY_LC_INTERNAL_CFG_VALUES_H

#define LC_INTERNAL_CFGVAL(x) DEFAULT_LC_##x

#define LC_SAVE_TO_CDS

#endif /* ORRERY_LC_INTERNAL_CFG_VALUES_H */
