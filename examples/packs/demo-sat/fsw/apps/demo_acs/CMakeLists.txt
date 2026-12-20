project(DEMO_ACS C)

add_cfe_app(demo_acs fsw/src/demo_acs.c)
target_include_directories(demo_acs PUBLIC fsw/inc)
