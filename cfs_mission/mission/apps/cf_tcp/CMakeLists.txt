project(CFE_CF_TCP C)

# CFDP transport bridge between CF's channel PDUs and one ground TCP connection.
add_cfe_app(cf_tcp
    fsw/src/cf_tcp.c
)
# cf_msgids.h includes cf_topicids.h from CF's fsw/inc.
target_include_directories(cf_tcp PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/../../../cFS/apps/cf/fsw/inc
)
