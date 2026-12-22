# demo-sat: NASA's stock cFS with the lab apps, a driver app, a control app, and orrery_link.
SET(MISSION_NAME "DemoSat")
SET(SPACECRAFT_ID 0x7A)

list(APPEND MISSION_GLOBAL_APPLIST orrery_link demo_io demo_acs)

SET(MISSION_CPUNAMES cpu1)

SET(cpu1_PROCESSORID 1)
SET(cpu1_APPLIST ci_lab to_lab sch_lab)
SET(cpu1_FILELIST cfe_es_startup.scr orrery_link.map)
