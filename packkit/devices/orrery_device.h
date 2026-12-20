/*
 * The interface between orrery's device host and a pack's device models (docs/pack-devices.md).
 *
 * A model library exports orrery_device_lookup(). The host calls a model only with its lock
 * held, from the thread of the driver call or of the link app's step, so a model needs no
 * locking of its own and must never block.
 */
#ifndef ORRERY_DEVICE_H
#define ORRERY_DEVICE_H

#include <stddef.h>
#include <stdint.h>

#define ORRERY_DEVICE_ABI 1

typedef enum
{
    ORRERY_BUS_SERIAL = 1,
    ORRERY_BUS_I2C    = 2,
    ORRERY_BUS_CAN    = 3
} orrery_bus;

/** One placed device, as the host knows it; opaque to models. */
typedef struct orrery_device orrery_device;

/** What the host offers a model. */
typedef struct
{
    int abi;

    /** The device's value for a `config` key in mapping.toml, or NULL. */
    const char *(*config)(orrery_device *dev, const char *key);

    /** An input's index by its mapping name, or -1; its value at the open step. */
    int (*input)(orrery_device *dev, const char *name);
    double (*read)(orrery_device *dev, int input);

    /** An output's index by its mapping name, or -1; a value for the step being commanded. */
    int (*output)(orrery_device *dev, const char *name);
    void (*write)(orrery_device *dev, int output, double value);

    /** The open step's simulation time [s] and number (0 before the first step). */
    double (*time)(orrery_device *dev);
    uint64_t (*step)(orrery_device *dev);

    /** Serial: bytes for the driver to read. Excess beyond the line's buffer is dropped. */
    void (*send)(orrery_device *dev, const uint8_t *data, size_t len);

    /** CAN: a classic frame onto the device's bus; can_id carries the CAN_EFF_FLAG for 29 bits. */
    void (*send_can)(orrery_device *dev, uint32_t can_id, const uint8_t *data, uint8_t len);

    /** A line on the flight computer's log, prefixed with the device's name. */
    void (*log)(orrery_device *dev, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
} orrery_device_host;

/** A device model: the callbacks for its bus may be set, the others NULL. */
typedef struct
{
    int abi;

    /** Make one device's state; NULL refuses the device and stops the boot. */
    void *(*create)(const orrery_device_host *host, orrery_device *dev);

    /** A step opened: the inputs hold its values. */
    void (*on_step)(void *self);

    /** Serial: bytes the driver wrote. */
    void (*on_bytes)(void *self, const uint8_t *data, size_t len);

    /**
     * I2C: one transfer to this device's address, a write then a read with a repeated start;
     * either part may be empty. Return 0, or -1 for no acknowledge.
     */
    int (*on_i2c)(void *self, const uint8_t *wr, size_t nwr, uint8_t *rd, size_t nrd);

    /** CAN: a frame some driver sent on the device's bus. */
    void (*on_can)(void *self, uint32_t can_id, const uint8_t *data, uint8_t len);

    void (*destroy)(void *self);
} orrery_device_model;

/** Exported by every model library: the model named in mapping.toml, or NULL. */
const orrery_device_model *orrery_device_lookup(const char *name);

#endif /* ORRERY_DEVICE_H */
