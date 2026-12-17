
# For the native builds, include a wrapper script to start cFS on the container.
if (${SIMULATION} MATCHES "^native")
    install(PROGRAMS ${CMAKE_CURRENT_LIST_DIR}/container-start DESTINATION cpu1)
endif()

# The schedule table uses cf and sc MsgIds, so it needs their include directories.
set(APP_INCLUDE_TABLE_LIST
    $<TARGET_PROPERTY:cf,INCLUDE_DIRECTORIES>
    $<TARGET_PROPERTY:sc,INCLUDE_DIRECTORIES>
)
target_include_directories(sch_lab.table INTERFACE ${APP_INCLUDE_TABLE_LIST})
target_compile_definitions(sch_lab.table INTERFACE)

# sc's sample ATS/RTS tables are removed by cfs_mission/build.sh install().

# cFE TIME latches the simulation clock in place of the host clock, so onboard time moves
# only when a frame arrives. cpu2 links the same time library.
target_sources(time PRIVATE ${MISSION_DEFS}/clock/orrery_sim_clock.c)
target_compile_definitions(time PRIVATE CFE_PSP_GetTime=ORRERY_SimClock_Latch)

# This executes the startup script generator
install(SCRIPT ${MISSION_DEFS}/generate_startup.cmake)
install(CODE "generate_cfs_startup_script(\"${TGTNAME}/${INSTALL_SUBDIR}\" ${${TGTNAME}_APPLIST})")
