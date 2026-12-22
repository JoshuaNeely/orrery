# Onboard time is the world's time: orrery_time compiles the simulation clock into cFE TIME.
# ORRERY_PACKKIT names the kit; by default it is this repository's packkit/.
if (DEFINED ENV{ORRERY_PACKKIT})
    set(ORRERY_PACKKIT "$ENV{ORRERY_PACKKIT}")
else ()
    get_filename_component(ORRERY_PACKKIT "${MISSION_DEFS}/../../../../../packkit" ABSOLUTE)
endif ()
include(${ORRERY_PACKKIT}/cfs/orrery_time/orrery_time.cmake)

# The device host and demo-sat's device models, devices/demo_devices.so (mapping.toml).
include(${ORRERY_PACKKIT}/devices/orrery_devices.cmake)
orrery_device_models(demo_devices ${MISSION_DEFS}/../devices/demo_devices.c)
