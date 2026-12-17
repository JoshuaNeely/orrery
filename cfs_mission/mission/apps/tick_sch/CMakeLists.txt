project(CFE_TICK_SCH C)

add_cfe_app(tick_sch
    fsw/src/tick_sch_app.c
)
target_include_directories(tick_sch PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/fsw/inc)

# Default schedule image; orrery_tables.h holds the vehicle's rows (codegen/emit_tables.py).
add_cfe_tables(tick_sch.schedule fsw/tables/tick_sch_schedule.c)
