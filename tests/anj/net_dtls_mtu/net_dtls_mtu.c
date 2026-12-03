/*
 * Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
 * AVSystem Anjay Lite LwM2M SDK
 * All rights reserved.
 *
 * Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
 * See the attached LICENSE file for details.
 */

#if !defined(_POSIX_C_SOURCE) && !defined(__APPLE__)
#    define _POSIX_C_SOURCE 200809L
#endif

#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include <anj/compat/net/anj_dtls.h>
#include <anj/compat/net/anj_net_api.h>
#include <anj/utils.h>

#include "mbedtls/ctr_drbg.h"
#include "mbedtls/debug.h"
#include "mbedtls/error.h"
#include "mbedtls/net_sockets.h"
#include "mbedtls/ssl.h"
#include "mbedtls/ssl_cookie.h"
#include "mbedtls/timing.h"
#include "mbedtls/x509.h"

#include <anj_unit_test.h>

#define PSK_IDENTITY "identity"
#define PSK_KEY "key"

#define IPV4_UDP_OVERHEAD 28
#define MAX_DTLS_MTU 16384
#define AES_BLOCK_SIZE 16

static struct {
    char server_port[sizeof("65535")];
    int mbedtls_result;
    int received_plaintext_size;
    size_t received_udp_payload_size;
    size_t datagrams;
    int ciphersuite_id;
} net_dtls_mtu;

static pthread_mutex_t server_start_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t server_start_cond = PTHREAD_COND_INITIALIZER;
static bool server_binded_or_failed;

// Test assertions use longjmp, which is unsafe from the server thread.
static void check_pthread_result(int result, const char *operation) {
    if (result) {
        char message[128];
        snprintf(message, sizeof(message), "%s failed: %s\n", operation,
                 strerror(result));
        anj_unit_abort__(message, __FILE__, __LINE__);
    }
}

static void notify_server_binded_or_failed(void) {
    check_pthread_result(pthread_mutex_lock(&server_start_mutex),
                         "pthread_mutex_lock");
    server_binded_or_failed = true;
    check_pthread_result(pthread_cond_signal(&server_start_cond),
                         "pthread_cond_signal");
    check_pthread_result(pthread_mutex_unlock(&server_start_mutex),
                         "pthread_mutex_unlock");
}

static void wait_for_server_binded_or_failed(void) {
    check_pthread_result(pthread_mutex_lock(&server_start_mutex),
                         "pthread_mutex_lock");
    while (!server_binded_or_failed) {
        check_pthread_result(pthread_cond_wait(&server_start_cond,
                                               &server_start_mutex),
                             "pthread_cond_wait");
    }
    check_pthread_result(pthread_mutex_unlock(&server_start_mutex),
                         "pthread_mutex_unlock");
}

int anj_udp_get_inner_mtu(anj_net_ctx_t *ctx, int32_t *out_value);

// There is no API for forceing MTU value returned by the UDP socket layer.
// That is why this wrapper is needed.
static int32_t mocked_udp_inner_mtu;
int anj_udp_get_inner_mtu(anj_net_ctx_t *ctx, int32_t *out_value) {
    (void) ctx;
    *out_value = mocked_udp_inner_mtu;
    return ANJ_NET_OK;
}

static int check_psk(void *p_info,
                     mbedtls_ssl_context *ssl,
                     const unsigned char *name,
                     size_t name_len) {
    (void) p_info;
    if (name_len == strlen(PSK_IDENTITY)
            && memcmp(name, PSK_IDENTITY, name_len) == 0) {
        return mbedtls_ssl_set_hs_psk(ssl, (const unsigned char *) PSK_KEY,
                                      strlen(PSK_KEY));
    }
    return -1;
}

static int wrapper_mbedtls_net_recv(void *ctx,
                                    unsigned char *buf,
                                    size_t len,
                                    uint32_t timeout) {
    int ret = mbedtls_net_recv_timeout(ctx, buf, len, timeout);
    if (ret > 0) {
        net_dtls_mtu.received_udp_payload_size = ret;
        net_dtls_mtu.datagrams++;
    }
    return ret;
}

static void *server(void *arg) {
    (void) arg;

    mbedtls_net_context listen_fd, client_fd;
    mbedtls_ssl_context ssl;
    mbedtls_ssl_config conf;
    mbedtls_ssl_cookie_ctx cookie_ctx;
    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context ctr_drbg;
    mbedtls_timing_delay_context timer;
    size_t cliip_len;
    unsigned char client_ip[16] = { 0 };
    struct sockaddr_in server_addr;
    socklen_t server_addr_len = sizeof(server_addr);
    int ret;
    unsigned char buf[MAX_DTLS_MTU] = { 0 };

    mbedtls_net_init(&listen_fd);
    mbedtls_net_init(&client_fd);
    mbedtls_ssl_init(&ssl);
    mbedtls_ssl_config_init(&conf);
    mbedtls_ssl_cookie_init(&cookie_ctx);

    mbedtls_entropy_init(&entropy);

    mbedtls_ctr_drbg_init(&ctr_drbg);
    if ((ret = mbedtls_ctr_drbg_seed(&ctr_drbg, mbedtls_entropy_func, &entropy,
                                     NULL, 0))) {
        goto exit;
    }

    mbedtls_ssl_conf_psk_cb(&conf, check_psk, NULL);

    if ((ret = mbedtls_net_bind(&listen_fd, "0.0.0.0", "0",
                                MBEDTLS_NET_PROTO_UDP))) {
        goto exit;
    }

    if ((ret = getsockname(listen_fd.fd, (struct sockaddr *) &server_addr,
                           &server_addr_len))) {
        goto exit;
    }
    snprintf(net_dtls_mtu.server_port, sizeof(net_dtls_mtu.server_port), "%u",
             (unsigned) ntohs(server_addr.sin_port));

    notify_server_binded_or_failed();

    if ((ret = mbedtls_ssl_config_defaults(&conf,
                                           MBEDTLS_SSL_IS_SERVER,
                                           MBEDTLS_SSL_TRANSPORT_DATAGRAM,
                                           MBEDTLS_SSL_PRESET_DEFAULT))) {
        goto exit;
    }

    mbedtls_ssl_conf_rng(&conf, mbedtls_ctr_drbg_random, &ctr_drbg);

    mbedtls_ssl_conf_read_timeout(&conf, 10000);

    if ((ret = mbedtls_ssl_cookie_setup(&cookie_ctx, mbedtls_ctr_drbg_random,
                                        &ctr_drbg))) {
        goto exit;
    }

    mbedtls_ssl_conf_dtls_cookies(&conf, mbedtls_ssl_cookie_write,
                                  mbedtls_ssl_cookie_check, &cookie_ctx);

    mbedtls_ssl_conf_ciphersuites(&conf,
                                  (int[2]){ net_dtls_mtu.ciphersuite_id, 0 });

    if ((ret = mbedtls_ssl_setup(&ssl, &conf))) {
        goto exit;
    }

    mbedtls_ssl_set_timer_cb(&ssl, &timer, mbedtls_timing_set_delay,
                             mbedtls_timing_get_delay);

reset:
    mbedtls_net_free(&client_fd);

    if ((ret = mbedtls_ssl_session_reset(&ssl))) {
        goto exit;
    }

    if ((ret = mbedtls_net_accept(&listen_fd, &client_fd, client_ip,
                                  sizeof(client_ip), &cliip_len))) {
        goto exit;
    }

    if ((ret = mbedtls_ssl_set_client_transport_id(&ssl, client_ip,
                                                   cliip_len))) {
        goto exit;
    }

    mbedtls_ssl_set_bio(&ssl, &client_fd, mbedtls_net_send, NULL,
                        wrapper_mbedtls_net_recv);

    do {
        ret = mbedtls_ssl_handshake(&ssl);
    } while (ret == MBEDTLS_ERR_SSL_WANT_READ
             || ret == MBEDTLS_ERR_SSL_WANT_WRITE);

    net_dtls_mtu.datagrams = 0;

    if (ret == MBEDTLS_ERR_SSL_HELLO_VERIFY_REQUIRED) {
        ret = 0;
        goto reset;
    }

    if (ret) {
        goto exit;
    }

    do {
        ret = mbedtls_ssl_read(&ssl, buf, sizeof(buf));
    } while (ret == MBEDTLS_ERR_SSL_WANT_READ
             || ret == MBEDTLS_ERR_SSL_WANT_WRITE);

    if (ret <= 0) {
        goto exit;
    }

    net_dtls_mtu.received_plaintext_size = ret;

    do {
        ret = mbedtls_ssl_close_notify(&ssl);
    } while (ret == MBEDTLS_ERR_SSL_WANT_WRITE);

exit:
    mbedtls_net_free(&client_fd);
    mbedtls_net_free(&listen_fd);

    mbedtls_ssl_free(&ssl);
    mbedtls_ssl_config_free(&conf);
    mbedtls_ssl_cookie_free(&cookie_ctx);
    mbedtls_ctr_drbg_free(&ctr_drbg);
    mbedtls_entropy_free(&entropy);

    net_dtls_mtu.mbedtls_result = ret;
    notify_server_binded_or_failed();
    return NULL;
}

static void test_mtu(size_t mtu, int max_unused_bytes) {
    server_binded_or_failed = false;

    pthread_t server_thread;
    const int udp_budget = mtu - IPV4_UDP_OVERHEAD;
    const int dtls_budget = ANJ_MIN(udp_budget, MAX_DTLS_MTU);

    mocked_udp_inner_mtu = udp_budget;

    anj_net_ctx_t *ctx;
    anj_net_config_t config = {
        .secure_socket_config.security = {
            .mode = ANJ_NET_SECURITY_PSK,
            .data.psk = {
                .key = {
                    .tag = ANJ_CRYPTO_SECURITY_TAG_PSK_KEY,
                    .source = ANJ_CRYPTO_DATA_SOURCE_BUFFER,
                    .info.buffer.data = PSK_KEY,
                    .info.buffer.data_size = strlen(PSK_KEY)
                },
                .identity = {
                    .tag = ANJ_CRYPTO_SECURITY_TAG_PSK_IDENTITY,
                    .source = ANJ_CRYPTO_DATA_SOURCE_BUFFER,
                    .info.buffer.data = PSK_IDENTITY,
                    .info.buffer.data_size = strlen(PSK_IDENTITY)
                }
            }
        }
    };

    ANJ_UNIT_ASSERT_SUCCESS(pthread_create(&server_thread, NULL, server, NULL));

    wait_for_server_binded_or_failed();

    ANJ_UNIT_ASSERT_SUCCESS(anj_dtls_create_ctx(&ctx, &config));

    int ret = 0;
    do {
        ret = anj_dtls_connect(ctx, "127.0.0.1", net_dtls_mtu.server_port);
    } while (ret == ANJ_NET_EINPROGRESS);

    ANJ_UNIT_ASSERT_SUCCESS(ret);

    int32_t dtls_payload_budget_returned_by_anjay;
    ANJ_UNIT_ASSERT_SUCCESS(anj_dtls_get_inner_mtu(
            ctx, &dtls_payload_budget_returned_by_anjay));

    const unsigned char payload[MAX_DTLS_MTU] = { 0 };
    size_t bytes_sent = 0;
    ANJ_UNIT_ASSERT_SUCCESS(anj_dtls_send(
            ctx, &bytes_sent, payload, dtls_payload_budget_returned_by_anjay));

    ANJ_UNIT_ASSERT_SUCCESS(pthread_join(server_thread, NULL));

    ANJ_UNIT_ASSERT_SUCCESS(net_dtls_mtu.mbedtls_result);

    ANJ_UNIT_ASSERT_SUCCESS(anj_dtls_cleanup_ctx(&ctx));

    ANJ_UNIT_ASSERT_EQUAL(net_dtls_mtu.received_plaintext_size,
                          dtls_payload_budget_returned_by_anjay);
    ANJ_UNIT_ASSERT_EQUAL(net_dtls_mtu.datagrams, 1);
    if (!max_unused_bytes) {
        ANJ_UNIT_ASSERT_EQUAL(net_dtls_mtu.received_udp_payload_size,
                              dtls_budget);
    } else {
        ANJ_UNIT_ASSERT_TRUE(net_dtls_mtu.received_udp_payload_size
                             <= dtls_budget);
        ANJ_UNIT_ASSERT_TRUE(dtls_budget
                                     - net_dtls_mtu.received_udp_payload_size
                             <= max_unused_bytes);
    }
}

ANJ_UNIT_TEST(net_dtls_mtu, ccm8) {
    size_t mtus[] = { 576, 1200, 1280 };
    net_dtls_mtu.ciphersuite_id = MBEDTLS_TLS_PSK_WITH_AES_128_CCM_8;
    for (uint8_t i = 0; i < ANJ_ARRAY_SIZE(mtus); i++) {
        test_mtu(mtus[i], 0);
    }
}

ANJ_UNIT_TEST(net_dtls_mtu, cbc) {
    size_t mtus[] = { 555, 1208, 1209, 1210 };
    net_dtls_mtu.ciphersuite_id = MBEDTLS_TLS_PSK_WITH_AES_128_CBC_SHA256;
    for (uint8_t i = 0; i < ANJ_ARRAY_SIZE(mtus); i++) {
        test_mtu(mtus[i], AES_BLOCK_SIZE - 1);
    }
}
