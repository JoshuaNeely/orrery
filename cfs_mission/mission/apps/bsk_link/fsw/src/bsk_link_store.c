/*
 * bsk_link image store: the sim's IMG chunks become /cf/img files, bounded by the scenario's
 * [[store]] row. Ground-acknowledged CF transfers make files recyclable; the catalog keeps
 * those acknowledgements across a restart and the manifest lists the store for the ground. */

#include "bsk_link_internal.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bsk_link_events.h"
/* CF MIDs for the store's transfer records; message layouts come from orrery_bus_msg.h. */
#include "cf_msgids.h"
/* Recorders built from the scenario's [[store]] rows by codegen/emit_store. */
#include "orrery_store.h"

static void BSK_Link_EmitCamStorage(void); /* defined with the image intake below */

#define BSK_LINK_STORE_INDEX_MAX   512 /* same RAM budget as cam's manifest walk;
                                         * the build keeps capacity_files <= this */
#define BSK_LINK_STORE_PENDING_MAX  8   /* in-flight acknowledged transfers        */

typedef struct
{
    char   Path[BSK_LINK_STORE_PATH_MAX];
    uint64 Size;
    int64  When;   /* mtime seconds: the file's own creation stamp */
    uint8  Proven; /* 1: an acknowledged transfer for this path was recorded */
    uint8  Seen;   /* boot scratch: file is present on disk; unseen lines are dropped */
} BskStoreEntry_t;

static BskStoreEntry_t BskStoreIndex[BSK_LINK_STORE_INDEX_MAX];
static uint32          BskStoreIndexCount;
static uint8           BskStoreUntrackedWarned;
static char            BskStorePending[BSK_LINK_STORE_PENDING_MAX][BSK_LINK_STORE_PATH_MAX];
static uint32          BskStorePendingCount;

/* Seconds since the Unix epoch -> "YYYY-MM-DDTHH:MM:SSZ" via days-from-civil, without libc's timezone table.
 * Uses the container's wall clock, not mission time. */
static void BSK_Link_FormatUtc(int64 Seconds, char *Buf, size_t Len)
{
    int64 Days = Seconds / 86400;
    int64 Secs = Seconds % 86400;
    int64 Era, Doe, Yoe, Year, Doy, Mp, Day, Month;

    if (Secs < 0)
    {
        Secs += 86400;
        Days -= 1; /* floor division, correct before 1970 */
    }
    Days += 719468;
    Era   = (Days >= 0 ? Days : Days - 146096) / 146097;
    Doe   = Days - Era * 146097;                     /* day of era  [0,146096] */
    Yoe   = (Doe - Doe / 1460 + Doe / 36524 - Doe / 146096) / 365;
    Year  = Yoe + Era * 400;
    Doy   = Doe - (365 * Yoe + Yoe / 4 - Yoe / 100); /* day of year   [0,365] */
    Mp    = (5 * Doy + 2) / 153;                     /* month index   [0,11]  */
    Day   = Doy - (153 * Mp + 2) / 5 + 1;
    Month = Mp < 10 ? Mp + 3 : Mp - 9;
    Year += (Month <= 2);
    snprintf(Buf, Len, "%04llu-%02llu-%02lluT%02llu:%02llu:%02lluZ",
             (unsigned long long)Year, (unsigned long long)Month, (unsigned long long)Day,
             (unsigned long long)(Secs / 3600), (unsigned long long)((Secs / 60) % 60),
             (unsigned long long)(Secs % 60));
}

/* Ground inventory /cf/manifest.txt, rewritten by the store on every change. */
typedef struct
{
    char   Path[BSK_LINK_STORE_PATH_MAX];
    uint64 Size;
    int64  When; /* mtime seconds; ties broken by Path */
} BskManifestEntry_t;

static BskManifestEntry_t BskManifestWalk[BSK_LINK_STORE_INDEX_MAX];
static uint8              BskManifestPublished; /* one INFO per boot */

/* Sort by creation time, then name, so the listing is stable. */
static void BSK_Link_ManifestInsert(uint32 *Count, const char *Path, uint64 Size, int64 When)
{
    uint32 At = *Count;

    while (At > 0 && (BskManifestWalk[At - 1u].When > When ||
                      (BskManifestWalk[At - 1u].When == When && strcmp(BskManifestWalk[At - 1u].Path, Path) > 0)))
    {
        BskManifestWalk[At] = BskManifestWalk[At - 1u];
        At--;
    }
    snprintf(BskManifestWalk[At].Path, sizeof(BskManifestWalk[At].Path), "%s", Path);
    BskManifestWalk[At].Size = Size;
    BskManifestWalk[At].When = When;
    *Count += 1;
}

static void BSK_Link_ManifestWrite(void)
{
    char        Line[BSK_LINK_STORE_PATH_MAX + 64];
    osal_id_t   DirId;
    osal_id_t   Fd;
    os_dirent_t Entry;
    os_fstat_t  Stats;
    bool        Ok;
    uint32      Walked = 0;
    uint32      Files  = 0;

    if (OS_DirectoryOpen(&DirId, BSK_LINK_STORE_DIR) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory refused: %s unreadable - has the store ever run?", BSK_LINK_STORE_DIR);
        return;
    }
    while (OS_DirectoryRead(DirId, &Entry) == OS_SUCCESS)
    {
        char        Path[BSK_LINK_STORE_PATH_MAX];
        const char *Name = OS_DIRENTRY_NAME(Entry);

        if (Name[0] == '\0' || Name[0] == '.')
        {
            continue; /* store internals: .part files and the catalog */
        }
        snprintf(Path, sizeof(Path), "%s/%s", BSK_LINK_STORE_DIR, Name);
        if (OS_stat(Path, &Stats) != OS_SUCCESS)
        {
            /* Files that cannot be requested are skipped and reported. */
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "inventory skipped %s: status %d", Name, (int)OS_stat(Path, &Stats));
            continue;
        }
        if (Walked >= BSK_LINK_STORE_INDEX_MAX)
        {
            /* The sort buffer holds the store's file capacity; a larger store is refused, not truncated. */
            OS_DirectoryClose(DirId);
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "inventory refused: store holds over %u files (sort budget) - previous kept",
                              (unsigned int)BSK_LINK_STORE_INDEX_MAX);
            return;
        }
        BSK_Link_ManifestInsert(&Walked, Path, (uint64)OS_FILESTAT_SIZE(Stats), (int64)OS_FILESTAT_TIME(Stats));
    }
    OS_DirectoryClose(DirId);

    Ok = OS_OpenCreate(&Fd, BSK_LINK_STORE_MANIFEST_PART, OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE,
                       OS_WRITE_ONLY) == OS_SUCCESS;
    if (!Ok)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory unwriteable: %s refused creation", BSK_LINK_STORE_MANIFEST_PART);
        return;
    }
    snprintf(Line, sizeof(Line), "path,size_bytes,created_utc\n");
    if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
    {
        Ok = false;
    }
    for (uint32 At = 0; At < Walked && Ok; ++At)
    {
        char When[32];

        BSK_Link_FormatUtc(BskManifestWalk[At].When, When, sizeof(When));
        snprintf(Line, sizeof(Line), "%s,%llu,%s\n", BskManifestWalk[At].Path,
                 (unsigned long long)BskManifestWalk[At].Size, When);
        if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
        {
            Ok = false; /* no manifest rather than a partial one */
        }
        else
        {
            Files++;
        }
    }
    OS_close(Fd);

    if (Ok)
    {
        Ok = OS_mv(BSK_LINK_STORE_MANIFEST_PART, BSK_LINK_STORE_MANIFEST) == OS_SUCCESS;
    }
    if (!Ok)
    {
        OS_remove(BSK_LINK_STORE_MANIFEST_PART); /* the old inventory, if any, stays valid */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "inventory write failed: %s may be telling yesterday", BSK_LINK_STORE_MANIFEST);
        return;
    }
    if (!BskManifestPublished)
    {
        BskManifestPublished = 1;
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "inventory published: %s - %u files standing", BSK_LINK_STORE_MANIFEST,
                          (unsigned int)Files);
    }
}

/* Store catalog: one CSV line per file (path, size, creation, acknowledged), rewritten via
 * .catalog.part and OS_mv. Boot trusts a line only for a file that is present on disk. */
static void BSK_Link_CatalogWrite(void)
{
    char      Line[BSK_LINK_STORE_PATH_MAX + 64];
    osal_id_t Fd;
    bool      Ok;

    if (OS_OpenCreate(&Fd, BSK_LINK_STORE_CATALOG_PART, OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE,
                      OS_WRITE_ONLY) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog unwriteable: reports will not survive a restart");
        return;
    }
    Ok = true;
    if (OS_write(Fd, "path,size_bytes,created_utc,proven\n", strlen("path,size_bytes,created_utc,proven\n")) < 0)
    {
        Ok = false;
    }
    for (uint32 At = 0; At < BskStoreIndexCount && Ok; ++At)
    {
        snprintf(Line, sizeof(Line), "%s,%llu,%lld,%u\n", BskStoreIndex[At].Path,
                 (unsigned long long)BskStoreIndex[At].Size, (long long)BskStoreIndex[At].When,
                 (unsigned int)BskStoreIndex[At].Proven);
        if (OS_write(Fd, Line, strlen(Line)) != (int32)strlen(Line))
        {
            Ok = false;
        }
    }
    OS_close(Fd);
    if (!Ok || OS_mv(BSK_LINK_STORE_CATALOG_PART, BSK_LINK_STORE_CATALOG) != OS_SUCCESS)
    {
        OS_remove(BSK_LINK_STORE_CATALOG_PART); /* the old catalog, if any, stays valid */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog write failed: reports stand for this boot only");
    }
    /* Rewrite the inventory with the catalog, even if the catalog write failed. */
    BSK_Link_ManifestWrite();
}

static uint64 BskCatalogNumber(const char **At, int64 *Signed) /* digits, optional sign */
{
    uint64 Acc = 0;
    bool   Neg = false;

    if (**At == '-')
    {
        Neg = true;
        (*At)++;
    }
    if (**At < '0' || **At > '9')
    {
        return 0xFFFFFFFFFFFFFFFFull; /* marker: not a number */
    }
    while (**At >= '0' && **At <= '9')
    {
        Acc = Acc * 10ull + (uint64)(**At - '0');
        (*At)++;
    }
    if (Signed != NULL)
    {
        *Signed = Neg ? -(int64)Acc : (int64)Acc;
    }
    return Acc;
}

static bool BskCatalogParseLine(char *Line, char *Path, uint64 *Size, int64 *When, uint32 *Proven)
{
    const char *At;
    char       *Comma = strchr(Line, ',');
    uint64      Value;

    if (Comma == NULL || Comma == Line || strlen(Line) >= BSK_LINK_STORE_PATH_MAX)
    {
        return false; /* header or garbage: ignored */
    }
    *Comma = '\0';
    snprintf(Path, BSK_LINK_STORE_PATH_MAX, "%s", Line);
    At = Comma + 1;
    Value = BskCatalogNumber(&At, NULL);
    if (Value == 0xFFFFFFFFFFFFFFFFull || *At != ',')
    {
        return false;
    }
    *Size = Value;
    At++;
    Value = BskCatalogNumber(&At, When);
    if (Value == 0xFFFFFFFFFFFFFFFFull || *At != ',')
    {
        return false;
    }
    At++;
    Value = BskCatalogNumber(&At, NULL);
    if (Value == 0xFFFFFFFFFFFFFFFFull || Value > 1u || *At != '\0')
    {
        return false;
    }
    *Proven = (uint32)Value;
    return true;
}

/* Boot: load the previous catalog; entries start Seen=0 until the directory walk finds the file. */
static void BSK_Link_CatalogLoad(void)
{
    char      Line[BSK_LINK_STORE_PATH_MAX + 64];
    char      Chunk[256];
    osal_id_t Fd;
    int32     Got;
    uint32    Len = 0;
    uint32    Garbage = 0;
    uint32    Skipped = 0;
    bool      Poison = false;

    os_fstat_t Probe;

    if (OS_stat(BSK_LINK_STORE_CATALOG, &Probe) != OS_SUCCESS)
    {
        return; /* no catalog yet */
    }
    if (OS_OpenCreate(&Fd, BSK_LINK_STORE_CATALOG, OS_FILE_FLAG_NONE, OS_READ_ONLY) != OS_SUCCESS)
    {
        return; /* exists but cannot be opened: start empty */
    }
    while ((Got = OS_read(Fd, Chunk, sizeof(Chunk))) > 0)
    {
        for (int32 At = 0; At < Got; ++At)
        {
            if (Chunk[At] == '\n')
            {
                char   Path[BSK_LINK_STORE_PATH_MAX];
                uint64 Size;
                int64  When;
                uint32 Proven;

                Line[Len] = '\0';
                Len = 0;
                if (Poison)
                {
                    /* line too long to be a path: ignored */
                }
                else if (BskStoreIndexCount >= BSK_LINK_STORE_INDEX_MAX)
                {
                    Skipped++;
                }
                else if (BskCatalogParseLine(Line, Path, &Size, &When, &Proven))
                {
                    snprintf(BskStoreIndex[BskStoreIndexCount].Path,
                             sizeof(BskStoreIndex[BskStoreIndexCount].Path), "%s", Path);
                    BskStoreIndex[BskStoreIndexCount].Size   = 0;
                    BskStoreIndex[BskStoreIndexCount].When   = 0;
                    BskStoreIndex[BskStoreIndexCount].Proven = (uint8)Proven;
                    BskStoreIndex[BskStoreIndexCount].Seen   = 0;
                    BskStoreIndexCount++;
                }
                else
                {
                    Garbage++; /* header, or a line that does not parse */
                }
                Poison = false;
                continue;
            }
            if (Len + 1u < sizeof(Line))
            {
                Line[Len++] = Chunk[At];
            }
            else
            {
                Poison = true; /* longer than the index path buffer: ignored */
            }
        }
    }
    if (Len > 0) /* final line without a newline */
    {
        Line[Len] = '\0';
        if (!Poison && BskStoreIndexCount < BSK_LINK_STORE_INDEX_MAX)
        {
            char   Path[BSK_LINK_STORE_PATH_MAX];
            uint64 Size;
            int64  When;
            uint32 Proven;

            if (BskCatalogParseLine(Line, Path, &Size, &When, &Proven))
            {
                snprintf(BskStoreIndex[BskStoreIndexCount].Path,
                         sizeof(BskStoreIndex[BskStoreIndexCount].Path), "%s", Path);
                BskStoreIndex[BskStoreIndexCount].Size   = 0;
                BskStoreIndex[BskStoreIndexCount].When   = 0;
                BskStoreIndex[BskStoreIndexCount].Proven = (uint8)Proven;
                BskStoreIndex[BskStoreIndexCount].Seen   = 0;
                BskStoreIndexCount++;
            }
            else
            {
                Garbage++;
            }
        }
    }
    OS_close(Fd);
    if (Garbage != 0u || Skipped != 0u)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog: %u lines unreadable, %u refused for reach - no claims taken from them",
                          (unsigned int)Garbage, (unsigned int)Skipped);
    }
}

/* Oldest by mtime, ties by path, so every scan picks the same file. */
static int BSK_Link_StoreOldestProven(void)
{
    int Pick = -1;

    for (uint32 At = 0; At < BskStoreIndexCount; ++At)
    {
        if (!BskStoreIndex[At].Proven)
        {
            continue;
        }
        if (Pick < 0 || BskStoreIndex[At].When < BskStoreIndex[Pick].When ||
            (BskStoreIndex[At].When == BskStoreIndex[Pick].When &&
             strcmp(BskStoreIndex[At].Path, BskStoreIndex[Pick].Path) < 0))
        {
            Pick = (int)At;
        }
    }
    return Pick;
}

static void BSK_Link_StoreIndexDrop(uint32 At)
{
    for (uint32 Shift = At; Shift + 1u < BskStoreIndexCount; ++Shift)
    {
        BskStoreIndex[Shift] = BskStoreIndex[Shift + 1u];
    }
    BskStoreIndexCount--;
}

static void BSK_Link_StoreUpdateState(void)
{
    uint64 Pct;
    uint8  State = BSK_LINK_STORE_NOMINAL;

    if (!BSK_LinkAppData.StoreAssigned)
    {
        return; /* no recorder: no bound, no percentages, no divide by zero */
    }
    Pct = (BSK_LinkAppData.StoreUsedBytes * 100u) / BSK_LinkAppData.StoreCapacityBytes;
    if (((uint64)BSK_LinkAppData.StoreFilesNow * 100u) / BSK_LinkAppData.StoreCapacityFiles > Pct)
    {
        Pct = ((uint64)BSK_LinkAppData.StoreFilesNow * 100u) / BSK_LinkAppData.StoreCapacityFiles;
    }
    if (Pct >= 100u)
    {
        State = BSK_LINK_STORE_FULL;
    }
    else if (Pct >= (uint64)BSK_LINK_STORE_WATERMARK)
    {
        State = BSK_LINK_STORE_NEAR_FULL;
    }
    if (State == BSK_LinkAppData.StoreState)
    {
        return; /* events mark transitions; telemetry goes out every call */
    }
    BSK_LinkAppData.StoreState = State;
    if (State == BSK_LINK_STORE_NEAR_FULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_WATERMARK_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder %llu%% full (WARN): files=%u/%u bytes=%llu/%llu - a pass is the time to transfer",
                          (unsigned long long)Pct, (unsigned)BSK_LinkAppData.StoreFilesNow,
                          (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                          (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                          (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
    }
    else if (State == BSK_LINK_STORE_FULL)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_FULL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "recorder FULL: files=%u/%u bytes=%llu/%llu - new captures refused until room is proven",
                          (unsigned)BSK_LinkAppData.StoreFilesNow, (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                          (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                          (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
    }
}

/* Delete the oldest ground-acknowledged file. A failed delete clears its acknowledged flag
 * so it is not retried. */
static void BSK_Link_StoreEvictOne(void)
{
    int At = BSK_Link_StoreOldestProven();

    if (At < 0)
    {
        return;
    }
    if (OS_remove(BskStoreIndex[At].Path) != OS_SUCCESS)
    {
        BskStoreIndex[At].Proven = 0;
        BSK_Link_CatalogWrite(); /* forget the acknowledgement for a file that failed to delete */
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "recycle failed on %s: bytes stay, occupancy stands", BskStoreIndex[At].Path);
        return;
    }
    BSK_LinkAppData.StoreUsedBytes -= BskStoreIndex[At].Size;
    BSK_LinkAppData.StoreFilesNow--;
    BSK_LinkAppData.FilesEvicted++;
    BSK_LinkAppData.StoreGeneration++;
    CFE_EVS_SendEvent(BSK_LINK_STORE_EVICT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "recycled %s (%llu B): ground holds it - files=%u bytes=%llu",
                      BskStoreIndex[At].Path, (unsigned long long)BskStoreIndex[At].Size,
                      (unsigned)BSK_LinkAppData.StoreFilesNow,
                      (unsigned long long)BSK_LinkAppData.StoreUsedBytes);
    BSK_Link_StoreIndexDrop((uint32)At);
    BSK_Link_CatalogWrite();
    BSK_Link_StoreUpdateState();
    BSK_Link_EmitCamStorage(); /* store changed: rewrite the inventory */
}

/* Returns false when the store is full and no file has been acknowledged by the ground. */
static bool BSK_Link_StoreHasRoom(void)
{
    uint32 Guard = 0;

    while ((BSK_LinkAppData.StoreFilesNow >= BSK_LinkAppData.StoreCapacityFiles ||
            BSK_LinkAppData.StoreUsedBytes >= BSK_LinkAppData.StoreCapacityBytes) &&
           Guard++ < BSK_LINK_STORE_INDEX_MAX)
    {
        BSK_Link_StoreEvictOne();
    }
    return !(BSK_LinkAppData.StoreFilesNow >= BSK_LinkAppData.StoreCapacityFiles ||
             BSK_LinkAppData.StoreUsedBytes >= BSK_LinkAppData.StoreCapacityBytes);
}

/* Add a completed file to the index and update the bounds. */
static void BSK_Link_StoreLand(const char *Path, uint64 Size)
{
    os_fstat_t Stats;
    int64      When = 0;

    if (OS_stat(Path, &Stats) == OS_SUCCESS)
    {
        When = (int64)OS_FILESTAT_TIME(Stats);
    }
    BSK_LinkAppData.StoreFilesNow++;
    BSK_LinkAppData.StoreUsedBytes += Size;
    BSK_LinkAppData.StoreGeneration++;
    if (BskStoreIndexCount < BSK_LINK_STORE_INDEX_MAX)
    {
        snprintf(BskStoreIndex[BskStoreIndexCount].Path, sizeof(BskStoreIndex[BskStoreIndexCount].Path),
                 "%s", Path);
        BskStoreIndex[BskStoreIndexCount].Size   = Size;
        BskStoreIndex[BskStoreIndexCount].When   = When;
        BskStoreIndex[BskStoreIndexCount].Proven = 0;
        BskStoreIndex[BskStoreIndexCount].Seen   = 1;
        BskStoreIndexCount++;
        BSK_Link_CatalogWrite(); /* persist so the file survives a restart */
    }
    else if (!BskStoreUntrackedWarned)
    {
        /* Unreachable while the build keeps capacity_files within the index size; reported once. */
        BskStoreUntrackedWarned = 1;
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "index full at %u entries: further files occupy the store but cannot be recycled",
                          (unsigned)BSK_LINK_STORE_INDEX_MAX);
    }
    BSK_Link_StoreUpdateState();
}

/* Boot: load the catalog, then walk the directory. Known files keep their acknowledged flag,
 * unknown files join unacknowledged, and catalog lines without a file are dropped. */
void BSK_Link_StoreSeed(void)
{
    osal_id_t   DirId;
    os_dirent_t Entry;
    os_fstat_t  Stats;
    uint32      Dropped = 0;
    uint32      Carried = 0;

    BSK_Link_CatalogLoad();

    if (OS_DirectoryOpen(&DirId, BSK_LINK_STORE_DIR) != OS_SUCCESS)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder seeded empty: %s unreadable yet", BSK_LINK_STORE_DIR);
        return;
    }
    while (OS_DirectoryRead(DirId, &Entry) == OS_SUCCESS)
    {
        char        Path[BSK_LINK_STORE_PATH_MAX];
        const char *Name = OS_DIRENTRY_NAME(Entry);
        uint32      At;

        if (Name[0] == '\0' || Name[0] == '.')
        {
            continue; /* store internals: .part files and the catalog */
        }
        snprintf(Path, sizeof(Path), "%s/%s", BSK_LINK_STORE_DIR, Name);
        if (OS_stat(Path, &Stats) != OS_SUCCESS)
        {
            continue;
        }
        BSK_LinkAppData.StoreFilesNow++;
        BSK_LinkAppData.StoreUsedBytes += (uint64)OS_FILESTAT_SIZE(Stats);
        for (At = 0; At < BskStoreIndexCount; ++At)
        {
            if (strcmp(BskStoreIndex[At].Path, Path) == 0)
            {
                BskStoreIndex[At].Size = (uint64)OS_FILESTAT_SIZE(Stats);
                BskStoreIndex[At].When = (int64)OS_FILESTAT_TIME(Stats);
                BskStoreIndex[At].Seen = 1; /* file is present on disk */
                break;
            }
        }
        if (At == BskStoreIndexCount && BskStoreIndexCount < BSK_LINK_STORE_INDEX_MAX)
        {
            snprintf(BskStoreIndex[BskStoreIndexCount].Path, sizeof(BskStoreIndex[BskStoreIndexCount].Path),
                     "%s", Path);
            BskStoreIndex[BskStoreIndexCount].Size = (uint64)OS_FILESTAT_SIZE(Stats);
            BskStoreIndex[BskStoreIndexCount].When = (int64)OS_FILESTAT_TIME(Stats);
            BskStoreIndex[BskStoreIndexCount].Proven = 0; /* not in the catalog */
            BskStoreIndex[BskStoreIndexCount].Seen = 1;
            BskStoreIndexCount++;
        }
        else if (At == BskStoreIndexCount && !BskStoreUntrackedWarned)
        {
            BskStoreUntrackedWarned = 1;
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "seed hit the index's reach (%u entries): the rest is occupancy without an index",
                              (unsigned)BSK_LINK_STORE_INDEX_MAX);
        }
    }
    OS_DirectoryClose(DirId);

    for (uint32 At = BskStoreIndexCount; At > 0; --At)
    {
        if (!BskStoreIndex[At - 1u].Seen)
        {
            BSK_Link_StoreIndexDrop(At - 1u);
            Dropped++;
        }
    }
    for (uint32 At = 0; At < BskStoreIndexCount; ++At)
    {
        if (BskStoreIndex[At].Proven)
        {
            Carried++;
        }
    }
    if (Dropped != 0u)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "catalog held %u paths no longer standing: dropped", (unsigned int)Dropped);
    }
    CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "recorder restored: files=%u bytes=%llu proven=%u carried",
                      (unsigned)BSK_LinkAppData.StoreFilesNow, (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                      (unsigned int)Carried);
    BSK_Link_StoreUpdateState();
    /* Publish the inventory as found at boot. */
    BSK_Link_ManifestWrite();
}

/* Find this vehicle's recorder row; without a vehicle name there is none. */
void BSK_Link_StoreResolve(void)
{
    const char *Vehicle = getenv("ORRERY_VEHICLE");

    if (Vehicle == NULL)
    {
        Vehicle = "";
    }
    for (size_t At = 0; At < ORRERY_STORE_ROW_COUNT; ++At)
    {
        if (strcmp(OrreryStore_Rows[At].Vehicle, Vehicle) != 0 ||
            strcmp(OrreryStore_Rows[At].Payload, "cam") != 0)
        {
            continue;
        }
        if (OrreryStore_Rows[At].CapacityFiles > BSK_LINK_STORE_INDEX_MAX)
        {
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "recorder %s/cam claims %u files, the index reaches %u: unenforced",
                              Vehicle, (unsigned)OrreryStore_Rows[At].CapacityFiles,
                              (unsigned)BSK_LINK_STORE_INDEX_MAX);
            return;
        }
        BSK_LinkAppData.StoreAssigned       = 1;
        BSK_LinkAppData.StoreCapacityBytes = OrreryStore_Rows[At].CapacityBytes;
        BSK_LinkAppData.StoreCapacityFiles = OrreryStore_Rows[At].CapacityFiles;
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "recorder %s/cam: %llu B, %u files (compiled from the flying scenario)",
                          Vehicle, (unsigned long long)BSK_LinkAppData.StoreCapacityBytes,
                          (unsigned)BSK_LinkAppData.StoreCapacityFiles);
        return;
    }
    CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "no recorder declared for vehicle '%s': the store writes unenforced", Vehicle);
}

/* CF transfer request. Only acknowledged (class 2, CF value 1) transfers are tracked;
 * an overflowing table drops the entry and the file stays unacknowledged. */
void BSK_Link_RecordCfCommand(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const CfTxFileCmd_t *Tx = (const CfTxFileCmd_t *)BufPtr;
    CFE_MSG_FcnCode_t    FcnCode = 0;

    if (Size != sizeof(CfTxFileCmd_t))
    {
        return; /* wrong length: ignored */
    }
    if (CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode) != CFE_SUCCESS || FcnCode != (CFE_MSG_FcnCode_t)CF_TX_FILE_CC)
    {
        return;
    }
    if (Tx->Payload.CfdpClass != 1u)
    {
        return; /* class 1 has no ground acknowledgement */
    }
    if (BskStorePendingCount == BSK_LINK_STORE_PENDING_MAX)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_ACKWRN_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "ack-pending table full (NOTICE): dropped %s - its completion will prove nothing",
                          BskStorePending[0]);
        for (uint32 At = 1; At < BSK_LINK_STORE_PENDING_MAX; ++At)
        {
            memcpy(BskStorePending[At - 1u], BskStorePending[At], BSK_LINK_STORE_PATH_MAX);
        }
        BskStorePendingCount--;
    }
    snprintf(BskStorePending[BskStorePendingCount], BSK_LINK_STORE_PATH_MAX, "%s", Tx->Payload.SrcFilename);
    BskStorePendingCount++;
}

/* CF end-of-transaction. TX with NO_ERROR for a tracked path means the ground received the file. */
void BSK_Link_RecordEot(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    const CfEotTlm_t *Eot = (const CfEotTlm_t *)BufPtr;
    uint32            Held = 0;
    bool              Acked = false;

    if (Size != sizeof(CfEotTlm_t))
    {
        return;
    }
    if (Eot->Payload.Direction != 1u || Eot->Payload.TxnStat != 0u)
    {
        return;
    }
    for (uint32 At = 0; At < BskStorePendingCount; ++At)
    {
        if (!Acked && strcmp(BskStorePending[At], Eot->Payload.SrcFile) == 0)
        {
            Acked = true; /* this entry is removed below */
        }
        else if (Held < BSK_LINK_STORE_PENDING_MAX)
        {
            if (Held != At)
            {
                memcpy(BskStorePending[Held], BskStorePending[At], BSK_LINK_STORE_PATH_MAX);
            }
            Held++;
        }
    }
    BskStorePendingCount = Held;
    if (!Acked)
    {
        return; /* not an acknowledged transfer: file stays unacknowledged */
    }
    for (uint32 At = 0; At < BskStoreIndexCount; ++At)
    {
        if (strcmp(BskStoreIndex[At].Path, Eot->Payload.SrcFile) == 0)
        {
            if (!BskStoreIndex[At].Proven)
            {
                BskStoreIndex[At].Proven = 1;
                BSK_LinkAppData.TransfersAcked++;
                BSK_Link_CatalogWrite(); /* persist the acknowledgement */
                /* Delete acknowledged files now, oldest first, and publish the updated store. */
                BSK_Link_StoreEvictOne();
                BSK_Link_EmitCamStorage();
            }
            return;
        }
    }
    /* Files the store does not track (manifest, uploads) are ignored. */
}

/* Image intake: the sim's IMG chunks become /cf/img files. Nothing is acknowledged;
 * an incomplete capture remains as a `.part` file. */
static void BSK_Link_EmitCamStorage(void)
{
    BSK_LinkAppData.CamStorageTlm.Payload.SimTimeS    = BSK_LinkAppData.LastSimTimeS;
    BSK_LinkAppData.CamStorageTlm.Payload.Frame       = BSK_LinkAppData.LastFrame;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesStored = BSK_LinkAppData.FilesStored;
    BSK_LinkAppData.CamStorageTlm.Payload.BytesStored = BSK_LinkAppData.BytesStored;
    BSK_LinkAppData.CamStorageTlm.Payload.CapacityBytes = BSK_LinkAppData.StoreCapacityBytes;
    BSK_LinkAppData.CamStorageTlm.Payload.CapacityFiles = BSK_LinkAppData.StoreCapacityFiles;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesNow      = BSK_LinkAppData.StoreFilesNow;
    BSK_LinkAppData.CamStorageTlm.Payload.UsedBytes     = BSK_LinkAppData.StoreUsedBytes;
    BSK_LinkAppData.CamStorageTlm.Payload.Generation    = BSK_LinkAppData.StoreGeneration;
    BSK_LinkAppData.CamStorageTlm.Payload.FilesEvicted  = BSK_LinkAppData.FilesEvicted;
    BSK_LinkAppData.CamStorageTlm.Payload.CapturesLost  = BSK_LinkAppData.CapturesLost;
    BSK_LinkAppData.CamStorageTlm.Payload.TransfersAcked = BSK_LinkAppData.TransfersAcked;
    BSK_LinkAppData.CamStorageTlm.Payload.State =
        BSK_LinkAppData.StoreAssigned ? BSK_LinkAppData.StoreState : (uint8)BSK_LINK_STORE_UNASSIGNED;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader));
    if (CFE_SB_TransmitMsg(CFE_MSG_PTR(BSK_LinkAppData.CamStorageTlm.TelemetryHeader), true) != CFE_SUCCESS)
    {
        BSK_LinkAppData.StorePublishFail++;
        if (BSK_LinkAppData.StorePublishFail == 1)
        {
            CFE_EVS_SendEvent(BSK_LINK_PUBLISH_ERR_EID, CFE_EVS_EventType_ERROR,
                              "cam storage index publish rejected");
        }
    }
}

void BSK_Link_IngestImageChunk(const void* Data, size_t Size)
{
    BskImageChunkHeader_t Header;
    const uint8*          Slice = (const uint8*)Data;
    char                  PartPath[64];
    char                  FinalPath[64];
    int32                 OsStatus;
    size_t                SliceLen;

    BSK_LinkAppData.ImgChunkCount++;
    if (Size <= sizeof(Header) || Size - sizeof(Header) > (size_t)BSK_LINK_IMG_SLICE_MAX)
    {
        BSK_LinkAppData.ImgDropCount++;
        return;
    }
    memcpy(&Header, Data, sizeof(Header));
    SliceLen = Size - sizeof(Header);

    if (BSK_LinkAppData.RefusedActive && Header.CamId == BSK_LinkAppData.RefusedCam &&
        Header.Capture == BSK_LinkAppData.RefusedCapture)
    {
        /* Drop every remaining chunk of a refused capture. */
        BSK_LinkAppData.ImgDropCount++;
        return;
    }

    if (Header.Part == 0)
    {
        /* new capture: close any open stream but keep its .part file */
        if (OS_ObjectIdDefined(BSK_LinkAppData.StoreFd))
        {
            OS_close(BSK_LinkAppData.StoreFd);
            BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
        }
        if (BSK_LinkAppData.StoreAssigned && !BSK_Link_StoreHasRoom())
        {
            /* Store full with nothing acknowledged: refuse and count; report the first and every 100th. */
            BSK_LinkAppData.CapturesLost++;
            BSK_LinkAppData.RefusedActive   = 1;
            BSK_LinkAppData.RefusedCam      = Header.CamId;
            BSK_LinkAppData.RefusedCapture  = Header.Capture;
            BSK_LinkAppData.ImgDropCount++;
            if (BSK_LinkAppData.CapturesLost == 1 ||
                BSK_LinkAppData.CapturesLost % BSK_LINK_SENSOR_EVENT_EVERY == 0)
            {
                CFE_EVS_SendEvent(BSK_LINK_STORE_FULL_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "capture %llu/%llu refused: recorder full, nothing proven to recycle "
                                  "(lost=%llu files=%u/%u bytes=%llu/%llu)",
                                  (unsigned long long)Header.CamId, (unsigned long long)Header.Capture,
                                  (unsigned long long)BSK_LinkAppData.CapturesLost,
                                  (unsigned)BSK_LinkAppData.StoreFilesNow,
                                  (unsigned)BSK_LinkAppData.StoreCapacityFiles,
                                  (unsigned long long)BSK_LinkAppData.StoreUsedBytes,
                                  (unsigned long long)BSK_LinkAppData.StoreCapacityBytes);
            }
            /* Publish store telemetry on every refusal so CapturesLost stays current. */
            BSK_Link_EmitCamStorage();
            return;
        }
        BSK_LinkAppData.RefusedActive = 0;
        snprintf(PartPath, sizeof(PartPath), "/cf/img/.%llu_%llu.part",
                 (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
        OsStatus = OS_OpenCreate(&BSK_LinkAppData.StoreFd, PartPath,
                                 OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE, OS_WRITE_ONLY);
        if (OsStatus != OS_SUCCESS)
        {
            BSK_LinkAppData.StoreFd     = OS_OBJECT_ID_UNDEFINED;
            BSK_LinkAppData.ImgDropCount++;
            if (BSK_LinkAppData.ImgDropCount == 1)
            {
                CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                                  "store cannot open %s (status %d)", PartPath, (int)OsStatus);
            }
            return;
        }
        BSK_LinkAppData.StoreCam      = Header.CamId;
        BSK_LinkAppData.StoreCapture  = Header.Capture;
        BSK_LinkAppData.StoreTotal    = Header.Total;
        BSK_LinkAppData.StoreNextPart = 0;
        BSK_LinkAppData.StoreBytes    = 0;
    }
    else if (!OS_ObjectIdDefined(BSK_LinkAppData.StoreFd) ||
             Header.CamId != BSK_LinkAppData.StoreCam ||
             Header.Capture != BSK_LinkAppData.StoreCapture ||
             Header.Part != BSK_LinkAppData.StoreNextPart || Header.Total != BSK_LinkAppData.StoreTotal)
    {
        /* out of order, foreign, or inconsistent metadata: count and drop */
        BSK_LinkAppData.ImgDropCount++;
        return;
    }

    OsStatus = OS_write(BSK_LinkAppData.StoreFd, Slice + sizeof(Header), SliceLen);
    if (OsStatus != (int32)SliceLen)
    {
        OS_close(BSK_LinkAppData.StoreFd);
        BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
        BSK_LinkAppData.ImgDropCount++;
        if (BSK_LinkAppData.ImgDropCount == 1)
        {
            CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                              "store write refused (status %d, wanted %u)", (int)OsStatus,
                              (unsigned)SliceLen);
        }
        return;
    }
    BSK_LinkAppData.StoreBytes += (uint64)SliceLen;
    BSK_LinkAppData.StoreNextPart++;

    if (Header.Part + 1u < Header.Total)
    {
        return; /* mid-capture */
    }

    /* last chunk: rename the .part file to its final name */
    snprintf(PartPath, sizeof(PartPath), "/cf/img/.%llu_%llu.part",
             (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
    snprintf(FinalPath, sizeof(FinalPath), "/cf/img/frame_%llu_%llu.png",
             (unsigned long long)Header.CamId, (unsigned long long)Header.Capture);
    OS_close(BSK_LinkAppData.StoreFd);
    BSK_LinkAppData.StoreFd = OS_OBJECT_ID_UNDEFINED;
    if (OS_mv(PartPath, FinalPath) != OS_SUCCESS)
    {
        BSK_LinkAppData.ImgDropCount++;
        CFE_EVS_SendEvent(BSK_LINK_STORE_ERR_EID, CFE_EVS_EventType_ERROR,
                          "store rename failed into %s", FinalPath);
        return;
    }
    BSK_LinkAppData.FilesStored++;
    BSK_LinkAppData.BytesStored += BSK_LinkAppData.StoreBytes;
    if (BSK_LinkAppData.StoreAssigned)
    {
        BSK_Link_StoreLand(FinalPath, BSK_LinkAppData.StoreBytes);
    }
    else
    {
        /* With no recorder the files still appear in the ground inventory. */
        BSK_Link_ManifestWrite();
    }
    BSK_Link_EmitCamStorage();
    if (BSK_LinkAppData.FilesStored == 1 ||
        BSK_LinkAppData.FilesStored % BSK_LINK_SENSOR_EVENT_EVERY == 0)
    {
        CFE_EVS_SendEvent(BSK_LINK_STORE_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "cam stored %s (%llu B) files=%llu bytes=%llu", FinalPath,
                          (unsigned long long)BSK_LinkAppData.StoreBytes,
                          (unsigned long long)BSK_LinkAppData.FilesStored,
                          (unsigned long long)BSK_LinkAppData.BytesStored);
    }
}
