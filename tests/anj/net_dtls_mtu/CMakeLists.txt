# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

cmake_minimum_required(VERSION 3.16.0)

project(net_dtls_mtu_tests C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_EXTENSIONS OFF)
set(CMAKE_BUILD_TYPE Debug)

set(ANJ_TESTING ON)
set(ANJ_WITH_SOCKET_POSIX_COMPAT ON)
set(ANJ_NET_WITH_UDP ON)
set(ANJ_NET_WITH_IPV4 ON)
set(ANJ_NET_WITH_IPV6 ON)
set(ANJ_MBEDTLS_ALLOWED_PSK_CIPHERSUITES
    MBEDTLS_TLS_PSK_WITH_AES_128_CCM_8,MBEDTLS_TLS_PSK_WITH_AES_128_CBC_SHA256)

set(anjay_lite_DIR "../../../cmake")

find_package(anjay_lite REQUIRED)
target_compile_options(anj PRIVATE -Wall -Wextra -Werror)

file(GLOB net_dtls_mtu_tests_sources "*.c")
add_executable(net_dtls_mtu_tests ${net_dtls_mtu_tests_sources})

# Rename only the socket implementation so other files use the test mock.
set_property(
    SOURCE "${CMAKE_CURRENT_SOURCE_DIR}/../../../src/anj/compat/posix/anj_socket.c"
    APPEND PROPERTY COMPILE_DEFINITIONS
    anj_udp_get_inner_mtu=anj_udp_get_inner_mtu_original
)

add_subdirectory("${CMAKE_CURRENT_SOURCE_DIR}/../../framework"
    "${CMAKE_CURRENT_BINARY_DIR}/framework_build")

target_link_libraries(net_dtls_mtu_tests PRIVATE anj)
target_link_libraries(net_dtls_mtu_tests PRIVATE test_framework)
