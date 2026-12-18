/*
 * Tables kept in the critical data store: a processor reset or an app restart recovers the
 * image last activated, and a power-on reset, which clears the store, loads the default file.
 */
#ifndef ORRERY_CRITICAL_TBL_H
#define ORRERY_CRITICAL_TBL_H

#include <stdbool.h>

#include "cfe.h"

/*
 * Register a critical table; sets *Recovered when the store held its image, and otherwise
 * loads File. Returns CFE_SUCCESS, or the failed registration's or load's status.
 */
static inline CFE_Status_t ORRERY_CriticalTblRegister(CFE_TBL_Handle_t *Handle, const char *Name, size_t Size,
                                                      CFE_TBL_CallbackFuncPtr_t Validate, const char *File,
                                                      bool *Recovered)
{
    CFE_Status_t Status = CFE_TBL_Register(Handle, Name, Size, CFE_TBL_OPT_DEFAULT | CFE_TBL_OPT_CRITICAL, Validate);

    *Recovered = (Status == CFE_TBL_INFO_RECOVERED_TBL);
    if (*Recovered)
    {
        return CFE_SUCCESS;
    }
    if (Status != CFE_SUCCESS && Status != CFE_TBL_WARN_NOT_CRITICAL)
    {
        return Status;
    }
    return CFE_TBL_Load(*Handle, CFE_TBL_SRC_FILE, File);
}

#endif /* ORRERY_CRITICAL_TBL_H */
