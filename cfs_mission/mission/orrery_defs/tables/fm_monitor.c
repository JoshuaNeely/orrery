/*
 * FM monitor table: free space on /cf, and the size of the recorder's and the payload's
 * directories, reported in FM_MONITOR_TLM.
 */
#include "cfe.h"
#include "cfe_tbl_filedef.h"
#include "fm_platform_cfg.h"
#include "fm_msg.h"
#include "fm_tblstruct.h"
#include "fm_tbl.h"

CFE_TBL_FileDef_t CFE_TBL_FileDef = {"FM_MonitorTable", FM_APP_NAME "." FM_TABLE_CFE_NAME, FM_TABLE_DEF_DESC,
                                     FM_TABLE_FILENAME, sizeof(FM_MonitorTable_t)};

FM_MonitorTable_t FM_MonitorTable = {{
    {.Type = FM_MonitorTableEntry_Type_VOLUME_FREE_SPACE, .Enabled = true, .Name = "/cf"},
    {.Type = FM_MonitorTableEntry_Type_DIRECTORY_ESTIMATE, .Enabled = true, .Name = "/cf/rec"},
    {.Type = FM_MonitorTableEntry_Type_DIRECTORY_ESTIMATE, .Enabled = true, .Name = "/cf/down"},
    {.Type = FM_MonitorTableEntry_Type_DIRECTORY_ESTIMATE, .Enabled = true, .Name = "/cf/products"},
}};
