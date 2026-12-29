cmake_minimum_required(VERSION 3.18)
project(inkwisp_native_engine LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

set(TRANSCRIBE_CPP_SRC "" CACHE PATH "Path to extracted pinned transcribe.cpp source tree")
set(TRANSCRIBE_CPP_BUILD "" CACHE PATH "Path to built transcribe.cpp static library tree")

if(NOT EXISTS "${TRANSCRIBE_CPP_SRC}/include/transcribe.h")
    message(FATAL_ERROR "TRANSCRIBE_CPP_SRC must contain include/transcribe.h (got '${TRANSCRIBE_CPP_SRC}')")
endif()

set(LIB_TRANSCRIBE "${TRANSCRIBE_CPP_BUILD}/src/libtranscribe.a")
set(LIB_GGML       "${TRANSCRIBE_CPP_BUILD}/ggml/src/libggml.a")
set(LIB_GGML_CPU   "${TRANSCRIBE_CPP_BUILD}/ggml/src/libggml-cpu.a")
set(LIB_GGML_BASE  "${TRANSCRIBE_CPP_BUILD}/ggml/src/libggml-base.a")
set(LIB_GGML_VK    "${TRANSCRIBE_CPP_BUILD}/ggml/src/ggml-vulkan/libggml-vulkan.a")
set(LIB_GGML_CUDA  "${TRANSCRIBE_CPP_BUILD}/ggml/src/ggml-cuda/libggml-cuda.a")

foreach(_req "${LIB_TRANSCRIBE}" "${LIB_GGML}" "${LIB_GGML_CPU}" "${LIB_GGML_BASE}")
    if(NOT EXISTS "${_req}")
        message(FATAL_ERROR "Missing required static library: ${_req}")
    endif()
endforeach()

add_executable(inkwisp-native-engine
    src/main.cpp
    src/engine.cpp
)

target_include_directories(inkwisp-native-engine PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/src"
    "${TRANSCRIBE_CPP_SRC}/include"
)

target_compile_definitions(inkwisp-native-engine PRIVATE TRANSCRIBE_STATIC=1)
target_compile_options(inkwisp-native-engine PRIVATE -O3 -Wall -Wextra)

find_package(Threads REQUIRED)
find_package(OpenSSL QUIET)

set(LINK_LIBS
    "${LIB_TRANSCRIBE}"
    "${LIB_GGML}"
    "${LIB_GGML_CPU}"
)

if(EXISTS "${LIB_GGML_CUDA}")
    find_package(CUDAToolkit REQUIRED)
    list(APPEND LINK_LIBS
        "${LIB_GGML_CUDA}"
        CUDA::cudart
        CUDA::cublas
        CUDA::cublasLt
        CUDA::cuda_driver
    )
    if(DEFINED CUDAToolkit_LIBRARY_DIR)
        set_target_properties(inkwisp-native-engine PROPERTIES
            BUILD_RPATH "${CUDAToolkit_LIBRARY_DIR}"
            INSTALL_RPATH "${CUDAToolkit_LIBRARY_DIR}"
        )
    endif()
endif()

if(EXISTS "${LIB_GGML_VK}")
    find_package(Vulkan REQUIRED)
    list(APPEND LINK_LIBS
        "${LIB_GGML_VK}"
        Vulkan::Vulkan
    )
endif()

list(APPEND LINK_LIBS
    "${LIB_GGML_BASE}"
    Threads::Threads
    ${CMAKE_DL_LIBS}
    m
    rt
)

# OpenMP runtime may be required if ggml-cpu was built with OpenMP enabled.
find_package(OpenMP QUIET)
if(OpenMP_CXX_FOUND)
    list(APPEND LINK_LIBS OpenMP::OpenMP_CXX)
endif()

if(OpenSSL_FOUND)
    target_compile_definitions(inkwisp-native-engine PRIVATE INKWISP_HAVE_OPENSSL=1)
    list(APPEND LINK_LIBS OpenSSL::Crypto)
endif()

target_link_libraries(inkwisp-native-engine PRIVATE ${LINK_LIBS})
