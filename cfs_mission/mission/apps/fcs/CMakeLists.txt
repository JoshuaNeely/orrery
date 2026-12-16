project(CFE_FCS C)

# Message structs come from orrery_defs/inc/orrery_bus_msg.h.
add_cfe_app(fcs
    fsw/src/fcs_app.c
)
# libm for sqrt; plain signature because add_cfe_app links this target plain.
target_link_libraries(fcs m)
# cf_msgids.h expands into CF's fsw/inc.
target_include_directories(fcs PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../../../cFS/apps/cf/fsw/inc
)
