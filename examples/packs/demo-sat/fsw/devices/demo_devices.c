/*
 * demo-sat's device models (docs/pack-devices.md): what demo_io's drivers talk to.
 *
 *   demo_gyro     I2C rate gyro: register 0x00 reads 0xD5; 0x10-0x15 hold the body rate,
 *                 three big-endian int16 of `lsb` rad/s each (config, default 1e-4).
 *   demo_wheels   CAN wheel controllers: frame 0x100+i (float32, little-endian) commands
 *                 wheel i's motor torque [N m]; each step frame 0x180+i reports its speed.
 *   demo_tracker  Serial star tracker: after "STREAM ON\r\n" it sends, each step,
 *                 "$ATT,<step>,<q0>,<q1>,<q2>,<q3>*<xor>\r\n".
 */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "orrery_device.h"

#define DEMO_WHEELS        3
#define DEMO_GYRO_WHO_AM_I 0xD5
#define DEMO_GYRO_RATES    0x10
#define DEMO_WHEEL_CMD     0x100
#define DEMO_WHEEL_SPEED   0x180
#define DEMO_LINE_MAX      64

/* --------------------------------------------------------------------------
 * demo_gyro
 */

typedef struct
{
    const orrery_device_host *Host;
    orrery_device            *Dev;
    int                       Rate[3];
    double                    Lsb;
    uint8_t                   Pointer;
} DemoGyro_t;

static void *DemoGyro_Create(const orrery_device_host *Host, orrery_device *Dev)
{
    static const char *const Names[3] = {"rate_x", "rate_y", "rate_z"};
    DemoGyro_t              *G        = calloc(1, sizeof(*G));
    const char              *Lsb      = Host->config(Dev, "lsb");
    int                      i;

    if (G == NULL)
    {
        return NULL;
    }
    G->Host = Host;
    G->Dev  = Dev;
    G->Lsb  = Lsb ? strtod(Lsb, NULL) : 1e-4;
    for (i = 0; i < 3; ++i)
    {
        G->Rate[i] = Host->input(Dev, Names[i]);
        if (G->Rate[i] < 0 || !(G->Lsb > 0.0))
        {
            Host->log(Dev, "needs inputs rate_x, rate_y and rate_z and a positive lsb");
            free(G);
            return NULL;
        }
    }
    return G;
}

static uint8_t DemoGyro_Register(DemoGyro_t *G, uint8_t Reg)
{
    double Value;
    long   Counts;

    if (Reg == 0x00)
    {
        return DEMO_GYRO_WHO_AM_I;
    }
    if (Reg < DEMO_GYRO_RATES || Reg >= DEMO_GYRO_RATES + 6)
    {
        return 0;
    }
    Value  = G->Host->read(G->Dev, G->Rate[(Reg - DEMO_GYRO_RATES) / 2]) / G->Lsb;
    Counts = lround(fmax(-32768.0, fmin(32767.0, Value)));
    return (uint8_t)(((Reg - DEMO_GYRO_RATES) % 2 == 0) ? ((uint16_t)Counts >> 8) : ((uint16_t)Counts & 0xFF));
}

/** A write sets the register pointer; a read returns registers from it, advancing. */
static int DemoGyro_I2c(void *Self, const uint8_t *Wr, size_t NWr, uint8_t *Rd, size_t NRd)
{
    DemoGyro_t *G = Self;
    size_t      i;

    if (NWr > 0)
    {
        G->Pointer = Wr[0];
    }
    for (i = 0; i < NRd; ++i)
    {
        Rd[i] = DemoGyro_Register(G, G->Pointer++);
    }
    return 0;
}

static void Demo_Free(void *Self)
{
    free(Self);
}

static const orrery_device_model DemoGyro = {
    .abi     = ORRERY_DEVICE_ABI,
    .create  = DemoGyro_Create,
    .on_i2c  = DemoGyro_I2c,
    .destroy = Demo_Free,
};

/* --------------------------------------------------------------------------
 * demo_wheels
 */

typedef struct
{
    const orrery_device_host *Host;
    orrery_device            *Dev;
    int                       Speed[DEMO_WHEELS];
    int                       Torque[DEMO_WHEELS];
} DemoWheels_t;

static void *DemoWheels_Create(const orrery_device_host *Host, orrery_device *Dev)
{
    DemoWheels_t *W = calloc(1, sizeof(*W));
    char          Name[16];
    int           i;

    if (W == NULL)
    {
        return NULL;
    }
    W->Host = Host;
    W->Dev  = Dev;
    for (i = 0; i < DEMO_WHEELS; ++i)
    {
        snprintf(Name, sizeof(Name), "speed_%d", i);
        W->Speed[i] = Host->input(Dev, Name);
        snprintf(Name, sizeof(Name), "torque_%d", i);
        W->Torque[i] = Host->output(Dev, Name);
        if (W->Speed[i] < 0 || W->Torque[i] < 0)
        {
            Host->log(Dev, "needs inputs speed_0..2 and outputs torque_0..2");
            free(W);
            return NULL;
        }
    }
    return W;
}

static void DemoWheels_Step(void *Self)
{
    DemoWheels_t *W = Self;
    uint8_t       Data[4];
    float         Speed;
    int           i;

    for (i = 0; i < DEMO_WHEELS; ++i)
    {
        Speed = (float)W->Host->read(W->Dev, W->Speed[i]);
        memcpy(Data, &Speed, sizeof(Data));
        W->Host->send_can(W->Dev, DEMO_WHEEL_SPEED + (uint32_t)i, Data, sizeof(Data));
    }
}

static void DemoWheels_Can(void *Self, uint32_t CanId, const uint8_t *Data, uint8_t Len)
{
    DemoWheels_t *W = Self;
    float         Torque;

    if (CanId < DEMO_WHEEL_CMD || CanId >= DEMO_WHEEL_CMD + DEMO_WHEELS || Len != sizeof(Torque))
    {
        return;
    }
    memcpy(&Torque, Data, sizeof(Torque));
    W->Host->write(W->Dev, W->Torque[CanId - DEMO_WHEEL_CMD], (double)Torque);
}

static const orrery_device_model DemoWheels = {
    .abi     = ORRERY_DEVICE_ABI,
    .create  = DemoWheels_Create,
    .on_step = DemoWheels_Step,
    .on_can  = DemoWheels_Can,
    .destroy = Demo_Free,
};

/* --------------------------------------------------------------------------
 * demo_tracker
 */

typedef struct
{
    const orrery_device_host *Host;
    orrery_device            *Dev;
    int                       Quat[4];
    int                       Streaming;
    char                      Line[DEMO_LINE_MAX];
    size_t                    Have;
} DemoTracker_t;

static void *DemoTracker_Create(const orrery_device_host *Host, orrery_device *Dev)
{
    DemoTracker_t *T = calloc(1, sizeof(*T));
    char           Name[8];
    int            i;

    if (T == NULL)
    {
        return NULL;
    }
    T->Host = Host;
    T->Dev  = Dev;
    for (i = 0; i < 4; ++i)
    {
        snprintf(Name, sizeof(Name), "q%d", i);
        T->Quat[i] = Host->input(Dev, Name);
        if (T->Quat[i] < 0)
        {
            Host->log(Dev, "needs inputs q0..q3");
            free(T);
            return NULL;
        }
    }
    return T;
}

/** Commands are lines ending in CR LF: STREAM ON and STREAM OFF. */
static void DemoTracker_Bytes(void *Self, const uint8_t *Data, size_t Len)
{
    DemoTracker_t *T = Self;
    size_t         i;

    for (i = 0; i < Len; ++i)
    {
        if (Data[i] != '\n')
        {
            if (T->Have + 1 < sizeof(T->Line))
            {
                T->Line[T->Have++] = (char)Data[i];
            }
            continue;
        }
        T->Line[T->Have] = '\0';
        if (T->Have > 0 && T->Line[T->Have - 1] == '\r')
        {
            T->Line[T->Have - 1] = '\0';
        }
        if (strcmp(T->Line, "STREAM ON") == 0 || strcmp(T->Line, "STREAM OFF") == 0)
        {
            T->Streaming = (T->Line[8] == 'N');
            T->Host->log(T->Dev, "streaming %s", T->Streaming ? "on" : "off");
        }
        T->Have = 0;
    }
}

static void DemoTracker_Step(void *Self)
{
    DemoTracker_t *T = Self;
    char           Body[DEMO_LINE_MAX * 2];
    char           Line[DEMO_LINE_MAX * 2 + 8];
    uint8_t        Sum = 0;
    int            Len;
    int            i;

    if (!T->Streaming)
    {
        return;
    }
    Len = snprintf(Body, sizeof(Body), "ATT,%llu,%.6f,%.6f,%.6f,%.6f", (unsigned long long)T->Host->step(T->Dev),
                   T->Host->read(T->Dev, T->Quat[0]), T->Host->read(T->Dev, T->Quat[1]),
                   T->Host->read(T->Dev, T->Quat[2]), T->Host->read(T->Dev, T->Quat[3]));
    for (i = 0; i < Len; ++i)
    {
        Sum ^= (uint8_t)Body[i];
    }
    Len = snprintf(Line, sizeof(Line), "$%s*%02X\r\n", Body, Sum);
    T->Host->send(T->Dev, (const uint8_t *)Line, (size_t)Len);
}

static const orrery_device_model DemoTracker = {
    .abi      = ORRERY_DEVICE_ABI,
    .create   = DemoTracker_Create,
    .on_step  = DemoTracker_Step,
    .on_bytes = DemoTracker_Bytes,
    .destroy  = Demo_Free,
};

const orrery_device_model *orrery_device_lookup(const char *Name)
{
    if (strcmp(Name, "demo_gyro") == 0)
    {
        return &DemoGyro;
    }
    if (strcmp(Name, "demo_wheels") == 0)
    {
        return &DemoWheels;
    }
    if (strcmp(Name, "demo_tracker") == 0)
    {
        return &DemoTracker;
    }
    return NULL;
}
