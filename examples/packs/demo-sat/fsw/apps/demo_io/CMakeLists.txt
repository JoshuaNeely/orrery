project(DEMO_IO C)

add_cfe_app(demo_io fsw/src/demo_io.c)
target_include_directories(demo_io PUBLIC fsw/inc ${CMAKE_CURRENT_SOURCE_DIR}/../demo_acs/fsw/inc)
