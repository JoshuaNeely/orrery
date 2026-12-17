/*
 * DS destination file table: one file per [[recorder.<vehicle>.file]], generated into
 * orrery_tables.h by codegen/emit_tables.py. DS writes /cf/rec/<name>NNNNNNNN.rec and
 * moves a file to /cf/down/ when it closes on size or age.
 */
#include "cfe_tbl_filedef.h"
#include "ds_platform_cfg.h"
#include "ds_tbl.h"
#include "ds_msg.h"
#include "orrery_tables.h"

#define ORRERY_DS_FILE(Name, Bytes, AgeS)                                                     \
    {                                                                                         \
        .Movename = "/cf/down/", .Pathname = "/cf/rec/", .Basename = Name, .Extension = ".rec", \
        .FileNameType = DS_BY_COUNT, .EnableState = DS_ENABLED, .MaxFileSize = (Bytes),         \
        .MaxFileAge = (AgeS), .SequenceCount = 1                                              \
    }

DS_DestFileTable_t DS_DestFileTable = {
    .Descriptor = "orrery recorder",
#ifdef ORRERY_DS_FILES
    .File = ORRERY_DS_FILES,
#endif
};

CFE_TBL_FILEDEF(DS_DestFileTable, DS.FILE_TBL, DS destination file table, ds_file_tbl.tbl)
