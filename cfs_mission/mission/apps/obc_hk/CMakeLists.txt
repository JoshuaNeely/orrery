project(CFE_OBC_HK C)

# Message structs come from orrery_defs/inc/orrery_bus_msg.h.
add_cfe_app(obc_hk
    fsw/src/obc_hk_app.c
)

# libm for sqrt (|B|); plain signature because add_cfe_app links this target plain.
target_link_libraries(obc_hk m)
