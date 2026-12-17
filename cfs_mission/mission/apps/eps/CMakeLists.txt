project(CFE_EPS C)

# Message structs come from orrery_defs/inc/orrery_bus_msg.h.
add_cfe_app(eps
    fsw/src/eps_app.c
)
target_include_directories(eps PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/fsw/inc)

# Default table image; orrery_tables.h holds the vehicle's values (codegen/emit_tables.py).
add_cfe_tables(eps.shed fsw/tables/eps_shed.c)
