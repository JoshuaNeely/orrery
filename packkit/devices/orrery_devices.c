/*
 * orrery_devices: the device host, preloaded into the flight computer (docs/pack-devices.md).
 *
 * It reads the `device`, `dcfg`, `din` and `dout` lines of the link map at load, loads each
 * device's model, and routes the driver calls made on a device's path to that model: a serial
 * path opens a pseudo-terminal, an I2C path answers the i2c-dev ioctls, and a CAN interface
 * gives raw CAN sockets. Every other call passes to the C library untouched. Models run
 * synchronously under one lock, so a run's device traffic is the same on every replay.
 * The link app sets each device's fault before a step opens and drains the trace of every
 * transaction after it closes; a fault acts here, so models need no fault code of their own.
 */
#define _GNU_SOURCE
#include "orrery_device.h"

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/can.h>
#include <linux/can/raw.h>
#include <linux/i2c-dev.h>
#include <linux/i2c.h>
#include <math.h>
#include <net/if.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <termios.h>
#include <unistd.h>

#define OD_MAX_DEVICES  32
#define OD_MAX_BUSES    32
#define OD_MAX_INPUTS   256
#define OD_MAX_OUTPUTS  64
#define OD_MAX_CONFIG   256
#define OD_MAX_FDS      4096
#define OD_MAX_FILTERS  64
#define OD_MAX_TOKENS   16
#define OD_NAME_MAX     48
#define OD_PATH_MAX     256
#define OD_MAP_MAX      65536
#define OD_IFINDEX_BASE 1000
#define OD_RDWR_MAX     42
#define OD_TRACE_MAX    65536
#define OD_TRACE_HEAD   16
#define OD_HELD_MAX     65536
#define OD_LATENCY_MAX  64

/* Faults the world sets, by the code DEVFAULTS carries (docs/link-contract.md). */
#define OD_FAULT_NONE    0
#define OD_FAULT_SILENT  1 /* answers nothing and commands nothing */
#define OD_FAULT_STUCK   2 /* its inputs hold their values from before the fault */
#define OD_FAULT_CORRUPT 3 /* each byte it sends flips one bit with the fault's probability */
#define OD_FAULT_DROPOUT 4 /* each transaction is lost with the fault's probability */
#define OD_FAULT_LATENCY 5 /* it answers the fault's number of steps late */

/* Trace record kinds; OD_TRACE_FAULTED marks a record a fault dropped or altered. */
#define OD_TRACE_SERIAL_IN  1
#define OD_TRACE_SERIAL_OUT 2
#define OD_TRACE_I2C        3
#define OD_TRACE_I2C_NAK    4
#define OD_TRACE_CAN_IN     5
#define OD_TRACE_CAN_OUT    6
#define OD_TRACE_FAULTED    0x80

struct orrery_device
{
    int                        Index;
    char                       Name[OD_NAME_MAX];
    orrery_bus                 Kind;
    int                        Bus;
    uint16_t                   Address;
    bool                       Closes;
    char                       Library[OD_PATH_MAX];
    char                       Model[OD_NAME_MAX];
    const orrery_device_model *M;
    void                      *Self;
    int                        Master; /* serial: the pseudo-terminal's master side, or -1 */
    int                        Hold;   /* serial: a slave descriptor that keeps the line's settings */
    char                       Slave[OD_PATH_MAX];
    uint32_t                   Fault;
    double                     FaultValue;
    uint64_t                   Rng; /* corrupt: reseeded from the step, so replays agree */
};

typedef struct
{
    orrery_bus Kind;
    char       Path[OD_PATH_MAX];
} OD_Bus_t;

typedef struct
{
    int  Device;
    char Name[OD_NAME_MAX];
} OD_Slot_t;

typedef struct
{
    int  Device;
    char Key[OD_NAME_MAX];
    char Value[OD_PATH_MAX];
} OD_Config_t;

/** What a routed descriptor is. */
typedef struct
{
    orrery_bus        Kind; /* 0: not routed */
    int               Bus;  /* the device's bus; CAN: -1 until bound */
    int               Device;
    uint16_t          Address;
    bool              AnyBus;
    int               Peer;
    bool              Loopback;
    bool              RecvOwn;
    bool              FdFrames;
    int               Filters; /* -1: every frame */
    struct can_filter Filter[OD_MAX_FILTERS];
} OD_Fd_t;

static struct
{
    bool                  Loaded;
    int                   DevCount;
    struct orrery_device  Dev[OD_MAX_DEVICES];
    int                   BusCount;
    OD_Bus_t              Bus[OD_MAX_BUSES];
    int                   InCount;
    OD_Slot_t             In[OD_MAX_INPUTS];
    double                InValue[OD_MAX_INPUTS];
    int                   OutCount;
    OD_Slot_t             Out[OD_MAX_OUTPUTS];
    double                OutValue[OD_MAX_OUTPUTS];
    bool                  OutWritten[OD_MAX_OUTPUTS];
    int                   CfgCount;
    OD_Config_t           Cfg[OD_MAX_CONFIG];
    double                TimeS;
    uint64_t              Step;
    int                   MaxFd;
    OD_Fd_t              *Fd;
    uint8_t               Trace[OD_TRACE_MAX];
    uint32_t              TraceLen;
    uint32_t              TraceDropped;
    double                InPast[OD_LATENCY_MAX + 1][OD_MAX_INPUTS]; /* inputs by step, for latency */
    uint64_t              PastFrom; /* the first step InPast holds since the world started */
    uint8_t               Held[OD_HELD_MAX]; /* late sends: the OD_TRACE_HEAD layout, due step first */
    uint32_t              HeldLen;
} OD;

static pthread_mutex_t OD_Lock = PTHREAD_RECURSIVE_MUTEX_INITIALIZER_NP;

/* --------------------------------------------------------------------------
 * The C library's own calls.
 */

static int (*Real_open)(const char *, int, ...);
static int (*Real_open64)(const char *, int, ...);
static int (*Real_openat)(int, const char *, int, ...);
static int (*Real_close)(int);
static ssize_t (*Real_read)(int, void *, size_t);
static ssize_t (*Real_write)(int, const void *, size_t);
static ssize_t (*Real_send)(int, const void *, size_t, int);
static ssize_t (*Real_sendto)(int, const void *, size_t, int, const struct sockaddr *, socklen_t);
static int (*Real_ioctl)(int, unsigned long, ...);
static int (*Real_socket)(int, int, int);
static int (*Real_bind)(int, const struct sockaddr *, socklen_t);
static int (*Real_setsockopt)(int, int, int, const void *, socklen_t);
static unsigned int (*Real_if_nametoindex)(const char *);

static pthread_once_t OD_Once = PTHREAD_ONCE_INIT;

static void OD_ResolveOnce(void)
{
    *(void **)&Real_open = dlsym(RTLD_NEXT, "open");
    *(void **)&Real_open64 = dlsym(RTLD_NEXT, "open64");
    *(void **)&Real_openat = dlsym(RTLD_NEXT, "openat");
    *(void **)&Real_close = dlsym(RTLD_NEXT, "close");
    *(void **)&Real_read = dlsym(RTLD_NEXT, "read");
    *(void **)&Real_write = dlsym(RTLD_NEXT, "write");
    *(void **)&Real_send = dlsym(RTLD_NEXT, "send");
    *(void **)&Real_sendto = dlsym(RTLD_NEXT, "sendto");
    *(void **)&Real_ioctl = dlsym(RTLD_NEXT, "ioctl");
    *(void **)&Real_socket = dlsym(RTLD_NEXT, "socket");
    *(void **)&Real_bind = dlsym(RTLD_NEXT, "bind");
    *(void **)&Real_setsockopt = dlsym(RTLD_NEXT, "setsockopt");
    *(void **)&Real_if_nametoindex = dlsym(RTLD_NEXT, "if_nametoindex");
}

static void OD_Resolve(void)
{
    pthread_once(&OD_Once, OD_ResolveOnce);
}

/* --------------------------------------------------------------------------
 * The host the models see.
 */

static void OD_Log(orrery_device *Dev, const char *Fmt, ...)
{
    va_list Args;

    fprintf(stderr, "orrery_devices %s: ", Dev ? Dev->Name : "");
    va_start(Args, Fmt);
    vfprintf(stderr, Fmt, Args);
    va_end(Args);
    fputc('\n', stderr);
}

static void OD_PutLe(uint8_t *At, uint64_t Value, int Bytes)
{
    int i;

    for (i = 0; i < Bytes; ++i)
    {
        At[i] = (uint8_t)(Value >> (8 * i));
    }
}

/** Append one transaction to the trace; a record that does not fit is counted as dropped. */
static void OD_Trace(const orrery_device *Dev, int Kind, uint32_t Id, const uint8_t *A, size_t NA,
                     const uint8_t *B, size_t NB)
{
    uint8_t *At;

    if (NA + NB > 0xFFFF || OD.TraceLen + OD_TRACE_HEAD + NA + NB > OD_TRACE_MAX)
    {
        OD.TraceDropped++;
        return;
    }
    At = OD.Trace + OD.TraceLen;
    OD_PutLe(At, OD.Step, 8);
    At[8] = (uint8_t)Dev->Index;
    At[9] = (uint8_t)Kind;
    OD_PutLe(At + 10, NA + NB, 2);
    OD_PutLe(At + 12, Id, 4);
    if (NA > 0)
    {
        memcpy(At + OD_TRACE_HEAD, A, NA);
    }
    if (NB > 0)
    {
        memcpy(At + OD_TRACE_HEAD + NA, B, NB);
    }
    OD.TraceLen += (uint32_t)(OD_TRACE_HEAD + NA + NB);
}

static bool OD_Silent(const orrery_device *Dev)
{
    return Dev->Fault == OD_FAULT_SILENT;
}

/** The device's next draw: splitmix64, reseeded each step so replays agree. */
static uint64_t OD_Draw(orrery_device *Dev)
{
    uint64_t Z;

    Dev->Rng += 0x9E3779B97F4A7C15ULL;
    Z = Dev->Rng;
    Z = (Z ^ (Z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    Z = (Z ^ (Z >> 27)) * 0x94D049BB133111EBULL;
    return Z ^ (Z >> 31);
}

static bool OD_Chance(uint64_t Z, double P)
{
    return (double)(Z >> 11) * 0x1.0p-53 < P;
}

/** True when this transaction is lost: the device is silent, or dropout draws it. */
static bool OD_Lost(orrery_device *Dev)
{
    return OD_Silent(Dev) || (Dev->Fault == OD_FAULT_DROPOUT && OD_Chance(OD_Draw(Dev), Dev->FaultValue));
}

static uint64_t OD_Latency(const orrery_device *Dev)
{
    return Dev->Fault == OD_FAULT_LATENCY ? (uint64_t)Dev->FaultValue : 0;
}

/** Flip one bit of each byte with the corrupt fault's probability; true when any flipped. */
static bool OD_Corrupt(orrery_device *Dev, uint8_t *Data, size_t Len)
{
    bool   Any = false;
    size_t i;

    if (Dev->Fault != OD_FAULT_CORRUPT)
    {
        return false;
    }
    for (i = 0; i < Len; ++i)
    {
        uint64_t Z = OD_Draw(Dev);

        if (OD_Chance(Z, Dev->FaultValue))
        {
            Data[i] ^= (uint8_t)(1u << (Z & 7));
            Any = true;
        }
    }
    return Any;
}

/** Keep a send for step Due; false when the held buffer is full. */
static bool OD_Hold(const orrery_device *Dev, uint64_t Due, int Kind, uint32_t Id, const uint8_t *Data,
                    size_t Len)
{
    uint8_t *At;

    if (OD.HeldLen + OD_TRACE_HEAD + Len > OD_HELD_MAX)
    {
        return false;
    }
    At = OD.Held + OD.HeldLen;
    OD_PutLe(At, Due, 8);
    At[8] = (uint8_t)Dev->Index;
    At[9] = (uint8_t)Kind;
    OD_PutLe(At + 10, Len, 2);
    OD_PutLe(At + 12, Id, 4);
    memcpy(At + OD_TRACE_HEAD, Data, Len);
    OD.HeldLen += (uint32_t)(OD_TRACE_HEAD + Len);
    return true;
}

static const char *OD_HostConfig(orrery_device *Dev, const char *Key)
{
    int i;

    for (i = 0; i < OD.CfgCount; ++i)
    {
        if (OD.Cfg[i].Device == Dev->Index && strcmp(OD.Cfg[i].Key, Key) == 0)
        {
            return OD.Cfg[i].Value;
        }
    }
    return NULL;
}

static int OD_Find(const OD_Slot_t *Slots, int Count, int Device, const char *Name)
{
    int i;

    for (i = 0; i < Count; ++i)
    {
        if (Slots[i].Device == Device && strcmp(Slots[i].Name, Name) == 0)
        {
            return i;
        }
    }
    return -1;
}

static int OD_HostInput(orrery_device *Dev, const char *Name)
{
    return OD_Find(OD.In, OD.InCount, Dev->Index, Name);
}

static double OD_HostRead(orrery_device *Dev, int Input)
{
    if (Input < 0 || Input >= OD.InCount || OD.In[Input].Device != Dev->Index)
    {
        return NAN;
    }
    if (OD_Latency(Dev) > 0 && Dev->Kind == ORRERY_BUS_I2C)
    {
        uint64_t Late = OD_Latency(Dev);
        uint64_t Then = OD.Step >= OD.PastFrom + Late ? OD.Step - Late : OD.PastFrom;

        return OD.InPast[Then % (OD_LATENCY_MAX + 1)][Input];
    }
    return OD.InValue[Input];
}

static int OD_HostOutput(orrery_device *Dev, const char *Name)
{
    return OD_Find(OD.Out, OD.OutCount, Dev->Index, Name);
}

static void OD_HostWrite(orrery_device *Dev, int Output, double Value)
{
    if (Output < 0 || Output >= OD.OutCount || OD.Out[Output].Device != Dev->Index)
    {
        return;
    }
    pthread_mutex_lock(&OD_Lock);
    OD.OutValue[Output]   = Value;
    OD.OutWritten[Output] = true;
    pthread_mutex_unlock(&OD_Lock);
}

static double OD_HostTime(orrery_device *Dev)
{
    (void)Dev;
    return OD.TimeS;
}

static uint64_t OD_HostStep(orrery_device *Dev)
{
    (void)Dev;
    return OD.Step;
}

static void OD_HostSend(orrery_device *Dev, const uint8_t *Data, size_t Len)
{
    uint8_t Out[4096];
    bool    Altered;

    OD_Resolve();
    if (Dev->Kind != ORRERY_BUS_SERIAL || Dev->Master < 0 || Len == 0)
    {
        return;
    }
    pthread_mutex_lock(&OD_Lock);
    while (Len > 0)
    {
        size_t Part = Len < sizeof(Out) ? Len : sizeof(Out);

        memcpy(Out, Data, Part);
        if (OD_Lost(Dev) ||
            (OD_Latency(Dev) > 0 && !OD_Hold(Dev, OD.Step + OD_Latency(Dev), OD_TRACE_SERIAL_OUT, 0, Out, Part)))
        {
            OD_Trace(Dev, OD_TRACE_SERIAL_OUT | OD_TRACE_FAULTED, 0, Out, Part, NULL, 0);
        }
        else if (OD_Latency(Dev) == 0)
        {
            Altered = OD_Corrupt(Dev, Out, Part);
            OD_Trace(Dev, OD_TRACE_SERIAL_OUT | (Altered ? OD_TRACE_FAULTED : 0), 0, Out, Part, NULL, 0);
            if (Real_write(Dev->Master, Out, Part) < 0 && errno != EAGAIN)
            {
                OD_Log(Dev, "serial bytes not delivered: %s", strerror(errno));
            }
        }
        Data += Part;
        Len -= Part;
    }
    pthread_mutex_unlock(&OD_Lock);
}

static bool OD_CanPasses(const OD_Fd_t *E, canid_t Id)
{
    int i;

    if (E->Filters < 0)
    {
        return true;
    }
    for (i = 0; i < E->Filters; ++i)
    {
        const struct can_filter *F     = &E->Filter[i];
        bool                     Match = (Id & F->can_mask) == ((F->can_id & ~CAN_INV_FILTER) & F->can_mask);

        if ((F->can_id & CAN_INV_FILTER) ? !Match : Match)
        {
            return true;
        }
    }
    return false;
}

/** Put a frame in the receive queue of every socket on Bus that takes it; From sent it. */
static void OD_CanDeliver(int Bus, const void *Frame, size_t Size, canid_t Id, int From)
{
    int Fd;

    for (Fd = 0; Fd <= OD.MaxFd; ++Fd)
    {
        OD_Fd_t *E = &OD.Fd[Fd];

        if (E->Kind != ORRERY_BUS_CAN || !(E->AnyBus || E->Bus == Bus))
        {
            continue;
        }
        if (Fd == From ? !E->RecvOwn : (From >= 0 && !OD.Fd[From].Loopback))
        {
            continue;
        }
        if (Size > CAN_MTU && !E->FdFrames)
        {
            continue;
        }
        if (OD_CanPasses(E, Id))
        {
            (void)Real_write(E->Peer, Frame, Size);
        }
    }
}

static void OD_HostSendCan(orrery_device *Dev, uint32_t CanId, const uint8_t *Data, uint8_t Len)
{
    struct can_frame Frame;

    if (Dev->Kind != ORRERY_BUS_CAN || Len > CAN_MAX_DLEN)
    {
        return;
    }
    OD_Resolve();
    memset(&Frame, 0, sizeof(Frame));
    Frame.can_id  = CanId;
    Frame.can_dlc = Len;
    memcpy(Frame.data, Data, Len);
    pthread_mutex_lock(&OD_Lock);
    if (OD_Lost(Dev) ||
        (OD_Latency(Dev) > 0 &&
         !OD_Hold(Dev, OD.Step + OD_Latency(Dev), OD_TRACE_CAN_OUT, CanId, Frame.data, Len)))
    {
        OD_Trace(Dev, OD_TRACE_CAN_OUT | OD_TRACE_FAULTED, CanId, Frame.data, Len, NULL, 0);
    }
    else if (OD_Latency(Dev) == 0)
    {
        bool Altered = OD_Corrupt(Dev, Frame.data, Len);

        OD_Trace(Dev, OD_TRACE_CAN_OUT | (Altered ? OD_TRACE_FAULTED : 0), CanId, Frame.data, Len, NULL, 0);
        OD_CanDeliver(Dev->Bus, &Frame, CAN_MTU, CanId, -1);
    }
    pthread_mutex_unlock(&OD_Lock);
}

static const orrery_device_host OD_Host = {
    .abi      = ORRERY_DEVICE_ABI,
    .config   = OD_HostConfig,
    .input    = OD_HostInput,
    .read     = OD_HostRead,
    .output   = OD_HostOutput,
    .write    = OD_HostWrite,
    .time     = OD_HostTime,
    .step     = OD_HostStep,
    .send     = OD_HostSend,
    .send_can = OD_HostSendCan,
    .log      = OD_Log,
};

/* --------------------------------------------------------------------------
 * The link app's side: orrery_link finds these by weak reference.
 */

/** The devices placed, or -1 when the link app's map disagrees with this host's. */
int orrery_devices_attach(uint32_t Inputs, uint32_t Outputs)
{
    if (Inputs != (uint32_t)OD.InCount || Outputs != (uint32_t)OD.OutCount)
    {
        return -1;
    }
    return OD.DevCount;
}

/** Deliver every held send due by Step, in the order it was sent; trace each as faulted. */
static void OD_Release(uint64_t Step)
{
    uint32_t At = 0, Kept = 0;

    while (At < OD.HeldLen)
    {
        uint8_t        *R    = OD.Held + At;
        uint32_t        Len  = (uint32_t)(R[10] | (R[11] << 8));
        uint32_t        Size = OD_TRACE_HEAD + Len;
        uint64_t        Due  = 0;
        orrery_device  *Dev  = &OD.Dev[R[8]];
        const uint8_t  *Data = R + OD_TRACE_HEAD;
        int             i;

        for (i = 7; i >= 0; --i)
        {
            Due = (Due << 8) | R[i];
        }
        if (Due > Step)
        {
            memmove(OD.Held + Kept, R, Size);
            Kept += Size;
        }
        else if (R[9] == OD_TRACE_SERIAL_OUT)
        {
            OD_Trace(Dev, OD_TRACE_SERIAL_OUT | OD_TRACE_FAULTED, 0, Data, Len, NULL, 0);
            (void)Real_write(Dev->Master, Data, Len);
        }
        else
        {
            struct can_frame Frame;
            uint32_t         Id = (uint32_t)(R[12] | (R[13] << 8) | (R[14] << 16) | ((uint32_t)R[15] << 24));

            memset(&Frame, 0, sizeof(Frame));
            Frame.can_id  = Id;
            Frame.can_dlc = (uint8_t)Len;
            memcpy(Frame.data, Data, Len);
            OD_Trace(Dev, OD_TRACE_CAN_OUT | OD_TRACE_FAULTED, Id, Data, Len, NULL, 0);
            OD_CanDeliver(Dev->Bus, &Frame, CAN_MTU, Id, -1);
        }
        At += Size;
    }
    OD.HeldLen = Kept;
}

/** A step opened: its time, number and every input, in map order. */
void orrery_devices_step(uint64_t Step, double SimTimeS, const double *Inputs, uint32_t Count)
{
    int i;

    pthread_mutex_lock(&OD_Lock);
    if (Step <= OD.Step || OD.PastFrom == 0)
    {
        OD.PastFrom = Step;
        OD.HeldLen  = 0;
    }
    OD.Step  = Step;
    OD.TimeS = SimTimeS;
    for (i = 0; i < OD.InCount && (uint32_t)i < Count; ++i)
    {
        OD.InPast[Step % (OD_LATENCY_MAX + 1)][i] = Inputs[i];
        if (OD.Dev[OD.In[i].Device].Fault != OD_FAULT_STUCK)
        {
            OD.InValue[i] = Inputs[i];
        }
    }
    OD_Release(Step);
    for (i = 0; i < OD.DevCount; ++i)
    {
        OD.Dev[i].Rng = Step * 0x100000001B3ULL ^ (uint64_t)(i + 1);
        if (OD.Dev[i].M->on_step != NULL && !OD_Silent(&OD.Dev[i]))
        {
            OD.Dev[i].M->on_step(OD.Dev[i].Self);
        }
    }
    pthread_mutex_unlock(&OD_Lock);
}

/** The first device that closes the step and has outputs not yet written, or NULL. */
const char *orrery_devices_waiting(void)
{
    const char *Name = NULL;
    int         i;

    pthread_mutex_lock(&OD_Lock);
    for (i = 0; i < OD.OutCount && Name == NULL; ++i)
    {
        const orrery_device *D = &OD.Dev[OD.Out[i].Device];

        if (D->Closes && !OD_Silent(D) && !OD.OutWritten[i])
        {
            Name = OD.Dev[OD.Out[i].Device].Name;
        }
    }
    pthread_mutex_unlock(&OD_Lock);
    return Name;
}

/**
 * Copy every output and whether it was written since the last take, then clear the marks.
 * A silent device's outputs read zero, written: what it drives gets no command.
 */
uint32_t orrery_devices_take(double *Values, uint8_t *Written, uint32_t Count)
{
    uint32_t i;

    pthread_mutex_lock(&OD_Lock);
    for (i = 0; i < (uint32_t)OD.OutCount && i < Count; ++i)
    {
        bool Silent = OD_Silent(&OD.Dev[OD.Out[i].Device]);

        Values[i]        = Silent ? 0.0 : OD.OutValue[i];
        Written[i]       = Silent || OD.OutWritten[i];
        OD.OutWritten[i] = false;
    }
    pthread_mutex_unlock(&OD_Lock);
    return i;
}

/** Set one device's fault, OD_FAULT_NONE to clear it; unknown devices and codes are ignored. */
void orrery_devices_fault(uint32_t Device, uint32_t Fault, double Value)
{
    static const char *const Names[] = {"cleared", "silent", "stuck", "corrupt", "dropout", "latency"};
    orrery_device           *D;

    if (Device >= (uint32_t)OD.DevCount || Fault > OD_FAULT_LATENCY ||
        (Fault == OD_FAULT_LATENCY && !(Value >= 1 && Value <= OD_LATENCY_MAX)))
    {
        return;
    }
    pthread_mutex_lock(&OD_Lock);
    D = &OD.Dev[Device];
    if (D->Fault != Fault || D->FaultValue != Value)
    {
        D->Fault      = Fault;
        D->FaultValue = Value;
        if (Fault == OD_FAULT_CORRUPT || Fault == OD_FAULT_DROPOUT)
        {
            OD_Log(D, "fault %s, %g per %s", Names[Fault], Value,
                   Fault == OD_FAULT_CORRUPT ? "byte" : "transaction");
        }
        else if (Fault == OD_FAULT_LATENCY)
        {
            OD_Log(D, "fault latency, %g steps", Value);
        }
        else
        {
            OD_Log(D, "fault %s", Names[Fault]);
        }
    }
    pthread_mutex_unlock(&OD_Lock);
}

/**
 * Move the trace into Buf: whole records up to Cap bytes; the rest are counted in *Dropped,
 * with the records the buffer could not hold since the last call.
 */
uint32_t orrery_devices_trace(uint8_t *Buf, uint32_t Cap, uint32_t *Dropped)
{
    uint32_t Len = 0;
    uint32_t At  = 0;

    pthread_mutex_lock(&OD_Lock);
    *Dropped = OD.TraceDropped;
    while (At < OD.TraceLen)
    {
        uint32_t Size = OD_TRACE_HEAD + (uint32_t)(OD.Trace[At + 10] | (OD.Trace[At + 11] << 8));

        if (Len + Size <= Cap)
        {
            memcpy(Buf + Len, OD.Trace + At, Size);
            Len += Size;
        }
        else
        {
            (*Dropped)++;
        }
        At += Size;
    }
    OD.TraceLen     = 0;
    OD.TraceDropped = 0;
    pthread_mutex_unlock(&OD_Lock);
    return Len;
}

/* --------------------------------------------------------------------------
 * The map.
 */

static void OD_Die(const char *Fmt, ...)
{
    va_list Args;

    fputs("orrery_devices: ", stderr);
    va_start(Args, Fmt);
    vfprintf(stderr, Fmt, Args);
    va_end(Args);
    fputc('\n', stderr);
    _exit(1);
}

static bool OD_Copy(char *Dst, size_t Size, const char *Src)
{
    if (strlen(Src) >= Size)
    {
        return false;
    }
    memcpy(Dst, Src, strlen(Src) + 1);
    return true;
}

static long OD_Index(const char *Text, long Limit, unsigned Line)
{
    char *End;
    long  Value;

    errno = 0;
    Value = strtol(Text, &End, 0);
    if (errno != 0 || *End != '\0' || Value < 0 || Value >= Limit)
    {
        OD_Die("map line %u: %s is not an index below %ld", Line, Text, Limit);
    }
    return Value;
}

static int OD_BusFor(orrery_bus Kind, const char *Path)
{
    int i;

    for (i = 0; i < OD.BusCount; ++i)
    {
        if (strcmp(OD.Bus[i].Path, Path) == 0)
        {
            if (OD.Bus[i].Kind != Kind)
            {
                OD_Die("%s is placed as two kinds of bus", Path);
            }
            return i;
        }
    }
    if (OD.BusCount == OD_MAX_BUSES)
    {
        OD_Die("more than %d buses", OD_MAX_BUSES);
    }
    OD.Bus[OD.BusCount].Kind = Kind;
    (void)OD_Copy(OD.Bus[OD.BusCount].Path, OD_PATH_MAX, Path);
    return OD.BusCount++;
}

static void OD_ParseDevice(char **Tok, int Count, unsigned Line)
{
    struct orrery_device *D;
    long                  Address;
    int                   i;

    if (Count != 9)
    {
        OD_Die("map line %u: device takes index, name, bus, path, address, closes, library and model", Line);
    }
    if (OD_Index(Tok[1], OD_MAX_DEVICES, Line) != OD.DevCount)
    {
        OD_Die("map line %u: device indexes count from 0 in order", Line);
    }
    D = &OD.Dev[OD.DevCount];
    memset(D, 0, sizeof(*D));
    D->Index  = OD.DevCount;
    D->Master = -1;
    D->Hold   = -1;
    if (strcmp(Tok[3], "serial") == 0)
    {
        D->Kind = ORRERY_BUS_SERIAL;
    }
    else if (strcmp(Tok[3], "i2c") == 0)
    {
        D->Kind = ORRERY_BUS_I2C;
    }
    else if (strcmp(Tok[3], "can") == 0)
    {
        D->Kind = ORRERY_BUS_CAN;
    }
    else
    {
        OD_Die("map line %u: bus %s is not serial, i2c or can", Line, Tok[3]);
    }
    Address = OD_Index(Tok[5], 0x400, Line);
    if (!OD_Copy(D->Name, sizeof(D->Name), Tok[2]) || !OD_Copy(D->Library, sizeof(D->Library), Tok[7]) ||
        !OD_Copy(D->Model, sizeof(D->Model), Tok[8]))
    {
        OD_Die("map line %u: a name or path is too long", Line);
    }
    D->Address = (uint16_t)Address;
    D->Closes  = OD_Index(Tok[6], 2, Line) == 1;
    D->Bus     = OD_BusFor(D->Kind, Tok[4]);
    for (i = 0; i < OD.DevCount; ++i)
    {
        const struct orrery_device *Other = &OD.Dev[i];

        if (Other->Bus == D->Bus && (D->Kind == ORRERY_BUS_SERIAL ||
                                     (D->Kind == ORRERY_BUS_I2C && Other->Address == D->Address)))
        {
            OD_Die("map line %u: %s and %s share %s", Line, Other->Name, D->Name, Tok[4]);
        }
    }
    OD.DevCount++;
}

static void OD_ParseSlot(OD_Slot_t *Slots, int *Count, int Limit, char **Tok, int Tokens, unsigned Line)
{
    OD_Slot_t *S;

    if (Tokens < 4)
    {
        OD_Die("map line %u: %s takes index, device and name first", Line, Tok[0]);
    }
    if (OD_Index(Tok[1], Limit, Line) != *Count)
    {
        OD_Die("map line %u: %s indexes count from 0 in order", Line, Tok[0]);
    }
    S         = &Slots[*Count];
    S->Device = (int)OD_Index(Tok[2], OD.DevCount, Line);
    if (!OD_Copy(S->Name, sizeof(S->Name), Tok[3]))
    {
        OD_Die("map line %u: name %s is too long", Line, Tok[3]);
    }
    (*Count)++;
}

static void OD_ParseLine(char *Line, unsigned LineNo)
{
    char *Tok[OD_MAX_TOKENS];
    char *Save = NULL;
    char *Hash = strchr(Line, '#');
    char *Word;
    int   Count = 0;

    if (Hash != NULL)
    {
        *Hash = '\0';
    }
    for (Word = strtok_r(Line, " \t\r", &Save); Word != NULL && Count < OD_MAX_TOKENS;
         Word = strtok_r(NULL, " \t\r", &Save))
    {
        Tok[Count++] = Word;
    }
    if (Count == 0)
    {
        return;
    }
    if (strcmp(Tok[0], "device") == 0)
    {
        OD_ParseDevice(Tok, Count, LineNo);
    }
    else if (strcmp(Tok[0], "dcfg") == 0)
    {
        OD_Config_t *C;

        if (Count != 4 || OD.CfgCount == OD_MAX_CONFIG)
        {
            OD_Die("map line %u: dcfg takes device, key and value, %d at most", LineNo, OD_MAX_CONFIG);
        }
        C         = &OD.Cfg[OD.CfgCount];
        C->Device = (int)OD_Index(Tok[1], OD.DevCount, LineNo);
        if (!OD_Copy(C->Key, sizeof(C->Key), Tok[2]) || !OD_Copy(C->Value, sizeof(C->Value), Tok[3]))
        {
            OD_Die("map line %u: a config key or value is too long", LineNo);
        }
        OD.CfgCount++;
    }
    else if (strcmp(Tok[0], "din") == 0)
    {
        OD_ParseSlot(OD.In, &OD.InCount, OD_MAX_INPUTS, Tok, Count, LineNo);
    }
    else if (strcmp(Tok[0], "dout") == 0)
    {
        OD_ParseSlot(OD.Out, &OD.OutCount, OD_MAX_OUTPUTS, Tok, Count, LineNo);
    }
}

static void OD_LoadModel(struct orrery_device *D)
{
    char        Path[OD_PATH_MAX + 2];
    void       *Lib;
    const orrery_device_model *(*Entry)(const char *);
    const orrery_device_model *M;

    snprintf(Path, sizeof(Path), "%s%s", D->Library[0] == '/' ? "" : "./", D->Library);
    Lib = dlopen(Path, RTLD_NOW | RTLD_LOCAL);
    if (Lib == NULL)
    {
        OD_Die("%s: cannot load %s: %s", D->Name, Path, dlerror());
    }
    *(void **)&Entry = dlsym(Lib, "orrery_device_lookup");
    if (Entry == NULL)
    {
        OD_Die("%s: %s exports no orrery_device_lookup", D->Name, Path);
    }
    M = Entry(D->Model);
    if (M == NULL)
    {
        OD_Die("%s: %s has no model %s", D->Name, Path, D->Model);
    }
    if (M->abi != ORRERY_DEVICE_ABI)
    {
        OD_Die("%s: model %s is built for device ABI %d; this host runs %d", D->Name, D->Model, M->abi,
               ORRERY_DEVICE_ABI);
    }
    if (M->create == NULL || (D->Kind == ORRERY_BUS_I2C && M->on_i2c == NULL))
    {
        OD_Die("%s: model %s does not serve an %s device", D->Name, D->Model,
               D->Kind == ORRERY_BUS_I2C ? "i2c" : "its");
    }
    D->M    = M;
    D->Self = M->create(&OD_Host, D);
    if (D->Self == NULL)
    {
        OD_Die("%s: model %s refused its configuration", D->Name, D->Model);
    }
}

__attribute__((constructor)) static void OD_Init(void)
{
    const char *Path = getenv("ORRERY_DEVICES_MAP");
    static char Text[OD_MAP_MAX + 1];
    FILE       *File;
    size_t      Have;
    char       *Line;
    unsigned    LineNo = 0;
    int         i;

    OD_Resolve();
    if (Path == NULL || Path[0] == '\0')
    {
        Path = "cf/orrery_link.map";
    }
    File = fopen(Path, "r");
    if (File == NULL)
    {
        return;
    }
    Have = fread(Text, 1, OD_MAP_MAX, File);
    fclose(File);
    Text[Have] = '\0';
    for (Line = Text; Line != NULL;)
    {
        char *Next = strchr(Line, '\n');

        if (Next != NULL)
        {
            *Next++ = '\0';
        }
        OD_ParseLine(Line, ++LineNo);
        Line = Next;
    }
    if (OD.DevCount == 0)
    {
        return;
    }
    OD.Fd = calloc(OD_MAX_FDS, sizeof(OD_Fd_t));
    if (OD.Fd == NULL)
    {
        OD_Die("no memory for the descriptor table");
    }
    for (i = 0; i < OD.DevCount; ++i)
    {
        OD_LoadModel(&OD.Dev[i]);
    }
    OD.Loaded = true;
    for (i = 0; i < OD.DevCount; ++i)
    {
        const struct orrery_device *D = &OD.Dev[i];
        static const char *const    Kinds[] = {"", "serial", "i2c", "can"};

        fprintf(stderr, "orrery_devices: %s on %s %s", D->Name, Kinds[D->Kind], OD.Bus[D->Bus].Path);
        if (D->Kind == ORRERY_BUS_I2C)
        {
            fprintf(stderr, " at 0x%02x", D->Address);
        }
        fprintf(stderr, " (%s from %s)%s\n", D->Model, D->Library, D->Closes ? ", closes the step" : "");
    }
}

/* --------------------------------------------------------------------------
 * Routing.
 */

static OD_Fd_t *OD_Routed(int Fd)
{
    if (!OD.Loaded || Fd < 0 || Fd >= OD_MAX_FDS || OD.Fd[Fd].Kind == 0)
    {
        return NULL;
    }
    return &OD.Fd[Fd];
}

static OD_Fd_t *OD_Claim(int Fd, orrery_bus Kind, int Bus, int Device)
{
    OD_Fd_t *E = &OD.Fd[Fd];

    memset(E, 0, sizeof(*E));
    E->Kind   = Kind;
    E->Bus    = Bus;
    E->Device = Device;
    E->Peer   = -1;
    if (Fd > OD.MaxFd)
    {
        OD.MaxFd = Fd;
    }
    return E;
}

/** Open the pseudo-terminal a serial device answers on, raw, once. */
static bool OD_OpenLine(struct orrery_device *D)
{
    struct termios Mode;
    int            Master;

    if (D->Master >= 0)
    {
        return true;
    }
    Master = posix_openpt(O_RDWR | O_NOCTTY);
    if (Master < 0 || grantpt(Master) != 0 || unlockpt(Master) != 0 ||
        ptsname_r(Master, D->Slave, sizeof(D->Slave)) != 0)
    {
        OD_Log(D, "no pseudo-terminal: %s", strerror(errno));
        if (Master >= 0)
        {
            Real_close(Master);
        }
        return false;
    }
    fcntl(Master, F_SETFL, fcntl(Master, F_GETFL) | O_NONBLOCK);
    fcntl(Master, F_SETFD, FD_CLOEXEC);
    D->Hold = Real_open(D->Slave, O_RDWR | O_NOCTTY | O_CLOEXEC);
    if (D->Hold >= 0 && tcgetattr(D->Hold, &Mode) == 0)
    {
        cfmakeraw(&Mode);
        tcsetattr(D->Hold, TCSANOW, &Mode);
    }
    D->Master = Master;
    return true;
}

/** Open a device path; false when Path is no device's. */
static bool OD_Open(const char *Path, int Flags, int *Result)
{
    int i;

    if (!OD.Loaded || Path == NULL)
    {
        return false;
    }
    for (i = 0; i < OD.BusCount; ++i)
    {
        if (OD.Bus[i].Kind != ORRERY_BUS_CAN && strcmp(OD.Bus[i].Path, Path) == 0)
        {
            break;
        }
    }
    if (i == OD.BusCount)
    {
        return false;
    }
    pthread_mutex_lock(&OD_Lock);
    if (OD.Bus[i].Kind == ORRERY_BUS_SERIAL)
    {
        int Dev;

        for (Dev = 0; OD.Dev[Dev].Bus != i; ++Dev)
        {
        }
        *Result = -1;
        if (OD_OpenLine(&OD.Dev[Dev]))
        {
            *Result = Real_open(OD.Dev[Dev].Slave, (Flags & ~(O_CREAT | O_TRUNC)) | O_NOCTTY);
        }
        if (*Result >= OD_MAX_FDS)
        {
            Real_close(*Result);
            *Result = -1;
            errno   = EMFILE;
        }
        if (*Result >= 0)
        {
            OD_Claim(*Result, ORRERY_BUS_SERIAL, i, Dev);
        }
    }
    else
    {
        *Result = Real_open("/dev/null", O_RDWR | (Flags & (O_CLOEXEC | O_NONBLOCK)));
        if (*Result >= OD_MAX_FDS)
        {
            Real_close(*Result);
            *Result = -1;
            errno   = EMFILE;
        }
        if (*Result >= 0)
        {
            OD_Claim(*Result, ORRERY_BUS_I2C, i, -1);
        }
    }
    pthread_mutex_unlock(&OD_Lock);
    return true;
}

static mode_t OD_Mode(int Flags, va_list Args)
{
    return (Flags & (O_CREAT | O_TMPFILE)) ? (mode_t)va_arg(Args, int) : 0;
}

int open(const char *Path, int Flags, ...)
{
    va_list Args;
    mode_t  Mode;
    int     Fd;

    OD_Resolve();
    va_start(Args, Flags);
    Mode = OD_Mode(Flags, Args);
    va_end(Args);
    if (OD_Open(Path, Flags, &Fd))
    {
        return Fd;
    }
    return Real_open(Path, Flags, Mode);
}

int open64(const char *Path, int Flags, ...)
{
    va_list Args;
    mode_t  Mode;
    int     Fd;

    OD_Resolve();
    va_start(Args, Flags);
    Mode = OD_Mode(Flags, Args);
    va_end(Args);
    if (OD_Open(Path, Flags, &Fd))
    {
        return Fd;
    }
    return Real_open64(Path, Flags, Mode);
}

int openat(int Dir, const char *Path, int Flags, ...)
{
    va_list Args;
    mode_t  Mode;
    int     Fd;

    OD_Resolve();
    va_start(Args, Flags);
    Mode = OD_Mode(Flags, Args);
    va_end(Args);
    if (Path[0] == '/' && OD_Open(Path, Flags, &Fd))
    {
        return Fd;
    }
    return Real_openat(Dir, Path, Flags, Mode);
}

int __open_2(const char *Path, int Flags)
{
    return open(Path, Flags);
}

int __open64_2(const char *Path, int Flags)
{
    return open64(Path, Flags);
}

int close(int Fd)
{
    OD_Fd_t *E;

    OD_Resolve();
    E = OD_Routed(Fd);
    if (E != NULL)
    {
        pthread_mutex_lock(&OD_Lock);
        if (E->Peer >= 0)
        {
            Real_close(E->Peer);
        }
        memset(E, 0, sizeof(*E));
        pthread_mutex_unlock(&OD_Lock);
    }
    return Real_close(Fd);
}

/* --------------------------------------------------------------------------
 * I2C.
 */

static struct orrery_device *OD_I2cDevice(int Bus, uint16_t Address)
{
    int i;

    for (i = 0; i < OD.DevCount; ++i)
    {
        if (OD.Dev[i].Kind == ORRERY_BUS_I2C && OD.Dev[i].Bus == Bus && OD.Dev[i].Address == Address)
        {
            return &OD.Dev[i];
        }
    }
    return NULL;
}

/** One transfer on Bus; -1 with errno ENXIO when nothing at Address acknowledges. */
static int OD_I2c(int Bus, uint16_t Address, const uint8_t *Wr, size_t NWr, uint8_t *Rd, size_t NRd)
{
    struct orrery_device *D;
    int                   Status;

    pthread_mutex_lock(&OD_Lock);
    D = OD_I2cDevice(Bus, Address);
    if (Rd != NULL && NRd > 0)
    {
        memset(Rd, 0xFF, NRd);
    }
    if (D == NULL)
    {
        Status = -1;
    }
    else if (OD_Lost(D))
    {
        Status = -1;
        OD_Trace(D, OD_TRACE_I2C_NAK | OD_TRACE_FAULTED, Address | ((uint32_t)NWr << 16), Wr, NWr, NULL, 0);
    }
    else
    {
        Status = D->M->on_i2c(D->Self, Wr, NWr, Rd, NRd);
        if (Status != 0)
        {
            OD_Trace(D, OD_TRACE_I2C_NAK, Address | ((uint32_t)NWr << 16), Wr, NWr, NULL, 0);
        }
        else
        {
            bool Altered = OD_Corrupt(D, Rd, NRd) || OD_Latency(D) > 0;

            OD_Trace(D, OD_TRACE_I2C | (Altered ? OD_TRACE_FAULTED : 0), Address | ((uint32_t)NWr << 16), Wr,
                     NWr, Rd, NRd);
        }
    }
    pthread_mutex_unlock(&OD_Lock);
    if (Status != 0)
    {
        errno = ENXIO;
        return -1;
    }
    return 0;
}

static int OD_I2cRdwr(const OD_Fd_t *E, struct i2c_rdwr_ioctl_data *Data)
{
    uint32_t i;

    if (Data == NULL || Data->nmsgs > OD_RDWR_MAX)
    {
        errno = EINVAL;
        return -1;
    }
    for (i = 0; i < Data->nmsgs; ++i)
    {
        struct i2c_msg *M    = &Data->msgs[i];
        struct i2c_msg *Next = (i + 1 < Data->nmsgs) ? &Data->msgs[i + 1] : NULL;
        int             Status;

        if (!(M->flags & I2C_M_RD) && Next != NULL && (Next->flags & I2C_M_RD) && Next->addr == M->addr)
        {
            Status = OD_I2c(E->Bus, M->addr, M->buf, M->len, Next->buf, Next->len);
            ++i;
        }
        else if (M->flags & I2C_M_RD)
        {
            Status = OD_I2c(E->Bus, M->addr, NULL, 0, M->buf, M->len);
        }
        else
        {
            Status = OD_I2c(E->Bus, M->addr, M->buf, M->len, NULL, 0);
        }
        if (Status != 0)
        {
            return -1;
        }
    }
    return (int)Data->nmsgs;
}

/** An SMBus transaction as the i2c-dev driver emulates it on a plain I2C adapter. */
static int OD_I2cSmbus(const OD_Fd_t *E, struct i2c_smbus_ioctl_data *S)
{
    union i2c_smbus_data *D    = S->data;
    bool                  Read = (S->read_write == I2C_SMBUS_READ);
    uint8_t               Wr[I2C_SMBUS_BLOCK_MAX + 3];
    uint8_t               Rd[I2C_SMBUS_BLOCK_MAX + 2];
    size_t                Len;

    Wr[0] = S->command;
    switch (S->size)
    {
        case I2C_SMBUS_QUICK:
            return OD_I2c(E->Bus, E->Address, NULL, 0, NULL, 0);
        case I2C_SMBUS_BYTE:
            if (Read)
            {
                if (OD_I2c(E->Bus, E->Address, NULL, 0, Rd, 1) != 0)
                {
                    return -1;
                }
                D->byte = Rd[0];
                return 0;
            }
            return OD_I2c(E->Bus, E->Address, Wr, 1, NULL, 0);
        case I2C_SMBUS_BYTE_DATA:
            if (Read)
            {
                if (OD_I2c(E->Bus, E->Address, Wr, 1, Rd, 1) != 0)
                {
                    return -1;
                }
                D->byte = Rd[0];
                return 0;
            }
            Wr[1] = D->byte;
            return OD_I2c(E->Bus, E->Address, Wr, 2, NULL, 0);
        case I2C_SMBUS_WORD_DATA:
        case I2C_SMBUS_PROC_CALL:
            if (!Read || S->size == I2C_SMBUS_PROC_CALL)
            {
                Wr[1] = (uint8_t)(D->word & 0xFF);
                Wr[2] = (uint8_t)(D->word >> 8);
            }
            if (!Read && S->size == I2C_SMBUS_WORD_DATA)
            {
                return OD_I2c(E->Bus, E->Address, Wr, 3, NULL, 0);
            }
            if (OD_I2c(E->Bus, E->Address, Wr, S->size == I2C_SMBUS_PROC_CALL ? 3 : 1, Rd, 2) != 0)
            {
                return -1;
            }
            D->word = (uint16_t)(Rd[0] | (Rd[1] << 8));
            return 0;
        case I2C_SMBUS_BLOCK_DATA:
            if (Read)
            {
                if (OD_I2c(E->Bus, E->Address, Wr, 1, Rd, I2C_SMBUS_BLOCK_MAX + 1) != 0)
                {
                    return -1;
                }
                if (Rd[0] == 0 || Rd[0] > I2C_SMBUS_BLOCK_MAX)
                {
                    errno = EPROTO;
                    return -1;
                }
                memcpy(D->block, Rd, (size_t)Rd[0] + 1);
                return 0;
            }
            Len = D->block[0];
            if (Len == 0 || Len > I2C_SMBUS_BLOCK_MAX)
            {
                errno = EINVAL;
                return -1;
            }
            memcpy(Wr + 1, D->block, Len + 1);
            return OD_I2c(E->Bus, E->Address, Wr, Len + 2, NULL, 0);
        case I2C_SMBUS_I2C_BLOCK_DATA:
            Len = D->block[0];
            if (Len == 0 || Len > I2C_SMBUS_BLOCK_MAX)
            {
                errno = EINVAL;
                return -1;
            }
            if (Read)
            {
                return OD_I2c(E->Bus, E->Address, Wr, 1, D->block + 1, Len);
            }
            memcpy(Wr + 1, D->block + 1, Len);
            return OD_I2c(E->Bus, E->Address, Wr, Len + 1, NULL, 0);
        default:
            errno = EOPNOTSUPP;
            return -1;
    }
}

static int OD_I2cIoctl(OD_Fd_t *E, unsigned long Request, void *Arg)
{
    switch (Request)
    {
        case I2C_SLAVE:
        case I2C_SLAVE_FORCE:
            if ((unsigned long)Arg > 0x3FF)
            {
                errno = EINVAL;
                return -1;
            }
            E->Address = (uint16_t)(unsigned long)Arg;
            return 0;
        case I2C_TENBIT:
        case I2C_PEC:
        case I2C_RETRIES:
        case I2C_TIMEOUT:
            return 0;
        case I2C_FUNCS:
            *(unsigned long *)Arg = I2C_FUNC_I2C | I2C_FUNC_SMBUS_EMUL;
            return 0;
        case I2C_RDWR:
            return OD_I2cRdwr(E, Arg);
        case I2C_SMBUS:
            return OD_I2cSmbus(E, Arg);
        default:
            errno = ENOTTY;
            return -1;
    }
}

/* --------------------------------------------------------------------------
 * CAN.
 */

static int OD_CanBus(const char *Name)
{
    int i;

    for (i = 0; i < OD.BusCount; ++i)
    {
        if (OD.Bus[i].Kind == ORRERY_BUS_CAN && strcmp(OD.Bus[i].Path, Name) == 0)
        {
            return i;
        }
    }
    return -1;
}

static bool OD_HasCan(void)
{
    int i;

    for (i = 0; OD.Loaded && i < OD.BusCount; ++i)
    {
        if (OD.Bus[i].Kind == ORRERY_BUS_CAN)
        {
            return true;
        }
    }
    return false;
}

int socket(int Domain, int Type, int Protocol)
{
    int Pair[2];
    int Flags = Type & (SOCK_NONBLOCK | SOCK_CLOEXEC);

    OD_Resolve();
    if (Domain != PF_CAN || (Type & ~Flags) != SOCK_RAW || Protocol != CAN_RAW || !OD_HasCan())
    {
        return Real_socket(Domain, Type, Protocol);
    }
    if (socketpair(AF_UNIX, SOCK_SEQPACKET | Flags, 0, Pair) != 0)
    {
        return -1;
    }
    if (Pair[0] >= OD_MAX_FDS || Pair[1] >= OD_MAX_FDS)
    {
        Real_close(Pair[0]);
        Real_close(Pair[1]);
        errno = EMFILE;
        return -1;
    }
    fcntl(Pair[1], F_SETFL, fcntl(Pair[1], F_GETFL) | O_NONBLOCK);
    fcntl(Pair[1], F_SETFD, FD_CLOEXEC);
    pthread_mutex_lock(&OD_Lock);
    {
        OD_Fd_t *E = OD_Claim(Pair[0], ORRERY_BUS_CAN, -1, -1);

        E->Peer     = Pair[1];
        E->Loopback = true;
        E->Filters  = -1;
    }
    pthread_mutex_unlock(&OD_Lock);
    return Pair[0];
}

int bind(int Fd, __CONST_SOCKADDR_ARG Arg, socklen_t Len)
{
    const struct sockaddr *Addr = Arg.__sockaddr__;
    struct sockaddr_can    Can;
    OD_Fd_t               *E;

    OD_Resolve();
    E = OD_Routed(Fd);
    if (E == NULL || E->Kind != ORRERY_BUS_CAN)
    {
        return Real_bind(Fd, Addr, Len);
    }
    if (Addr == NULL || Len < sizeof(Can))
    {
        errno = EINVAL;
        return -1;
    }
    memcpy(&Can, Addr, sizeof(Can));
    if (Can.can_family != AF_CAN)
    {
        errno = EINVAL;
        return -1;
    }
    pthread_mutex_lock(&OD_Lock);
    if (Can.can_ifindex == 0)
    {
        E->AnyBus = true;
        E->Bus    = -1;
    }
    else if (Can.can_ifindex >= OD_IFINDEX_BASE && Can.can_ifindex < OD_IFINDEX_BASE + OD.BusCount &&
             OD.Bus[Can.can_ifindex - OD_IFINDEX_BASE].Kind == ORRERY_BUS_CAN)
    {
        E->AnyBus = false;
        E->Bus    = Can.can_ifindex - OD_IFINDEX_BASE;
    }
    else
    {
        pthread_mutex_unlock(&OD_Lock);
        errno = ENODEV;
        return -1;
    }
    pthread_mutex_unlock(&OD_Lock);
    return 0;
}

int setsockopt(int Fd, int Level, int Name, const void *Value, socklen_t Len)
{
    OD_Fd_t *E;
    int      Flag = 0;

    OD_Resolve();
    E = OD_Routed(Fd);
    if (E == NULL || E->Kind != ORRERY_BUS_CAN || Level != SOL_CAN_RAW)
    {
        return Real_setsockopt(Fd, Level, Name, Value, Len);
    }
    if (Name != CAN_RAW_FILTER && Value != NULL && Len >= sizeof(int))
    {
        memcpy(&Flag, Value, sizeof(int));
    }
    pthread_mutex_lock(&OD_Lock);
    switch (Name)
    {
        case CAN_RAW_FILTER:
            if (Len % sizeof(struct can_filter) != 0 || Len / sizeof(struct can_filter) > OD_MAX_FILTERS ||
                (Len > 0 && Value == NULL))
            {
                pthread_mutex_unlock(&OD_Lock);
                errno = EINVAL;
                return -1;
            }
            E->Filters = (int)(Len / sizeof(struct can_filter));
            if (Len > 0)
            {
                memcpy(E->Filter, Value, Len);
            }
            break;
        case CAN_RAW_LOOPBACK:
            E->Loopback = Flag != 0;
            break;
        case CAN_RAW_RECV_OWN_MSGS:
            E->RecvOwn = Flag != 0;
            break;
        case CAN_RAW_FD_FRAMES:
            E->FdFrames = Flag != 0;
            break;
        default:
            break;
    }
    pthread_mutex_unlock(&OD_Lock);
    return 0;
}

unsigned int if_nametoindex(const char *Name)
{
    int Bus;

    OD_Resolve();
    Bus = (OD.Loaded && Name != NULL) ? OD_CanBus(Name) : -1;
    return Bus >= 0 ? (unsigned int)(OD_IFINDEX_BASE + Bus) : Real_if_nametoindex(Name);
}

static int OD_CanIoctl(int Fd, unsigned long Request, void *Arg)
{
    struct ifreq *Req = Arg;
    int           Bus;

    switch (Request)
    {
        case SIOCGIFINDEX:
            Bus = OD_CanBus(Req->ifr_name);
            if (Bus < 0)
            {
                errno = ENODEV;
                return -1;
            }
            Req->ifr_ifindex = OD_IFINDEX_BASE + Bus;
            return 0;
        case SIOCGIFFLAGS:
            if (OD_CanBus(Req->ifr_name) < 0)
            {
                errno = ENODEV;
                return -1;
            }
            Req->ifr_flags = IFF_UP | IFF_RUNNING | IFF_NOARP;
            return 0;
        case SIOCGIFMTU:
            Req->ifr_mtu = CAN_MTU;
            return 0;
        default:
            return Real_ioctl(Fd, Request, Arg);
    }
}

/** A frame a driver sends: the bus's models take it, then the other sockets on the bus. */
static ssize_t OD_CanSend(int Fd, OD_Fd_t *E, const void *Buf, size_t Len, int Bus)
{
    const struct canfd_frame *Frame = Buf;
    int                       i;

    if (Len != CAN_MTU && !(E->FdFrames && Len == CANFD_MTU))
    {
        errno = EINVAL;
        return -1;
    }
    if (Bus < 0)
    {
        errno = ENXIO;
        return -1;
    }
    pthread_mutex_lock(&OD_Lock);
    for (i = 0; i < OD.DevCount; ++i)
    {
        struct orrery_device *D = &OD.Dev[i];
        bool                  Lost;

        if (D->Kind != ORRERY_BUS_CAN || D->Bus != Bus)
        {
            continue;
        }
        Lost = OD_Lost(D);
        OD_Trace(D, OD_TRACE_CAN_IN | (Lost ? OD_TRACE_FAULTED : 0), Frame->can_id, Frame->data, Frame->len,
                 NULL, 0);
        if (D->M->on_can != NULL && !Lost)
        {
            D->M->on_can(D->Self, Frame->can_id, Frame->data, Frame->len);
        }
    }
    OD_CanDeliver(Bus, Buf, Len, Frame->can_id, Fd);
    pthread_mutex_unlock(&OD_Lock);
    return (ssize_t)Len;
}

/* --------------------------------------------------------------------------
 * Reads, writes and ioctls on routed descriptors.
 */

int ioctl(int Fd, unsigned long Request, ...)
{
    va_list  Args;
    void    *Arg;
    OD_Fd_t *E;

    va_start(Args, Request);
    Arg = va_arg(Args, void *);
    va_end(Args);
    OD_Resolve();
    E = OD_Routed(Fd);
    if (E != NULL && E->Kind == ORRERY_BUS_I2C)
    {
        return OD_I2cIoctl(E, Request, Arg);
    }
    if (E != NULL && E->Kind == ORRERY_BUS_CAN)
    {
        return OD_CanIoctl(Fd, Request, Arg);
    }
    return Real_ioctl(Fd, Request, Arg);
}

ssize_t read(int Fd, void *Buf, size_t Len)
{
    OD_Fd_t *E;

    OD_Resolve();
    E = OD_Routed(Fd);
    if (E != NULL && E->Kind == ORRERY_BUS_I2C)
    {
        return OD_I2c(E->Bus, E->Address, NULL, 0, Buf, Len) == 0 ? (ssize_t)Len : -1;
    }
    return Real_read(Fd, Buf, Len);
}

ssize_t write(int Fd, const void *Buf, size_t Len)
{
    OD_Fd_t *E;

    OD_Resolve();
    E = OD_Routed(Fd);
    if (E == NULL)
    {
        return Real_write(Fd, Buf, Len);
    }
    if (E->Kind == ORRERY_BUS_I2C)
    {
        return OD_I2c(E->Bus, E->Address, Buf, Len, NULL, 0) == 0 ? (ssize_t)Len : -1;
    }
    if (E->Kind == ORRERY_BUS_CAN)
    {
        return OD_CanSend(Fd, E, Buf, Len, E->AnyBus ? -1 : E->Bus);
    }
    pthread_mutex_lock(&OD_Lock);
    if (Len > 0)
    {
        struct orrery_device *D    = &OD.Dev[E->Device];
        bool                  Lost = OD_Lost(D);

        OD_Trace(D, OD_TRACE_SERIAL_IN | (Lost ? OD_TRACE_FAULTED : 0), 0, Buf, Len, NULL, 0);
        if (D->M->on_bytes != NULL && !Lost)
        {
            D->M->on_bytes(D->Self, Buf, Len);
        }
    }
    pthread_mutex_unlock(&OD_Lock);
    return (ssize_t)Len;
}

ssize_t send(int Fd, const void *Buf, size_t Len, int Flags)
{
    OD_Fd_t *E;

    OD_Resolve();
    E = OD_Routed(Fd);
    if (E != NULL && E->Kind == ORRERY_BUS_CAN)
    {
        return OD_CanSend(Fd, E, Buf, Len, E->AnyBus ? -1 : E->Bus);
    }
    return Real_send(Fd, Buf, Len, Flags);
}

ssize_t sendto(int Fd, const void *Buf, size_t Len, int Flags, __CONST_SOCKADDR_ARG Arg, socklen_t ToLen)
{
    const struct sockaddr *To = Arg.__sockaddr__;
    struct sockaddr_can    Can;
    OD_Fd_t               *E;
    int                    Bus;

    OD_Resolve();
    E = OD_Routed(Fd);
    if (E == NULL || E->Kind != ORRERY_BUS_CAN)
    {
        return Real_sendto(Fd, Buf, Len, Flags, To, ToLen);
    }
    Bus = E->AnyBus ? -1 : E->Bus;
    if (To != NULL && ToLen >= sizeof(Can))
    {
        memcpy(&Can, To, sizeof(Can));
        Bus = Can.can_ifindex == 0 ? Bus : Can.can_ifindex - OD_IFINDEX_BASE;
        if (Bus < 0 || Bus >= OD.BusCount || OD.Bus[Bus].Kind != ORRERY_BUS_CAN)
        {
            errno = ENXIO;
            return -1;
        }
    }
    return OD_CanSend(Fd, E, Buf, Len, Bus);
}
