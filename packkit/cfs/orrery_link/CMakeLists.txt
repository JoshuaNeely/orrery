project(ORRERY_LINK C)

# The link app: libzmq comes from the build host or image (native PSP only).
add_cfe_app(orrery_link
    fsw/src/orrery_link.c
    fsw/src/orrery_link_map.c
)

target_link_libraries(orrery_link zmq m)
