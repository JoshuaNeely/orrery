project(CFE_FCS C)

# Message structs come from orrery_defs/inc/orrery_bus_msg.h.
add_cfe_app(fcs
    fsw/src/fcs_app.c
    fsw/src/fcs_pointing.c
    fsw/src/fcs_momentum.c
)
# libm for sqrt; plain signature because add_cfe_app links this target plain.
target_link_libraries(fcs m)
# cf_msgids.h expands into CF's fsw/inc.
target_include_directories(fcs PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/fsw/inc
    ${CMAKE_CURRENT_SOURCE_DIR}/../../../cFS/apps/cf/fsw/inc
)

# Default table images; orrery_tables.h holds the vehicle's values (codegen/emit_tables.py).
add_cfe_tables(fcs.gains fsw/tables/fcs_gains.c)
add_cfe_tables(fcs.limits fsw/tables/fcs_limits.c)
add_cfe_tables(fcs.momentum fsw/tables/fcs_momentum.c)
