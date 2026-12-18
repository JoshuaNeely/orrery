
# For the native builds, include a wrapper script to start cFS on the container.
if (${SIMULATION} MATCHES "^native")
    install(PROGRAMS ${CMAKE_CURRENT_LIST_DIR}/container-start DESTINATION cpu1)
endif()

# sc's sample ATS/RTS tables are removed by cfs_mission/build.sh install().

# RTS 5 and 6, the DETUMBLE and unloading responses; sc's own list stops at RTS 4.
if (TARGET sc.table)
    add_cfe_tables(sc.rts005 sc_rts005.c)
    add_cfe_tables(sc.rts006 sc_rts006.c)
endif()

# cFE TIME latches the simulation clock in place of the host clock, so onboard time moves
# only when a frame arrives. cpu2 links the same time library.
target_sources(time PRIVATE ${MISSION_DEFS}/clock/orrery_sim_clock.c)
target_compile_definitions(time PRIVATE CFE_PSP_GetTime=ORRERY_SimClock_Latch)

# HS's watchdog calls reach the world's hardware watchdog, which counts simulated time, in
# place of the PSP's, which does nothing on Linux. The core carries the state.
target_sources(time PRIVATE ${MISSION_DEFS}/clock/orrery_watchdog.c)
if (TARGET hs)
    target_compile_definitions(hs PRIVATE
        CFE_PSP_WatchdogSet=ORRERY_Watchdog_Set
        CFE_PSP_WatchdogGet=ORRERY_Watchdog_Get
        CFE_PSP_WatchdogEnable=ORRERY_Watchdog_Enable
        CFE_PSP_WatchdogDisable=ORRERY_Watchdog_Disable
        CFE_PSP_WatchdogService=ORRERY_Watchdog_Service)
endif()

# This executes the startup script generator
install(SCRIPT ${MISSION_DEFS}/generate_startup.cmake)
install(CODE "generate_cfs_startup_script(\"${TGTNAME}/${INSTALL_SUBDIR}\" ${${TGTNAME}_APPLIST})")
