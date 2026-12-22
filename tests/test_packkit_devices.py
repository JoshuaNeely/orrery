"""The device host answers serial, I2C and CAN driver calls from its models, and nothing else.

Builds packkit/devices/orrery_devices.c, a model library and a driver program with the host
compiler, then runs the driver with the host preloaded, as container-start does.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from sim.contract import TraceRecord, unpack_device_trace

REPO = Path(__file__).resolve().parents[1]
DEVICES = REPO / "packkit/devices"

pytestmark = pytest.mark.skipif(shutil.which("cc") is None, reason="needs a C compiler")

MODELS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "orrery_device.h"

typedef struct { const orrery_device_host *H; orrery_device *D; uint8_t Reg[256]; uint8_t Ptr;
                 int In; int Out; } M;

static void *Make(const orrery_device_host *H, orrery_device *D, const char *In, const char *Out)
{
    M *m = calloc(1, sizeof(*m));
    m->H = H; m->D = D; m->In = In ? H->input(D, In) : -1; m->Out = Out ? H->output(D, Out) : -1;
    return m;
}

/* echo_serial: answers each write in upper case; each step sends "STEP <n>\n". */
static void *SerialMake(const orrery_device_host *H, orrery_device *D)
{
    return Make(H, D, NULL, NULL);
}
static void SerialBytes(void *s, const uint8_t *d, size_t n)
{
    M *m = s; uint8_t up[64]; size_t i;
    for (i = 0; i < n && i < sizeof(up); ++i)
        up[i] = (d[i] >= 'a' && d[i] <= 'z') ? d[i] - 32 : d[i];
    m->H->send(m->D, up, i);
}
static void SerialStep(void *s)
{
    M *m = s; char line[32]; int n = snprintf(line, sizeof(line), "STEP %llu\n",
                                              (unsigned long long)m->H->step(m->D));
    m->H->send(m->D, (const uint8_t *)line, (size_t)n);
}
static const orrery_device_model Serial = {ORRERY_DEVICE_ABI, SerialMake, SerialStep, SerialBytes,
                                           NULL, NULL, free};

/* regs_i2c: a register file; 0x20 reads input value times config scale; 0x30 writes level. */
static void *RegsMake(const orrery_device_host *H, orrery_device *D)
{
    const char *scale = H->config(D, "scale");
    if (scale == NULL || strcmp(scale, "100") != 0) return NULL;
    return Make(H, D, "value", "level");
}
static int RegsI2c(void *s, const uint8_t *wr, size_t nwr, uint8_t *rd, size_t nrd)
{
    M *m = s; size_t i;
    m->Reg[0x20] = (uint8_t)(m->H->read(m->D, m->In) * 100.0 + 0.5);
    if (nwr > 0) m->Ptr = wr[0];
    for (i = 1; i < nwr; ++i) {
        if (m->Ptr == 0x30) m->H->write(m->D, m->Out, wr[i]);
        m->Reg[m->Ptr++] = wr[i];
    }
    for (i = 0; i < nrd; ++i) rd[i] = m->Reg[m->Ptr++];
    return 0;
}
static const orrery_device_model Regs = {ORRERY_DEVICE_ABI, RegsMake, NULL, NULL, RegsI2c, NULL,
                                         free};

/* can_node: frame 0x10 (float) commands torque; each step sends 0x20 and 0x21 with speed. */
static void *NodeMake(const orrery_device_host *H, orrery_device *D)
{
    return Make(H, D, "speed", "torque");
}
static void NodeStep(void *s)
{
    M *m = s; float v = (float)m->H->read(m->D, m->In); uint8_t b[4];
    memcpy(b, &v, 4);
    m->H->send_can(m->D, 0x20, b, 4);
    m->H->send_can(m->D, 0x21, b, 4);
}
static void NodeCan(void *s, uint32_t id, const uint8_t *d, uint8_t n)
{
    M *m = s; float v;
    if (id != 0x10 || n != 4) return;
    memcpy(&v, d, 4);
    m->H->write(m->D, m->Out, v);
}
static const orrery_device_model Node = {ORRERY_DEVICE_ABI, NodeMake, NodeStep, NULL, NULL, NodeCan,
                                         free};

const orrery_device_model *orrery_device_lookup(const char *name)
{
    if (strcmp(name, "echo_serial") == 0) return &Serial;
    if (strcmp(name, "regs_i2c") == 0) return &Regs;
    if (strcmp(name, "can_node") == 0) return &Node;
    return NULL;
}
"""

DRIVER = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/can.h>
#include <linux/can/raw.h>
#include <linux/i2c-dev.h>
#include <linux/i2c.h>
#include <net/if.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <termios.h>
#include <unistd.h>

static int Failed;
#define CHECK(cond, name) do { if (cond) printf("ok %s\n", name); \
    else { printf("FAIL %s (errno %d)\n", name, errno); Failed = 1; } } while (0)

static ssize_t ReadWait(int fd, void *buf, size_t len)
{
    struct pollfd p = {fd, POLLIN, 0};
    return poll(&p, 1, 2000) == 1 ? read(fd, buf, len) : -1;
}

typedef int (*Attach)(uint32_t, uint32_t);
typedef void (*Step)(uint64_t, double, const double *, uint32_t);
typedef const char *(*Waiting)(void);
typedef uint32_t (*Take)(double *, uint8_t *, uint32_t);
typedef void (*Fault)(uint32_t, uint32_t, double);
typedef uint32_t (*Trace)(uint8_t *, uint32_t, uint32_t *);

static uint8_t TraceBuf[65536];

/* Print the trace as one DEVTRACE body in hex: a 16-byte head, then the records. */
static void DumpTrace(Trace trace)
{
    uint32_t dropped = 0, n = trace(TraceBuf, sizeof(TraceBuf), &dropped), i;
    printf("trace ");
    for (i = 0; i < 8; ++i) printf("00");
    for (i = 0; i < 4; ++i) printf("%02x", (dropped >> (8 * i)) & 0xFF);
    printf("00000000");
    for (i = 0; i < n; ++i) printf("%02x", TraceBuf[i]);
    printf("\n");
}

/* Silent, stuck and corrupt on each bus, then cleared; the trace of it all. */
static int Faults(Step step, Waiting waiting, Take take, Fault fault, Trace trace)
{
    double in[2] = {0.42, 1.5}, moved[2] = {0.77, 1.5}, values[2];
    uint8_t written[2], reg = 0x20, got = 0;
    struct i2c_msg msgs[2] = {{0x50, 0, 1, &reg}, {0x50, I2C_M_RD, 1, &got}};
    struct i2c_rdwr_ioctl_data xfer = {msgs, 2};
    char buf[64];
    int line, i2c;
    ssize_t n;

    CHECK(fault && trace, "the fault and trace hooks resolve");
    step(1, 0.0, in, 2);
    line = open("/dev/ttyX9", O_RDWR | O_NOCTTY);
    i2c = open("/dev/i2c-7", O_RDWR);
    ioctl(i2c, I2C_SLAVE, 0x50);
    (void)trace(TraceBuf, sizeof(TraceBuf), (uint32_t *)values);

    fault(1, 1, 0.0);
    CHECK(ioctl(i2c, I2C_RDWR, &xfer) == -1 && errno == ENXIO,
          "a silent i2c device does not acknowledge");
    fault(0, 1, 0.0);
    CHECK(write(line, "ab", 2) == 2, "a write to a silent serial device is taken");
    CHECK(ReadWait(line, buf, sizeof(buf)) == -1, "a silent serial device answers nothing");
    fault(2, 1, 0.0);
    CHECK(waiting() == NULL, "a silent closing device holds no step");
    CHECK(take(values, written, 2) == 2 && written[0] && values[0] == 0.0,
          "a silent device's outputs read zero");
    DumpTrace(trace);

    fault(0, 0, 0.0);
    fault(1, 2, 0.0);
    fault(2, 0, 0.0);
    step(2, 1.0, moved, 2);
    got = 0;
    CHECK(ioctl(i2c, I2C_RDWR, &xfer) == 2 && got == 42, "a stuck device reads its old input");
    fault(1, 0, 0.0);
    step(3, 2.0, moved, 2);
    CHECK(ioctl(i2c, I2C_RDWR, &xfer) == 2 && got == 77, "a cleared device reads the new input");

    while (ReadWait(line, buf, sizeof(buf)) > 0 && strstr(buf, "\n") == NULL) {}
    tcflush(line, TCIFLUSH);
    (void)trace(TraceBuf, sizeof(TraceBuf), (uint32_t *)values);
    fault(0, 3, 1.0);
    CHECK(write(line, "hi\n", 3) == 3, "a write to a corrupt device is taken");
    n = ReadWait(line, buf, sizeof(buf));
    CHECK(n == 3 && buf[0] != 'H' && buf[1] != 'I' && buf[2] != '\n',
          "a corrupt device flips a bit of every byte at probability 1");
    DumpTrace(trace);

    fault(0, 0, 0.0);
    fault(1, 4, 1.0);
    CHECK(ioctl(i2c, I2C_RDWR, &xfer) == -1 && errno == ENXIO,
          "dropout at probability 1 loses every transfer");
    fault(1, 5, 1.0);
    fault(0, 5, 2.0);
    tcflush(line, TCIFLUSH);
    step(4, 3.0, in, 2);
    step(5, 4.0, moved, 2);
    got = 0;
    CHECK(ioctl(i2c, I2C_RDWR, &xfer) == 2 && got == 42,
          "a late i2c device answers from the inputs one step back");
    step(6, 5.0, moved, 2);
    n = ReadWait(line, buf, sizeof(buf));
    CHECK(n >= 7 && memcmp(buf, "STEP 4\n", 7) == 0,
          "a serial device two steps late sends step 4's line at step 6");
    fault(0, 0, 0.0);
    fault(1, 0, 0.0);
    DumpTrace(trace);
    return Failed;
}

int main(int argc, char **argv)
{
    Attach attach = (Attach)dlsym(RTLD_DEFAULT, "orrery_devices_attach");
    Step step = (Step)dlsym(RTLD_DEFAULT, "orrery_devices_step");
    Waiting waiting = (Waiting)dlsym(RTLD_DEFAULT, "orrery_devices_waiting");
    Take take = (Take)dlsym(RTLD_DEFAULT, "orrery_devices_take");
    double in[2] = {0.42, 1.5};
    double values[2];
    uint8_t written[2];
    char buf[64];
    uint8_t reg = 0x20, got = 0;
    struct termios mode;
    struct i2c_msg msgs[2];
    struct i2c_rdwr_ioctl_data xfer = {msgs, 2};
    union i2c_smbus_data data;
    struct i2c_smbus_ioctl_data smbus;
    struct sockaddr_can addr;
    struct can_filter filter = {0x20, CAN_SFF_MASK};
    struct can_frame frame;
    float value;
    int fd, other, can, all;
    ssize_t n;

    CHECK(attach && step && waiting && take, "the link hooks resolve");
    if (argc > 1 && strcmp(argv[1], "faults") == 0) {
        return Faults(step, waiting, take, (Fault)dlsym(RTLD_DEFAULT, "orrery_devices_fault"),
                      (Trace)dlsym(RTLD_DEFAULT, "orrery_devices_trace"));
    }
    if (argc > 1 && strcmp(argv[1], "attach") == 0) {
        printf("attach %d\n", attach ? attach(0, 0) : -2);
        return 0;
    }
    CHECK(attach(2, 2) == 3, "attach counts the map's devices");
    CHECK(attach(1, 2) == -1, "attach refuses another map's counts");
    step(7, 6.0, in, 2);

    fd = open("/dev/ttyX9", O_RDWR | O_NOCTTY);
    CHECK(fd >= 0 && tcgetattr(fd, &mode) == 0, "a serial path opens a terminal");
    CHECK(write(fd, "hi\n", 3) == 3, "a serial write is taken whole");
    n = ReadWait(fd, buf, sizeof(buf));
    CHECK(n == 3 && memcmp(buf, "HI\n", 3) == 0, "the serial model answers a write");
    step(8, 7.0, in, 2);
    n = ReadWait(fd, buf, sizeof(buf) - 1);
    buf[n > 0 ? n : 0] = 0;
    CHECK(n > 0 && strstr(buf, "STEP 8") != NULL, "the serial model streams each step");

    fd = open("/dev/i2c-7", O_RDWR);
    CHECK(fd >= 0 && ioctl(fd, I2C_SLAVE, 0x50) == 0, "an i2c path opens and takes an address");
    msgs[0] = (struct i2c_msg){0x50, 0, 1, &reg};
    msgs[1] = (struct i2c_msg){0x50, I2C_M_RD, 1, &got};
    CHECK(ioctl(fd, I2C_RDWR, &xfer) == 2 && got == 42, "I2C_RDWR reads a register from an input");
    smbus = (struct i2c_smbus_ioctl_data){I2C_SMBUS_READ, 0x20, I2C_SMBUS_BYTE_DATA, &data};
    CHECK(ioctl(fd, I2C_SMBUS, &smbus) == 0 && data.byte == 42, "an SMBus byte read works");
    data.byte = 7;
    smbus = (struct i2c_smbus_ioctl_data){I2C_SMBUS_WRITE, 0x30, I2C_SMBUS_BYTE_DATA, &data};
    CHECK(ioctl(fd, I2C_SMBUS, &smbus) == 0, "an SMBus byte write works");
    CHECK(ioctl(fd, I2C_SLAVE, 0x51) == 0 && read(fd, buf, 1) == -1 && errno == ENXIO,
          "an empty address does not acknowledge");

    can = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    all = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    memset(&addr, 0, sizeof(addr));
    addr.can_family = AF_CAN;
    addr.can_ifindex = (int)if_nametoindex("vcan9");
    CHECK(addr.can_ifindex != 0, "the CAN interface has an index");
    CHECK(setsockopt(can, SOL_CAN_RAW, CAN_RAW_FILTER, &filter, sizeof(filter)) == 0 &&
          bind(can, (struct sockaddr *)&addr, sizeof(addr)) == 0 &&
          bind(all, (struct sockaddr *)&addr, sizeof(addr)) == 0, "CAN sockets bind with a filter");
    CHECK(waiting() != NULL && strcmp(waiting(), "node") == 0,
          "a closing device waits for its outputs");
    step(9, 8.0, in, 2);
    CHECK(ReadWait(can, &frame, sizeof(frame)) == sizeof(frame) && frame.can_id == 0x20,
          "a step's frame arrives");
    memcpy(&value, frame.data, 4);
    CHECK(value == 1.5f, "the frame carries the input");
    CHECK(recv(can, &frame, sizeof(frame), MSG_DONTWAIT) == -1 && errno == EAGAIN,
          "the filter drops 0x21");
    CHECK(ReadWait(all, &frame, sizeof(frame)) == sizeof(frame) && frame.can_id == 0x20 &&
          ReadWait(all, &frame, sizeof(frame)) == sizeof(frame) && frame.can_id == 0x21,
          "an unfiltered socket sees both");
    memset(&frame, 0, sizeof(frame));
    frame.can_id = 0x10;
    frame.can_dlc = 4;
    value = 2.5f;
    memcpy(frame.data, &value, 4);
    CHECK(write(can, &frame, sizeof(frame)) == sizeof(frame), "a CAN frame is sent");
    CHECK(ReadWait(all, &frame, sizeof(frame)) == sizeof(frame) && frame.can_id == 0x10,
          "another socket on the bus sees the frame");
    CHECK(waiting() == NULL, "the closing device has written its outputs");
    CHECK(take(values, written, 2) == 2 && written[0] && values[0] == 2.5 && written[1] &&
          values[1] == 7.0, "take returns the written outputs");
    CHECK(take(values, written, 2) == 2 && !written[0] && !written[1], "take clears the marks");

    other = open("/dev/null", O_RDWR);
    CHECK(other >= 0 && write(other, "x", 1) == 1, "other paths pass through");
    other = socket(AF_INET, SOCK_DGRAM, 0);
    CHECK(other >= 0, "other sockets pass through");
    return Failed;
}
"""


def _map(models: Path) -> str:
    lib = str(models)
    return f"""orrery-link-map 1
counts 2 0 0
end 1
device 0 line serial /dev/ttyX9 0 0 {lib} echo_serial
device 1 regs i2c /dev/i2c-7 80 0 {lib} regs_i2c
device 2 node can vcan9 0 1 {lib} can_node
dcfg 1 scale 100
din 0 1 value SENSOR 8 f64 1.0 0.0
din 1 2 speed SENSOR 16 f64 1.0 0.0
dout 0 2 torque wheel 0 1.0 0.0
dout 1 1 level wheel 1 1.0 0.0
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """The device host, the test models and the driver, built with the host compiler."""
    out = tmp_path_factory.mktemp("devices")
    (out / "models.c").write_text(MODELS)
    (out / "driver.c").write_text(DRIVER)
    flags = ["-std=c99", "-Wall", "-Werror", "-pedantic", "-Wcast-align=strict"]
    host, models, driver = out / "orrery_devices.so", out / "models.so", out / "driver"
    subprocess.run(
        ["cc", *flags, "-U_FORTIFY_SOURCE", "-shared", "-fPIC", str(DEVICES / "orrery_devices.c"),
         "-o", str(host), "-ldl", "-lpthread"],
        check=True,
    )  # fmt: skip
    subprocess.run(
        ["cc", "-std=c99", "-Wall", "-Werror", "-shared", "-fPIC", f"-I{DEVICES}",
         str(out / "models.c"), "-o", str(models)],
        check=True,
    )  # fmt: skip
    subprocess.run(
        ["cc", "-std=c99", "-Wall", "-Werror", str(out / "driver.c"), "-o", str(driver), "-ldl"],
        check=True,
    )  # fmt: skip
    return {"dir": out, "host": host, "models": models, "driver": driver}


def _run(built: dict[str, Path], map_text: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the driver with the device host preloaded on ``map_text``."""
    path = built["dir"] / "orrery_link.map"
    path.write_text(map_text)
    env = {**os.environ, "LD_PRELOAD": str(built["host"]), "ORRERY_DEVICES_MAP": str(path)}
    return subprocess.run(
        [str(built["driver"]), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_every_bus_answers_from_its_model(built: dict[str, Path]) -> None:
    """Serial, I2C and CAN calls reach their models; the link hooks keep the step rules."""
    run = _run(built, _map(built["models"]))
    failed = [line for line in run.stdout.splitlines() if not line.startswith("ok ")]
    assert run.returncode == 0 and not failed, f"{failed}\n{run.stdout}\n{run.stderr}"
    assert "orrery_devices: regs on i2c /dev/i2c-7 at 0x50" in run.stderr, run.stderr
    assert "orrery_devices: node on can vcan9 (can_node from" in run.stderr, run.stderr


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (("can_node", "no_such_model"), "has no model no_such_model"),
        (("dcfg 1 scale 100", "dcfg 1 scale 7"), "model regs_i2c refused its configuration"),
        (
            ("device 2 node can vcan9", "device 2 node can /dev/i2c-7"),
            "is placed as two kinds of bus",
        ),
        (
            ("device 1 regs i2c /dev/i2c-7 80", "device 1 regs serial /dev/ttyX9 0"),
            "share /dev/ttyX9",
        ),
    ],
)
def test_a_map_the_host_cannot_serve_stops_the_boot(
    built: dict[str, Path], change: tuple[str, str], why: str
) -> None:
    """The process exits before main, naming the device and the reason."""
    run = _run(built, _map(built["models"]).replace(*change))
    assert run.returncode == 1 and why in run.stderr, f"exit {run.returncode}: {run.stderr}"
    assert "ok " not in run.stdout, run.stdout


def test_a_map_without_devices_routes_nothing(built: dict[str, Path]) -> None:
    """With no device lines the host loads nothing, and the hooks report no devices."""
    run = _run(built, "orrery-link-map 1\ncounts 0 0 0\nend 1\n", "attach")
    assert "attach 0" in run.stdout and run.stderr == "", f"{run.stdout}\n{run.stderr}"


def _traces(stdout: str) -> list[list[TraceRecord]]:
    """Each trace the driver printed, decoded as the world decodes DEVTRACE."""
    return [
        unpack_device_trace(bytes.fromhex(line.split()[1]))[2]
        for line in stdout.splitlines()
        if line.startswith("trace ")
    ]


def test_faults_act_on_every_bus_and_the_trace_shows_them(built: dict[str, Path]) -> None:
    """Silent, stuck and corrupt act in the host; the trace marks what a fault touched."""
    run = _run(built, _map(built["models"]), "faults")
    failed = [line for line in run.stdout.splitlines() if line.startswith("FAIL")]
    assert run.returncode == 0 and not failed, f"{failed}\n{run.stdout}\n{run.stderr}"
    assert "orrery_devices regs: fault silent" in run.stderr, run.stderr
    assert "orrery_devices line: fault corrupt, 1 per byte" in run.stderr, run.stderr
    assert "orrery_devices regs: fault dropout, 1 per transaction" in run.stderr, run.stderr
    assert "orrery_devices line: fault latency, 2 steps" in run.stderr, run.stderr
    silent, corrupt, late = _traces(run.stdout)
    seen = {(r.device, r.kind, r.faulted) for r in silent}
    assert seen == {(1, "i2c_nak", True), (0, "serial_in", True)}, f"silent run traced {seen}"
    nak = next(r for r in silent if r.kind == "i2c_nak")
    assert (nak.ident & 0x3FF, nak.ident >> 16, nak.data) == (0x50, 1, b"\x20"), nak
    written = [r for r in corrupt if r.kind == "serial_in"]
    answered = [r for r in corrupt if r.kind == "serial_out"]
    assert [r.data for r in written] == [b"hi\n"] and not written[0].faulted, written
    assert len(answered) == 1 and answered[0].faulted, answered
    assert answered[0].data != b"HI\n" and len(answered[0].data) == 3, answered
    dropped = [r for r in late if r.kind == "i2c_nak"]
    assert len(dropped) == 1 and dropped[0].faulted and dropped[0].step == 3, dropped
    lagged = [r for r in late if r.kind == "i2c"]
    assert [(r.step, r.faulted, r.data[-1]) for r in lagged] == [(5, True, 42)], lagged
    held = [r for r in late if r.kind == "serial_out"]
    assert held and (held[0].step, held[0].data, held[0].faulted) == (6, b"STEP 4\n", True), held
