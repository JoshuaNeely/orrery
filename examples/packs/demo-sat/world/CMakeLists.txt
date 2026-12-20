cmake_minimum_required(VERSION 3.26)
project(demo_ext LANGUAGES C CXX)

find_package(Python3 REQUIRED COMPONENTS Interpreter Development.Module NumPy)
execute_process(
  COMMAND "${Python3_EXECUTABLE}" -c "import bsk_sdk; print(bsk_sdk.cmake_config_dir(), end='')"
  OUTPUT_VARIABLE bsk_sdk_dir)
file(TO_CMAKE_PATH "${bsk_sdk_dir}" bsk_sdk_dir)
set(bsk-sdk_DIR "${bsk_sdk_dir}")
find_package(bsk-sdk CONFIG REQUIRED)

set(EXTENSION_PKG_DIR "${SKBUILD_PLATLIB_DIR}/demo_ext")
bsk_add_extension_compatibility_guard(EXTENSION_NAME "demo_ext" OUTPUT_DIR "${EXTENSION_PKG_DIR}")
bsk_add_swig_module(TARGET residualTorque
  INTERFACE "${CMAKE_CURRENT_SOURCE_DIR}/residualTorque/residualTorque.i"
  SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/residualTorque/residualTorque.cpp"
  INCLUDE_DIRS "${CMAKE_CURRENT_SOURCE_DIR}/residualTorque"
  OUTPUT_DIR "${EXTENSION_PKG_DIR}")
