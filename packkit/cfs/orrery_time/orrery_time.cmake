# Include from a CPU's install_custom.cmake: cFE TIME latches the world's simulation time in
# place of the host clock, so onboard time moves only when orrery_link sets it each step.
target_sources(time PRIVATE ${CMAKE_CURRENT_LIST_DIR}/orrery_sim_clock.c)
target_include_directories(time PRIVATE ${CMAKE_CURRENT_LIST_DIR})
target_compile_definitions(time PRIVATE CFE_PSP_GetTime=ORRERY_SimClock_Latch)
