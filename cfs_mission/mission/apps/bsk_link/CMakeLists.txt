project(CFE_BSK_LINK C)

# --- the mission EDS schema -------------------------------------------------
# The EDS database and EdsLib runtime are prebuilt by ./edslink/build.sh
# (cfs_mission/build.sh runs it in `all`), outside the cross-toolchain.
if (NOT DEFINED ORRERY_EDSLINK_BUILD AND MISSION_BINARY_DIR
        AND EXISTS "${MISSION_BINARY_DIR}/orrery_edslink_build")
    # Per-CPU sub-builds do not inherit -D options, so build.sh writes this marker file.
    file(READ "${MISSION_BINARY_DIR}/orrery_edslink_build" ORRERY_EDSLINK_BUILD)
    string(STRIP "${ORRERY_EDSLINK_BUILD}" ORRERY_EDSLINK_BUILD)
endif()
if (NOT DEFINED ORRERY_EDSLINK_BUILD)
    get_filename_component(ORRERY_EDSLINK_BUILD
        "${CMAKE_CURRENT_LIST_DIR}/../../../../edslink/build" ABSOLUTE)
endif()
if (NOT DEFINED ORRERY_EDSLIB_ROOT)
    get_filename_component(ORRERY_EDSLIB_ROOT
        "${CMAKE_CURRENT_LIST_DIR}/../../../cFS/tools/eds/edslib" ABSOLUTE)
endif()

set(ORRERY_EDS_DB "${ORRERY_EDSLINK_BUILD}/obj/orrery_eds_db.a")
set(ORRERY_EDS_RUNTIME "${ORRERY_EDSLINK_BUILD}/eds/edslib/fsw/libedslib_runtime_static.a")
# The runtime archive depends on libedslib_minimal; without it the app fails at module load.
set(ORRERY_EDS_MINIMAL "${ORRERY_EDSLINK_BUILD}/eds/edslib/fsw/libedslib_minimal.a")

if (NOT EXISTS "${ORRERY_EDS_DB}" OR NOT EXISTS "${ORRERY_EDS_RUNTIME}"
    OR NOT EXISTS "${ORRERY_EDS_MINIMAL}")
    message(FATAL_ERROR
        "EDS artifacts missing under ${ORRERY_EDSLINK_BUILD}\n"
        "  run: ./edslink/build.sh   (or pass -DORRERY_EDSLINK_BUILD=<dir>)")
endif()

# --- the application ---------------------------------------------------------
# libzmq comes from the build image (native PSP only); EdsLib links statically.
add_cfe_app(bsk_link
    fsw/src/bsk_link.c
    fsw/src/bsk_link_equipment.c
    fsw/src/bsk_link_forward.c
    fsw/src/bsk_link_frames.c
    fsw/src/bsk_link_reader.c
    fsw/src/bsk_link_store.c
    fsw/src/bsk_link_time.c
)

target_include_directories(bsk_link PRIVATE
    "${ORRERY_EDSLINK_BUILD}/inc"
    "${ORRERY_EDSLIB_ROOT}/fsw/inc"
)
# cf_msgids.h (CF command and EOT MIDs) expands into CF's fsw/inc.
target_include_directories(bsk_link PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/../../../cFS/apps/cf/fsw/inc"
)

# Plain signature: add_cfe_app already links this target without keywords.
# whole-archive keeps ORRERY_DATABASE, which is only referenced as an extern.
target_link_libraries(bsk_link
    zmq
    "-Wl,--whole-archive,--no-as-needed"
    "${ORRERY_EDS_DB}"
    "-Wl,--no-whole-archive"
    "${ORRERY_EDS_RUNTIME}"
    "${ORRERY_EDS_MINIMAL}"
)
