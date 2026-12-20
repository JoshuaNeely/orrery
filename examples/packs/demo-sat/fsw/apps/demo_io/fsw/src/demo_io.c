/*
 * demo_io: demo-sat's device drivers. On each wakeup it reads the rate gyro over I2C, the
 * wheel speeds the wheel controllers report over CAN and the star tracker's serial lines,
 * then publishes demo_acs's sensor packet; it sends each wheel command demo_acs makes to the
 * wheel controllers. It uses Linux's device interfaces only, as it would on hardware.
 */
#define _DEFAULT_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/can.h>
#include <linux/can/raw.h>
#include <linux/i2c-dev.h>
#include <linux/i2c.h>
#include <net/if.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <termios.h>
#include <unistd.h>

#include "cfe.h"
#include "demo_acs_msg.h"
#include "demo_acs_msgids.h"
#include "demo_io_msg.h"

#define DEMO_IO_I2C_PATH    "/dev/i2c-1"
#define DEMO_IO_GYRO_ADDR   0x68
#define DEMO_IO_GYRO_ID     0xD5
#define DEMO_IO_GYRO_RATES  0x10
#define DEMO_IO_GYRO_LSB    1e-4 /* rad/s per count */
#define DEMO_IO_CAN_IF      "can0"
#define DEMO_IO_WHEEL_CMD   0x100
#define DEMO_IO_WHEEL_SPEED 0x180
#define DEMO_IO_SERIAL_PATH "/dev/ttyS1"
#define DEMO_IO_LINE_MAX    128
#define DEMO_IO_PIPE_DEPTH  16

#define DEMO_IO_INIT_INF_EID   1
#define DEMO_IO_DEVICE_ERR_EID 2

typedef struct
{
    CFE_SB_PipeId_t       Pipe;
    int                   I2c;
    int                   Can;
    int                   Serial;
    float                 WheelSpeed[DEMO_ACS_WHEELS];
    char                  Line[DEMO_IO_LINE_MAX];
    size_t                Have;
    uint32                Steps;
    uint32                Faults;
    DEMO_ACS_SensorTlm_t  Sensor;
    DEMO_IO_AttitudeTlm_t Attitude;
} DEMO_IO_Data_t;

static DEMO_IO_Data_t DEMO_IO_Data;

static void DEMO_IO_Fault(const char *What)
{
    if (DEMO_IO_Data.Faults++ == 0)
    {
        CFE_EVS_SendEvent(DEMO_IO_DEVICE_ERR_EID, CFE_EVS_EventType_ERROR, "%s: %s", What, strerror(errno));
    }
}

/** Read Len gyro registers from Reg: a register write, then a read with a repeated start. */
static bool DEMO_IO_GyroRead(uint8 Reg, uint8 *Buf, uint16 Len)
{
    struct i2c_msg             Msgs[2];
    struct i2c_rdwr_ioctl_data Xfer;

    Msgs[0].addr  = DEMO_IO_GYRO_ADDR;
    Msgs[0].flags = 0;
    Msgs[0].len   = 1;
    Msgs[0].buf   = &Reg;
    Msgs[1].addr  = DEMO_IO_GYRO_ADDR;
    Msgs[1].flags = I2C_M_RD;
    Msgs[1].len   = Len;
    Msgs[1].buf   = Buf;
    Xfer.msgs     = Msgs;
    Xfer.nmsgs    = 2;
    return ioctl(DEMO_IO_Data.I2c, I2C_RDWR, &Xfer) == 2;
}

static bool DEMO_IO_OpenGyro(void)
{
    uint8 Who = 0;

    DEMO_IO_Data.I2c = open(DEMO_IO_I2C_PATH, O_RDWR);
    if (DEMO_IO_Data.I2c < 0 || ioctl(DEMO_IO_Data.I2c, I2C_SLAVE, DEMO_IO_GYRO_ADDR) < 0 ||
        !DEMO_IO_GyroRead(0x00, &Who, 1))
    {
        DEMO_IO_Fault("the gyro does not answer on " DEMO_IO_I2C_PATH);
        return false;
    }
    if (Who != DEMO_IO_GYRO_ID)
    {
        CFE_EVS_SendEvent(DEMO_IO_DEVICE_ERR_EID, CFE_EVS_EventType_ERROR, "the gyro reads id 0x%02X, not 0x%02X",
                          (unsigned int)Who, DEMO_IO_GYRO_ID);
        return false;
    }
    return true;
}

static bool DEMO_IO_OpenWheels(void)
{
    struct sockaddr_can Addr;
    struct can_filter   Speeds;

    memset(&Addr, 0, sizeof(Addr));
    Addr.can_family  = AF_CAN;
    Addr.can_ifindex = (int)if_nametoindex(DEMO_IO_CAN_IF);
    Speeds.can_id    = DEMO_IO_WHEEL_SPEED;
    Speeds.can_mask  = CAN_SFF_MASK & ~0xFu;
    DEMO_IO_Data.Can = socket(PF_CAN, SOCK_RAW | SOCK_NONBLOCK, CAN_RAW);
    if (DEMO_IO_Data.Can < 0 || Addr.can_ifindex == 0 ||
        setsockopt(DEMO_IO_Data.Can, SOL_CAN_RAW, CAN_RAW_FILTER, &Speeds, sizeof(Speeds)) != 0 ||
        bind(DEMO_IO_Data.Can, (const struct sockaddr *)&Addr, sizeof(Addr)) != 0)
    {
        DEMO_IO_Fault("the wheel controllers are not on " DEMO_IO_CAN_IF);
        return false;
    }
    return true;
}

static bool DEMO_IO_OpenTracker(void)
{
    static const char Start[] = "STREAM ON\r\n";
    struct termios    Mode;

    DEMO_IO_Data.Serial = open(DEMO_IO_SERIAL_PATH, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (DEMO_IO_Data.Serial < 0 || tcgetattr(DEMO_IO_Data.Serial, &Mode) != 0)
    {
        DEMO_IO_Fault("the star tracker is not on " DEMO_IO_SERIAL_PATH);
        return false;
    }
    Mode.c_iflag &= ~(tcflag_t)(IGNBRK | BRKINT | PARMRK | ISTRIP | INLCR | IGNCR | ICRNL | IXON);
    Mode.c_oflag &= ~(tcflag_t)OPOST;
    Mode.c_lflag &= ~(tcflag_t)(ECHO | ECHONL | ICANON | ISIG | IEXTEN);
    Mode.c_cflag &= ~(tcflag_t)(CSIZE | PARENB);
    Mode.c_cflag |= CS8;
    cfsetispeed(&Mode, B115200);
    cfsetospeed(&Mode, B115200);
    if (tcsetattr(DEMO_IO_Data.Serial, TCSANOW, &Mode) != 0 ||
        write(DEMO_IO_Data.Serial, Start, sizeof(Start) - 1) != (ssize_t)(sizeof(Start) - 1))
    {
        DEMO_IO_Fault("the star tracker refused its line settings");
        return false;
    }
    return true;
}

/** One tracker line, "$ATT,<step>,<q0>,<q1>,<q2>,<q3>*<xor>": publish it when its checksum holds. */
static void DEMO_IO_TrackerLine(const char *Line)
{
    DEMO_IO_Attitude_Payload_t *P = &DEMO_IO_Data.Attitude.Payload;
    const char                 *Star;
    const char                 *c;
    unsigned int                Sum;
    uint8                       Have = 0;
    unsigned long               Step;
    double                      Q[4];

    Star = strchr(Line, '*');
    if (Line[0] != '$' || Star == NULL || sscanf(Star + 1, "%2x", &Sum) != 1)
    {
        return;
    }
    for (c = Line + 1; c < Star; ++c)
    {
        Have ^= (uint8)*c;
    }
    if (Have != Sum || sscanf(Line, "$ATT,%lu,%lf,%lf,%lf,%lf*", &Step, &Q[0], &Q[1], &Q[2], &Q[3]) != 5)
    {
        return;
    }
    P->Step = (uint32)Step;
    P->Lines++;
    memcpy(P->Q, Q, sizeof(P->Q));
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(DEMO_IO_Data.Attitude.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(DEMO_IO_Data.Attitude.TelemetryHeader), true);
}

static void DEMO_IO_DrainTracker(void)
{
    DEMO_IO_Data_t *D = &DEMO_IO_Data;
    char            Buf[256];
    ssize_t         Got;
    ssize_t         i;

    while ((Got = read(D->Serial, Buf, sizeof(Buf))) > 0)
    {
        for (i = 0; i < Got; ++i)
        {
            if (Buf[i] == '\n')
            {
                D->Line[D->Have > 0 && D->Line[D->Have - 1] == '\r' ? D->Have - 1 : D->Have] = '\0';
                DEMO_IO_TrackerLine(D->Line);
                D->Have = 0;
            }
            else if (D->Have + 1 < sizeof(D->Line))
            {
                D->Line[D->Have++] = Buf[i];
            }
        }
    }
}

static void DEMO_IO_DrainWheels(void)
{
    DEMO_IO_Data_t  *D = &DEMO_IO_Data;
    struct can_frame Frame;
    uint32           Wheel;

    while (read(D->Can, &Frame, sizeof(Frame)) == (ssize_t)sizeof(Frame))
    {
        Wheel = Frame.can_id - DEMO_IO_WHEEL_SPEED;
        if (Wheel < DEMO_ACS_WHEELS && Frame.can_dlc == sizeof(float))
        {
            memcpy(&D->WheelSpeed[Wheel], Frame.data, sizeof(float));
        }
    }
}

/** A control step: read every device, then hand demo_acs its sensor packet. */
static void DEMO_IO_Wakeup(void)
{
    DEMO_IO_Data_t            *D = &DEMO_IO_Data;
    DEMO_ACS_Sensor_Payload_t *P = &D->Sensor.Payload;
    uint8                      Raw[6];
    int                        i;

    if (DEMO_IO_GyroRead(DEMO_IO_GYRO_RATES, Raw, sizeof(Raw)))
    {
        for (i = 0; i < 3; ++i)
        {
            P->OmegaB[i] = (int16)((Raw[2 * i] << 8) | Raw[2 * i + 1]) * DEMO_IO_GYRO_LSB;
        }
    }
    else
    {
        DEMO_IO_Fault("a gyro read failed");
    }
    DEMO_IO_DrainWheels();
    DEMO_IO_DrainTracker();
    for (i = 0; i < DEMO_ACS_WHEELS; ++i)
    {
        P->WheelSpeed[i] = D->WheelSpeed[i];
    }
    P->Frame = ++D->Steps;
    CFE_SB_TimeStampMsg(CFE_MSG_PTR(D->Sensor.TelemetryHeader));
    CFE_SB_TransmitMsg(CFE_MSG_PTR(D->Sensor.TelemetryHeader), true);
}

/** Send each wheel's commanded motor torque to its controller. */
static void DEMO_IO_WheelCommand(const DEMO_ACS_WheelCmdTlm_t *Cmd)
{
    struct can_frame Frame;
    float            Torque;
    int              i;

    for (i = 0; i < DEMO_ACS_WHEELS; ++i)
    {
        memset(&Frame, 0, sizeof(Frame));
        Torque        = (float)Cmd->Payload.TorqueNm[i];
        Frame.can_id  = DEMO_IO_WHEEL_CMD + (canid_t)i;
        Frame.can_dlc = sizeof(Torque);
        memcpy(Frame.data, &Torque, sizeof(Torque));
        if (write(DEMO_IO_Data.Can, &Frame, sizeof(Frame)) != (ssize_t)sizeof(Frame))
        {
            DEMO_IO_Fault("a wheel command was not sent");
        }
    }
}

static CFE_Status_t DEMO_IO_Init(void)
{
    DEMO_IO_Data_t *D = &DEMO_IO_Data;
    CFE_Status_t    Status;

    memset(D, 0, sizeof(*D));
    D->I2c    = -1;
    D->Can    = -1;
    D->Serial = -1;
    Status    = CFE_EVS_Register(NULL, 0, CFE_EVS_EventFilter_BINARY);
    if (Status == CFE_SUCCESS)
    {
        Status = CFE_SB_CreatePipe(&D->Pipe, DEMO_IO_PIPE_DEPTH, "DEMO_IO_PIPE");
    }
    if (Status == CFE_SUCCESS)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(DEMO_ACS_WAKEUP_MID), D->Pipe);
    }
    if (Status == CFE_SUCCESS)
    {
        Status = CFE_SB_Subscribe(CFE_SB_ValueToMsgId(DEMO_ACS_WHEEL_CMD_MID), D->Pipe);
    }
    if (Status != CFE_SUCCESS)
    {
        return Status;
    }
    if (!DEMO_IO_OpenGyro() || !DEMO_IO_OpenWheels() || !DEMO_IO_OpenTracker())
    {
        return CFE_STATUS_EXTERNAL_RESOURCE_FAIL;
    }
    CFE_MSG_Init(CFE_MSG_PTR(D->Sensor.TelemetryHeader), CFE_SB_ValueToMsgId(DEMO_ACS_SENSOR_MID),
                 sizeof(D->Sensor));
    CFE_MSG_Init(CFE_MSG_PTR(D->Attitude.TelemetryHeader), CFE_SB_ValueToMsgId(DEMO_IO_ATTITUDE_MID),
                 sizeof(D->Attitude));
    CFE_EVS_SendEvent(DEMO_IO_INIT_INF_EID, CFE_EVS_EventType_INFORMATION,
                      "gyro on %s at 0x%02X, wheels on %s, star tracker on %s", DEMO_IO_I2C_PATH, DEMO_IO_GYRO_ADDR,
                      DEMO_IO_CAN_IF, DEMO_IO_SERIAL_PATH);
    return CFE_SUCCESS;
}

void DEMO_IO_Main(void)
{
    DEMO_IO_Data_t  *D         = &DEMO_IO_Data;
    uint32           RunStatus = CFE_ES_RunStatus_APP_RUN;
    CFE_SB_Buffer_t *Buf       = NULL;
    CFE_SB_MsgId_t   MsgId;
    CFE_MSG_Size_t   Size;

    if (DEMO_IO_Init() != CFE_SUCCESS)
    {
        RunStatus = CFE_ES_RunStatus_APP_ERROR;
    }
    while (CFE_ES_RunLoop(&RunStatus))
    {
        if (CFE_SB_ReceiveBuffer(&Buf, D->Pipe, CFE_SB_PEND_FOREVER) != CFE_SUCCESS)
        {
            continue;
        }
        MsgId = CFE_SB_INVALID_MSG_ID;
        Size  = 0;
        CFE_MSG_GetMsgId(&Buf->Msg, &MsgId);
        CFE_MSG_GetSize(&Buf->Msg, &Size);
        if (CFE_SB_MsgIdToValue(MsgId) == DEMO_ACS_WAKEUP_MID)
        {
            DEMO_IO_Wakeup();
        }
        else if (CFE_SB_MsgIdToValue(MsgId) == DEMO_ACS_WHEEL_CMD_MID && Size == sizeof(DEMO_ACS_WheelCmdTlm_t))
        {
            DEMO_IO_WheelCommand((const DEMO_ACS_WheelCmdTlm_t *)Buf);
        }
    }
    CFE_ES_ExitApp(RunStatus);
}
