project(CFE_THERMAL C)

# Message structs come from orrery_defs/inc/orrery_bus_msg.h.
add_cfe_app(thermal
    fsw/src/thermal_app.c
)
target_include_directories(thermal PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/fsw/inc)

# Default table image; orrery_tables.h holds the vehicle's values (codegen/emit_tables.py).
add_cfe_tables(thermal.setpoints fsw/tables/thermal_setpoints.c)
