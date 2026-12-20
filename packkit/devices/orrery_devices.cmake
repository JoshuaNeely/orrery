# Include from a CPU's install_custom.cmake: builds the device host into the CPU's directory as
# orrery_devices.so, which container-start preloads when the link map places devices.
#
#   orrery_device_models(<name> <sources>...)
#
# builds a pack's model library as devices/<name>.so beside it, against orrery_device.h.
set(ORRERY_DEVICES_DIR ${CMAKE_CURRENT_LIST_DIR})

add_library(orrery_devices_${TGTNAME} SHARED ${ORRERY_DEVICES_DIR}/orrery_devices.c)
set_target_properties(orrery_devices_${TGTNAME} PROPERTIES OUTPUT_NAME orrery_devices PREFIX "")
# The host defines open() and its kin, which the fortified headers declare inline.
target_compile_options(orrery_devices_${TGTNAME} PRIVATE -U_FORTIFY_SOURCE)
target_link_libraries(orrery_devices_${TGTNAME} PRIVATE dl pthread)
install(TARGETS orrery_devices_${TGTNAME} DESTINATION ${TGTNAME})

function(orrery_device_models NAME)
    add_library(${NAME}_${TGTNAME} SHARED ${ARGN})
    set_target_properties(${NAME}_${TGTNAME} PROPERTIES OUTPUT_NAME ${NAME} PREFIX "")
    target_include_directories(${NAME}_${TGTNAME} PRIVATE ${ORRERY_DEVICES_DIR})
    target_link_libraries(${NAME}_${TGTNAME} PRIVATE m)
    install(TARGETS ${NAME}_${TGTNAME} DESTINATION ${TGTNAME}/devices)
endfunction()
