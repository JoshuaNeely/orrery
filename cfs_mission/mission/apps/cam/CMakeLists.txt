project(CFE_CAM C)

# Message structs come from orrery_defs/inc/orrery_bus_msg.h.
add_cfe_app(cam
    fsw/src/cam_app.c
)
# cf_msgids.h (CF_EOT_TLM_MID) expands into CF's fsw/inc.
target_include_directories(cam PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../../../cFS/apps/cf/fsw/inc
)
