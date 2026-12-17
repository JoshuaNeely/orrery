project(CFE_PAYLOAD C)

# Message structs come from orrery_defs/inc/orrery_bus_msg.h.
add_cfe_app(payload
    fsw/src/payload_app.c
)
target_include_directories(payload PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/fsw/inc)

# Default table image; orrery_tables.h holds the vehicle's values (codegen/emit_tables.py).
add_cfe_tables(payload.targets fsw/tables/payload_targets.c)
