/*
 * payload: imaging instrument control, product files and storage bookkeeping (see payload_app.h).
 * Collection decisions act on simulation state frames only, so they replay identically at any pace.
 */
#include "payload_app.h"

#include <stdio.h>
#include <string.h>

#include "payload_events.h"
#include "payload_version.h"
#include "orrery_tables.h"
#include "orrery_critical_tbl.h"

PAYLOAD_AppData_t PAYLOAD_AppData;

static const char *const PAYLOAD_TargetNames[PAYLOAD_TBL_TARGETS] = ORRERY_PAYLOAD_TARGET_NAMES;

/* --------------------------------------------------------------------------
 */

static const char *PAYLOAD_Name(uint32 Target)
{
    return Target >= 1 && Target <= PAYLOAD_TBL_TARGETS && PAYLOAD_TargetNames[Target - 1][0] != '\0'
               ? PAYLOAD_TargetNames[Target - 1]
               : "?";
}

/** Refuse limits out of range, too many targets, and a target without a pointing mode. */
static int32 PAYLOAD_ValidateTargets(void *TblPtr)
{
    const PAYLOAD_TargetsTbl_t *Tbl = (const PAYLOAD_TargetsTbl_t *)TblPtr;

    if (!(Tbl->MaxErrorDeg > 0.0 && Tbl->MaxErrorDeg <= PAYLOAD_TBL_ERROR_MAX_DEG) ||
        !(Tbl->MaxCollectS > 0.0 && Tbl->MaxCollectS <= PAYLOAD_TBL_COLLECT_MAX_S) ||
        Tbl->TargetCount > PAYLOAD_TBL_TARGETS)
    {
        CFE_EVS_SendEvent(PAYLOAD_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                          "Targets refused: MaxErrorDeg %.2f, MaxCollectS %.1f or TargetCount %lu out of range",
                          Tbl->MaxErrorDeg, Tbl->MaxCollectS, (unsigned long)Tbl->TargetCount);
        return CFE_STATUS_VALIDATION_FAILURE;
    }
    for (uint32 Slot = 0; Slot < Tbl->TargetCount; ++Slot)
    {
        if (Tbl->ModeId[Slot] == 0 || Tbl->ModeId[Slot] > PAYLOAD_TBL_MODE_MAX)
        {
            CFE_EVS_SendEvent(PAYLOAD_TBL_REJECT_EID, CFE_EVS_EventType_ERROR,
                              "Targets refused: target %lu has pointing mode %lu", (unsigned long)(Slot + 1),
                              (unsigned long)Tbl->ModeId[Slot]);
            return CFE_STATUS_VALIDATION_FAILURE;
        }
    }
    return CFE_SUCCESS;
}

/** Serve table services; a newly committed PAYLOAD.Targets is in force from this frame. */
static void PAYLOAD_ManageTable(bool Boot)
{
    void          *TblPtr = NULL;
    CFE_Status_t   Status;
    CFE_TBL_Info_t Info;

    CFE_TBL_Manage(PAYLOAD_AppData.TblHandle);
    Status = CFE_TBL_GetAddress(&TblPtr, PAYLOAD_AppData.TblHandle);
    if (Status == CFE_TBL_INFO_UPDATED || (Boot && Status == CFE_SUCCESS))
    {
        memcpy(&PAYLOAD_AppData.Targets, TblPtr, sizeof(PAYLOAD_AppData.Targets));
        PAYLOAD_AppData.HkTlm.Payload.TargetCount = (uint8)PAYLOAD_AppData.Targets.TargetCount;
        PAYLOAD_AppData.HkTlm.Payload.TargetsUpdates++;
        if (CFE_TBL_GetInfo(&Info, "PAYLOAD." PAYLOAD_TARGETS_TBL_NAME) == CFE_SUCCESS)
        {
            PAYLOAD_AppData.HkTlm.Payload.TargetsCrc = Info.Crc;
        }
        CFE_EVS_SendEvent(PAYLOAD_TBL_UPDATE_EID, CFE_EVS_EventType_INFORMATION,
                          "Targets in force: %lu targets, collection within %.2f deg for at most %.0f s",
                          (unsigned long)PAYLOAD_AppData.Targets.TargetCount, PAYLOAD_AppData.Targets.MaxErrorDeg,
                          PAYLOAD_AppData.Targets.MaxCollectS);
    }
    else if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(PAYLOAD_TBL_ERR_EID, CFE_EVS_EventType_ERROR,
                          "Targets address unavailable: 0x%08X; the last good copy runs", (unsigned int)Status);
    }
    if (TblPtr != NULL)
    {
        CFE_TBL_ReleaseAddress(PAYLOAD_AppData.TblHandle);
    }
}

/* --------------------------------------------------------------------------
 */

/** The newest sensor frame either state stream has shown. */
static uint64 PAYLOAD_Frame(void)
{
    uint64 Frame = PAYLOAD_AppData.State.Frame;

    return PAYLOAD_AppData.Guidance.Frame > Frame ? PAYLOAD_AppData.Guidance.Frame : Frame;
}

/** Send one command to the simulated instrument and storage. */
static void PAYLOAD_Send(uint32 Action, uint32 Target, double Bits)
{
    BskPayloadCmd_Payload_t *Cmd = &PAYLOAD_AppData.Cmd.Payload;

    Cmd->SimTimeS = PAYLOAD_AppData.State.SimTimeS;
    Cmd->Frame    = PAYLOAD_Frame();
    Cmd->Action   = Action;
    Cmd->Target   = Target;
    Cmd->Bits     = Bits;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(PAYLOAD_AppData.Cmd.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(PAYLOAD_AppData.Cmd.TelemetryHeader), true);
}

/** Whether fcs holds target's pointing mode with a valid reference within MaxErrorDeg. */
static bool PAYLOAD_PointedAt(uint32 Target)
{
    const BskGuidanceState_Payload_t *Guid = &PAYLOAD_AppData.Guidance;

    return PAYLOAD_AppData.HaveGuidance && Target >= 1 && Target <= PAYLOAD_AppData.Targets.TargetCount &&
           Guid->ActiveMode == PAYLOAD_AppData.Targets.ModeId[Target - 1] && Guid->ReferenceValid != 0 &&
           Guid->AttErrorDeg <= PAYLOAD_AppData.Targets.MaxErrorDeg;
}

/** The target fcs points at now, 1-based; 0 when none. */
static uint32 PAYLOAD_PointedTarget(void)
{
    for (uint32 Target = 1; Target <= PAYLOAD_AppData.Targets.TargetCount; ++Target)
    {
        if (PAYLOAD_PointedAt(Target))
        {
            return Target;
        }
    }
    return 0;
}

static bool PAYLOAD_Full(void)
{
    return PAYLOAD_AppData.State.CapacityBits > 0.0 &&
           PAYLOAD_AppData.State.StoredBits >= PAYLOAD_AppData.State.CapacityBits;
}

/** Stop the collection in progress; the product is written once the instrument shows idle. */
static void PAYLOAD_Stop(const char *Why)
{
    PAYLOAD_HkTlm_Payload_t *Hk = &PAYLOAD_AppData.HkTlm.Payload;

    if (Hk->State != PAYLOAD_STATE_COLLECTING)
    {
        return;
    }
    PAYLOAD_Send(ORRERY_PAYLOAD_STOP, PAYLOAD_AppData.Target, 0.0);
    Hk->State                 = PAYLOAD_STATE_IDLE;
    PAYLOAD_AppData.Closing   = true;
    PAYLOAD_AppData.StopFrame = PAYLOAD_Frame();
    CFE_EVS_SendEvent(PAYLOAD_STOP_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "collection over %s stopped after %.1f s: %s", PAYLOAD_Name(PAYLOAD_AppData.Target),
                      PAYLOAD_AppData.State.SimTimeS - PAYLOAD_AppData.StartS, Why);
}

/** Write a product of Bits for the closed collection; returns its slot or -1. */
static int32 PAYLOAD_WriteProduct(double Bits)
{
    PAYLOAD_HkTlm_Payload_t *Hk     = &PAYLOAD_AppData.HkTlm.Payload;
    uint32                   Target = PAYLOAD_AppData.Target;
    int32                    Slot   = -1;
    osal_id_t                Fd;
    char                     Head[160];
    uint8                    Fill[512];
    uint32                   Bytes = (uint32)((Bits + 7.0) / 8.0);
    uint32                   Done  = 0;
    int                      HeadLen;

    for (uint32 Index = 0; Index < PAYLOAD_MAX_PRODUCTS; ++Index)
    {
        if (PAYLOAD_AppData.Products[Index].Path[0] == '\0')
        {
            Slot = (int32)Index;
            break;
        }
    }
    if (Slot < 0)
    {
        CFE_EVS_SendEvent(PAYLOAD_PRODUCT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "product over %s not written: %u products already wait for downlink",
                          PAYLOAD_Name(Target), (unsigned int)PAYLOAD_MAX_PRODUCTS);
        return -1;
    }
    PAYLOAD_Product_t *Product = &PAYLOAD_AppData.Products[Slot];
    PAYLOAD_AppData.ProductSeq++;
    snprintf(Product->Path, sizeof(Product->Path), "%s/%s_%04u.img", PAYLOAD_PRODUCT_DIR, PAYLOAD_Name(Target),
             (unsigned int)PAYLOAD_AppData.ProductSeq);
    if (OS_OpenCreate(&Fd, Product->Path, OS_FILE_FLAG_CREATE | OS_FILE_FLAG_TRUNCATE, OS_WRITE_ONLY) !=
        OS_SUCCESS)
    {
        CFE_EVS_SendEvent(PAYLOAD_PRODUCT_ERR_EID, CFE_EVS_EventType_ERROR, "product %s not created",
                          Product->Path);
        Product->Path[0] = '\0';
        return -1;
    }
    HeadLen = snprintf(Head, sizeof(Head), "orrery payload product: target %s, %.0f bit, collected %.1f-%.1f s\n",
                       PAYLOAD_Name(Target), Bits, PAYLOAD_AppData.StartS, PAYLOAD_AppData.State.SimTimeS);
    if (HeadLen > 0 && (uint32)HeadLen < Bytes)
    {
        OS_write(Fd, Head, (size_t)HeadLen);
        Done = (uint32)HeadLen;
    }
    for (uint32 Index = 0; Index < sizeof(Fill); ++Index)
    {
        Fill[Index] = (uint8)(Target * 31u + Index);
    }
    while (Done < Bytes)
    {
        uint32 Chunk = Bytes - Done < sizeof(Fill) ? Bytes - Done : (uint32)sizeof(Fill);
        if (OS_write(Fd, Fill, Chunk) != (int32)Chunk)
        {
            break;
        }
        Done += Chunk;
    }
    OS_close(Fd);
    Product->Target       = Target;
    Product->Bits         = Bits;
    Hk->ProductsWritten++;
    Hk->LastProductBits   = Bits;
    CFE_EVS_SendEvent(PAYLOAD_PRODUCT_INF_EID, CFE_EVS_EventType_INFORMATION, "product %s written: %lu B",
                      Product->Path, (unsigned long)Done);
    return Slot;
}

/** After a stop, write the product from the partition's growth once the instrument is idle. */
static void PAYLOAD_Close(void)
{
    const BskPayloadState_Payload_t *State  = &PAYLOAD_AppData.State;
    uint32                           Target = PAYLOAD_AppData.Target;
    double                           Bits;

    if (!PAYLOAD_AppData.Closing || State->Frame <= PAYLOAD_AppData.StopFrame || State->Collecting != 0)
    {
        return;
    }
    PAYLOAD_AppData.Closing = false;
    Bits                    = State->PartitionBits[Target - 1] - PAYLOAD_AppData.StartBits;
    if (Bits <= 0.0)
    {
        CFE_EVS_SendEvent(PAYLOAD_PRODUCT_ERR_EID, CFE_EVS_EventType_ERROR,
                          "collection over %s kept no data: no product", PAYLOAD_Name(Target));
    }
    else
    {
        PAYLOAD_WriteProduct(Bits);
    }
    PAYLOAD_AppData.Target            = 0;
    PAYLOAD_AppData.HkTlm.Payload.Target = 0;
}

/* --------------------------------------------------------------------------
 */

static void PAYLOAD_StateFrame(const BskPayloadState_Payload_t *State)
{
    PAYLOAD_HkTlm_Payload_t *Hk = &PAYLOAD_AppData.HkTlm.Payload;

    PAYLOAD_ManageTable(false);
    memcpy(&PAYLOAD_AppData.State, State, sizeof(PAYLOAD_AppData.State));
    PAYLOAD_AppData.HaveState = true;
    Hk->Powered               = (uint8)(State->Powered != 0);
    Hk->FailedMask            = (uint8)State->FailedMask;
    Hk->StoredBits            = State->StoredBits;
    Hk->CapacityBits          = State->CapacityBits;
    Hk->StorageFillPercent    = State->CapacityBits > 0.0 ? 100.0 * State->StoredBits / State->CapacityBits : 0.0;
    Hk->DataRateBps           = State->DataRateBps;

    if (PAYLOAD_Full())
    {
        if (!PAYLOAD_AppData.FullReported)
        {
            PAYLOAD_AppData.FullReported = true;
            CFE_EVS_SendEvent(PAYLOAD_FULL_ERR_EID, CFE_EVS_EventType_ERROR,
                              "STORAGE FULL: %.0f of %.0f bit; downlink products to free it", State->StoredBits,
                              State->CapacityBits);
        }
        PAYLOAD_Stop("storage full");
    }
    else
    {
        PAYLOAD_AppData.FullReported = false;
    }

    if (Hk->State == PAYLOAD_STATE_COLLECTING)
    {
        PAYLOAD_AppData.SilentFrames = State->DataRateBps > 0.0 ? 0u : PAYLOAD_AppData.SilentFrames + 1u;
        if (State->Powered == 0)
        {
            PAYLOAD_Stop("the payload lost power");
        }
        else if (PAYLOAD_AppData.SilentFrames > PAYLOAD_SILENT_FRAMES)
        {
            PAYLOAD_Stop("INSTRUMENT SILENT: no data while collecting");
        }
        else if (State->SimTimeS - PAYLOAD_AppData.StartS >= PAYLOAD_AppData.Targets.MaxCollectS)
        {
            PAYLOAD_Stop("MaxCollectS reached");
        }
    }
    PAYLOAD_Close();
}

static void PAYLOAD_GuidanceFrame(const BskGuidanceState_Payload_t *Guid)
{
    PAYLOAD_HkTlm_Payload_t *Hk = &PAYLOAD_AppData.HkTlm.Payload;

    memcpy(&PAYLOAD_AppData.Guidance, Guid, sizeof(PAYLOAD_AppData.Guidance));
    PAYLOAD_AppData.HaveGuidance = true;
    Hk->AttErrorDeg              = Guid->AttErrorDeg;
    Hk->Pointed                  = (uint8)(PAYLOAD_PointedTarget() != 0);
    if (Hk->State == PAYLOAD_STATE_COLLECTING && !PAYLOAD_PointedAt(PAYLOAD_AppData.Target))
    {
        Hk->PointingStops++;
        PAYLOAD_Stop("POINTING LOST");
    }
}

/** Free the data of every product CF has taken off the file system. */
static void PAYLOAD_CheckProducts(void)
{
    PAYLOAD_HkTlm_Payload_t *Hk      = &PAYLOAD_AppData.HkTlm.Payload;
    uint32                   Pending = 0;
    os_fstat_t               Stat;

    for (uint32 Index = 0; Index < PAYLOAD_MAX_PRODUCTS; ++Index)
    {
        PAYLOAD_Product_t *Product = &PAYLOAD_AppData.Products[Index];

        if (Product->Path[0] == '\0')
        {
            continue;
        }
        if (OS_stat(Product->Path, &Stat) == OS_SUCCESS)
        {
            Pending++;
            continue;
        }
        PAYLOAD_Send(ORRERY_PAYLOAD_FREE, Product->Target, Product->Bits);
        Hk->ProductsDownlinked++;
        CFE_EVS_SendEvent(PAYLOAD_DOWNLINK_INF_EID, CFE_EVS_EventType_INFORMATION,
                          "product %s downlinked: %.0f bit freed from %s", Product->Path, Product->Bits,
                          PAYLOAD_Name(Product->Target));
        Product->Path[0] = '\0';
    }
    Hk->ProductsPending = Pending;
}

/* --------------------------------------------------------------------------
 */

static const char *PAYLOAD_RefuseWhy(uint32 Target)
{
    const BskPayloadState_Payload_t *State = &PAYLOAD_AppData.State;

    if (Target == 0 || Target > PAYLOAD_AppData.Targets.TargetCount)
    {
        return "no such target";
    }
    if (PAYLOAD_AppData.HkTlm.Payload.State == PAYLOAD_STATE_COLLECTING || PAYLOAD_AppData.Closing)
    {
        return "a collection is in progress";
    }
    if (!PAYLOAD_AppData.HaveState || State->Powered == 0)
    {
        return "the payload is not powered";
    }
    if ((State->FailedMask & (1ull << (Target - 1))) != 0)
    {
        return "its storage partition has failed";
    }
    if (PAYLOAD_Full())
    {
        return "storage is full";
    }
    if (!PAYLOAD_PointedAt(Target))
    {
        return "NOT POINTED: fcs does not hold the target's mode within MaxErrorDeg";
    }
    return NULL;
}

static void PAYLOAD_HandleCollect(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    PAYLOAD_HkTlm_Payload_t *Hk = &PAYLOAD_AppData.HkTlm.Payload;
    uint32                   Target;
    const char              *Why;

    if (Size != sizeof(PayloadCollectCmd_t))
    {
        Hk->CommandErrorCounter++;
        CFE_EVS_SendEvent(PAYLOAD_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "COLLECT length %u, expected %u",
                          (unsigned int)Size, (unsigned int)sizeof(PayloadCollectCmd_t));
        return;
    }
    Target = ((const PayloadCollectCmd_t *)BufPtr)->Payload.Target;
    Why    = PAYLOAD_RefuseWhy(Target);
    if (Why != NULL)
    {
        Hk->CommandErrorCounter++;
        Hk->CollectsRefused++;
        CFE_EVS_SendEvent(PAYLOAD_REFUSE_ERR_EID, CFE_EVS_EventType_ERROR, "COLLECT %s refused: %s",
                          PAYLOAD_Name(Target), Why);
        return;
    }
    PAYLOAD_AppData.Target       = Target;
    PAYLOAD_AppData.StartS       = PAYLOAD_AppData.State.SimTimeS;
    PAYLOAD_AppData.StartBits    = PAYLOAD_AppData.State.PartitionBits[Target - 1];
    PAYLOAD_AppData.SilentFrames = 0;
    Hk->State                    = PAYLOAD_STATE_COLLECTING;
    Hk->Target                   = (uint8)Target;
    Hk->CommandCounter++;
    Hk->CollectsStarted++;
    PAYLOAD_Send(ORRERY_PAYLOAD_COLLECT, Target, 0.0);
    CFE_EVS_SendEvent(PAYLOAD_COLLECT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "collecting over %s at %.2f deg error", PAYLOAD_Name(Target), PAYLOAD_AppData.Guidance.AttErrorDeg);
}

static void PAYLOAD_HandleCmd(const CFE_SB_Buffer_t *BufPtr, size_t Size)
{
    CFE_MSG_FcnCode_t        FcnCode = 0;
    PAYLOAD_HkTlm_Payload_t *Hk      = &PAYLOAD_AppData.HkTlm.Payload;

    CFE_MSG_GetFcnCode(&BufPtr->Msg, &FcnCode);
    if (Size != sizeof(CFE_MSG_CommandHeader_t))
    {
        Hk->CommandErrorCounter++;
        CFE_EVS_SendEvent(PAYLOAD_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "command length %u, expected %u",
                          (unsigned int)Size, (unsigned int)sizeof(CFE_MSG_CommandHeader_t));
        return;
    }

    switch (FcnCode)
    {
        case 0:
            Hk->CommandCounter++;
            CFE_EVS_SendEvent(PAYLOAD_NOOP_INF_EID, CFE_EVS_EventType_INFORMATION, "NOOP: payload %d.%d.%d",
                              PAYLOAD_APP_VERSION, PAYLOAD_APP_REV_MAJOR, PAYLOAD_APP_REV_MINOR);
            break;

        case 1:
            Hk->CommandCounter      = 0;
            Hk->CommandErrorCounter = 0;
            Hk->CollectsRefused     = 0;
            Hk->PointingStops       = 0;
            CFE_EVS_SendEvent(PAYLOAD_RESET_INF_EID, CFE_EVS_EventType_INFORMATION, "counters reset");
            break;

        case 2:
            Hk->CommandCounter++;
            PAYLOAD_Stop("ground command");
            break;

        default:
            Hk->CommandErrorCounter++;
            CFE_EVS_SendEvent(PAYLOAD_CMD_ERR_EID, CFE_EVS_EventType_ERROR, "invalid function code %u",
                              (unsigned int)FcnCode);
            break;
    }
}

static void PAYLOAD_SendHk(void)
{
    PAYLOAD_CheckProducts();
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(PAYLOAD_AppData.HkTlm.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(PAYLOAD_AppData.HkTlm.TelemetryHeader), true);
}

/* --------------------------------------------------------------------------
 */

static int32 PAYLOAD_AppInit(void)
{
    CFE_Status_t Status;
    bool         Recovered = false;
    const struct
    {
        CFE_SB_MsgId_Atom_t Mid;
        const char         *What;
    } Subscriptions[] = {
        {BSK_LINK_PAYLOAD_STATE_TLM_MID, "payload state"},
        {BSK_LINK_GUIDANCE_STATE_TLM_MID, "guidance state"},
        {PAYLOAD_CMD_MID, "commands"},
        {PAYLOAD_COLLECT_MID, "collect commands"},
        {PAYLOAD_SEND_HK_MID, "housekeeping request"},
    };

    memset(&PAYLOAD_AppData, 0, sizeof(PAYLOAD_AppData));

    Status = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }

    CFE_MSG_Init(CFE_MSG_PTR(PAYLOAD_AppData.HkTlm.TelemetryHeader), CFE_SB_ValueToMsgId(PAYLOAD_HK_TLM_MID),
                 sizeof(PAYLOAD_AppData.HkTlm));
    CFE_MSG_Init(CFE_MSG_PTR(PAYLOAD_AppData.Cmd.TelemetryHeader),
                 CFE_SB_ValueToMsgId(BSK_LINK_PAYLOAD_COMMAND_TLM_MID), sizeof(PAYLOAD_AppData.Cmd));
    OS_mkdir(PAYLOAD_PRODUCT_DIR, 0);

    Status = CFE_SB_CreatePipe(&PAYLOAD_AppData.Pipe, PAYLOAD_PIPE_DEPTH, "PAYLOAD.Pipe");
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(PAYLOAD_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "pipe create failed: 0x%08X",
                          (unsigned int)Status);
        return Status;
    }
    for (uint32 Index = 0; Index < sizeof(Subscriptions) / sizeof(Subscriptions[0]); ++Index)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(Subscriptions[Index].Mid), PAYLOAD_AppData.Pipe);
        if (Status != CFE_SUCCESS)
        {
            CFE_EVS_SendEvent(PAYLOAD_PIPE_ERR_EID, CFE_EVS_EventType_ERROR, "%s subscribe failed: 0x%08X",
                              Subscriptions[Index].What, (unsigned int)Status);
            return Status;
        }
    }

    Status = ORRERY_CriticalTblRegister(&PAYLOAD_AppData.TblHandle, PAYLOAD_TARGETS_TBL_NAME,
                                        sizeof(PAYLOAD_TargetsTbl_t), PAYLOAD_ValidateTargets,
                                        PAYLOAD_TARGETS_TBL_FILE, &Recovered);
    if (Status != CFE_SUCCESS)
    {
        CFE_EVS_SendEvent(PAYLOAD_TBL_ERR_EID, CFE_EVS_EventType_ERROR, "Targets %s not registered or loaded: 0x%08X",
                          PAYLOAD_TARGETS_TBL_FILE, (unsigned int)Status);
        return Status;
    }
    if (Recovered)
    {
        CFE_EVS_SendEvent(PAYLOAD_TBL_UPDATE_EID, CFE_EVS_EventType_INFORMATION,
                          "PAYLOAD.Targets recovered from the critical data store");
    }
    PAYLOAD_ManageTable(true);

    CFE_EVS_SendEvent(PAYLOAD_INIT_INF_EID, CFE_EVS_EventType_INFORMATION, "payload %d.%d.%d initialized: %lu targets",
                      PAYLOAD_APP_VERSION, PAYLOAD_APP_REV_MAJOR, PAYLOAD_APP_REV_MINOR,
                      (unsigned long)PAYLOAD_AppData.Targets.TargetCount);
    return CFE_SUCCESS;
}

void PAYLOAD_AppMain(void)
{
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *BufPtr;
    CFE_Status_t     Status;

    if (PAYLOAD_AppInit() != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }

    while (CFE_ES_RunLoop(&RunStatus))
    {
        CFE_SB_MsgId_t MsgId = CFE_SB_INVALID_MSG_ID;
        size_t         Size  = 0;

        Status = CFE_SB_ReceiveBuffer(&BufPtr, PAYLOAD_AppData.Pipe, CFE_SB_PEND_FOREVER);
        if (Status != CFE_SUCCESS)
        {
            CFE_ES_WriteToSysLog("PAYLOAD exit: pipe read failed (%ld)\n", (long)Status);
            RunStatus = CFE_ES_RunStatus_APP_ERROR;
            continue;
        }

        CFE_MSG_GetMsgId(&BufPtr->Msg, &MsgId);
        CFE_MSG_GetSize(&BufPtr->Msg, &Size);
        switch (CFE_SB_MsgIdToValue(MsgId))
        {
            case BSK_LINK_PAYLOAD_STATE_TLM_MID:
                if (Size == sizeof(BskPayloadStateTlm_t))
                {
                    PAYLOAD_StateFrame(&((const BskPayloadStateTlm_t *)BufPtr)->Payload);
                }
                break;

            case BSK_LINK_GUIDANCE_STATE_TLM_MID:
                if (Size == sizeof(BskGuidanceStateTlm_t))
                {
                    PAYLOAD_GuidanceFrame(&((const BskGuidanceStateTlm_t *)BufPtr)->Payload);
                }
                break;

            case PAYLOAD_CMD_MID:
                PAYLOAD_HandleCmd(BufPtr, Size);
                break;

            case PAYLOAD_COLLECT_MID:
                PAYLOAD_HandleCollect(BufPtr, Size);
                break;

            case PAYLOAD_SEND_HK_MID:
                PAYLOAD_SendHk();
                break;

            default:
                PAYLOAD_AppData.HkTlm.Payload.CommandErrorCounter++;
                break;
        }
    }

    CFE_ES_WriteToSysLog("PAYLOAD exit: collections=%lu products=%lu downlinked=%lu\n",
                         (unsigned long)PAYLOAD_AppData.HkTlm.Payload.CollectsStarted,
                         (unsigned long)PAYLOAD_AppData.HkTlm.Payload.ProductsWritten,
                         (unsigned long)PAYLOAD_AppData.HkTlm.Payload.ProductsDownlinked);
    CFE_ES_ExitApp(RunStatus);
}
