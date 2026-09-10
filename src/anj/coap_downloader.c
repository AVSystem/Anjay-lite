/*
 * Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
 * AVSystem Anjay Lite LwM2M SDK
 * All rights reserved.
 *
 * Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
 * See the attached LICENSE file for details.
 */

#include "init_internal.h"

#define ANJ_LOG_SOURCE_FILE_ID 48

#include <assert.h>
#include <inttypes.h>
#include <stdbool.h>
#include <string.h>

#include <anj/coap_downloader.h>
#include <anj/compat/net/anj_net_api.h>
#include <anj/compat/time.h>
#include <anj/defs.h>
#include <anj/log.h>
#include <anj/time.h>

#include "coap/coap.h"
#include "core/core_utils.h"
#include "core/srv_conn.h"
#include "exchange.h"

#ifdef ANJ_WITH_COAP_DOWNLOADER

#    define downloader_log(...) anj_log(coap_downloader, __VA_ARGS__)

static bool can_start(const anj_coap_downloader_t *ctx) {
    switch (ctx->status) {
    case ANJ_COAP_DOWNLOADER_STATUS_INITIAL:
    case ANJ_COAP_DOWNLOADER_STATUS_FINISHED:
    case ANJ_COAP_DOWNLOADER_STATUS_FAILED:
        return true;
    default:
        return false;
    }
}

static bool can_terminate(const anj_coap_downloader_t *ctx) {
    switch (ctx->status) {
    case ANJ_COAP_DOWNLOADER_STATUS_STARTING:
    case ANJ_COAP_DOWNLOADER_STATUS_DOWNLOADING:
    case ANJ_COAP_DOWNLOADER_STATUS_RETRYING:
    case ANJ_COAP_DOWNLOADER_STATUS_WAITING_FOR_RETRY:
    case ANJ_COAP_DOWNLOADER_STATUS_RESUMING:
    case ANJ_COAP_DOWNLOADER_STATUS_SUSPENDED:
        return true;
    default:
        return false;
    }
}

static bool can_retry(anj_coap_downloader_t *ctx) {
    return ctx->current_retry_attempts + 1 < ctx->retry_count
           && ctx->error_code != ANJ_COAP_DOWNLOADER_ERR_TERMINATED
           && ctx->error_code != ANJ_COAP_DOWNLOADER_ERR_ETAG_MISMATCH;
}

static bool can_suspend(const anj_coap_downloader_t *ctx) {
    switch (ctx->status) {
    case ANJ_COAP_DOWNLOADER_STATUS_STARTING:
    case ANJ_COAP_DOWNLOADER_STATUS_DOWNLOADING:
    case ANJ_COAP_DOWNLOADER_STATUS_RETRYING:
    case ANJ_COAP_DOWNLOADER_STATUS_WAITING_FOR_RETRY:
    case ANJ_COAP_DOWNLOADER_STATUS_RESUMING:
        return true;
    default:
        return false;
    }
}

static bool can_resume(const anj_coap_downloader_t *ctx) {
    return ctx->status == ANJ_COAP_DOWNLOADER_STATUS_SUSPENDED;
}

static int connect_with_server(anj_coap_downloader_t *ctx) {
    char hostname[ANJ_SERVER_URI_MAX_SIZE] = { 0 };
    char port[ANJ_U16_STR_MAX_LEN + 1] = { 0 };
    memcpy(hostname, ctx->host, ctx->host_len);
    memcpy(port, ctx->port, ctx->port_len);
    return _anj_srv_conn_connect(&ctx->connection_ctx,
                                 ctx->binding,
                                 &ctx->net_socket_cfg,
                                 hostname,
                                 port);
}

static void exchange_completion(void *arg_ptr,
                                const _anj_coap_msg_t *response,
                                int result) {
    (void) response;
    anj_coap_downloader_t *ctx = (anj_coap_downloader_t *) arg_ptr;

    if (result == _ANJ_EXCHANGE_RESULT_SUCCESS) {
        downloader_log(L_DEBUG, "Download finished successfully");
        return;
    }
    if (ctx->error_code) {
        return; // already set by anj_coap_downloader_step
    }
    // For network error or termination a ctx->error_code is already set
    // _ANJ_EXCHANGE_ERROR_REQUEST is not checked because
    // exchange_write_payload always returns zero
    if (result == _ANJ_EXCHANGE_ERROR_TIMEOUT) {
        ctx->error_code = ANJ_COAP_DOWNLOADER_ERR_TIMEOUT;
    }
    if (result == _ANJ_EXCHANGE_ERROR_SERVER_RESPONSE) {
        ctx->error_code = ANJ_COAP_DOWNLOADER_ERR_INVALID_RESPONSE;
    }
    if (result == _ANJ_EXCHANGE_ERROR_PROTOCOL) {
        ctx->error_code = ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
    }
}

static uint8_t exchange_write_payload(void *arg_ptr,
                                      uint8_t *payload,
                                      size_t payload_len,
                                      bool last_block) {
    anj_coap_downloader_t *ctx = (anj_coap_downloader_t *) arg_ptr;
    ctx->event_cb(ctx->event_cb_arg, ctx,
                  ANJ_COAP_DOWNLOADER_STATUS_DOWNLOADING, payload, payload_len);

    // there is no point in calling suspend after receiving the last block
    // so we can ignore it (restore correct state, and finish the download
    // successfully) suspend will set cleanup_action and status so we must reset
    // it
    if (last_block
            && ctx->cleanup_action == _ANJ_COAP_DOWNLOADER_CLEANUP_SUSPEND) {
        downloader_log(
                L_WARNING,
                "Ignoring suspend request after receiving the last block");
        ctx->cleanup_action = _ANJ_COAP_DOWNLOADER_CLEANUP_NONE;
        ctx->status = ANJ_COAP_DOWNLOADER_STATUS_DOWNLOADING;
    }
    if (payload_len > 0) {
        ctx->current_retry_attempts = 0;
    }
    return 0;
}

static void store_block2_progress(anj_coap_downloader_t *ctx,
                                  const _anj_block_t *block,
                                  _anj_exchange_state_t exchange_state) {
    if (block->block_type == _ANJ_OPTION_BLOCK_2 && block->size
            && block->more_flag
            && exchange_state != _ANJ_EXCHANGE_STATE_WAITING_MSG
            && ctx->error_code == 0) {
        ctx->server_block2_size = block->size;
        ctx->next_block2_number = block->number + 1;
    }
}

static int get_paths_from_uri(const char *uri, _anj_attr_downloader_t *attr) {
    attr->paths_count = 0;
    const char *path_start = strstr(uri, "://");
    if (!path_start) {
        // theoretically, this should never happen, because the URI is checked
        // in anj_coap_downloader_start, but let's be safe
        downloader_log(L_ERROR, "Invalid URI scheme");
        return ANJ_COAP_DOWNLOADER_ERR_INVALID_URI; // invalid scheme
    }
    path_start += 3; // skip "://"
    // find first '/' - this is the start of the path
    path_start = strchr(path_start, '/');
    if (!path_start) {
        return 0;
    }

    path_start++; // skip first '/', because it's not a segment but a separator
    const char *path_end = path_start;

    while (*path_end) {
        if (*path_end == '/') {
            if (attr->paths_count >= ANJ_COAP_DOWNLOADER_MAX_PATHS_NUMBER) {
                downloader_log(L_ERROR,
                               "ANJ_COAP_DOWNLOADER_MAX_PATHS_NUMBER exceeded");
                return ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
            }
            attr->path[attr->paths_count] = path_start;
            attr->path_len[attr->paths_count++] =
                    (uint16_t) (path_end - path_start);
            path_start = path_end + 1;
        }
        path_end++;
    }

    // final segment (also empty if URI ends with '/')
    if (path_start <= path_end) {
        if (attr->paths_count >= ANJ_COAP_DOWNLOADER_MAX_PATHS_NUMBER) {
            downloader_log(L_ERROR,
                           "ANJ_COAP_DOWNLOADER_MAX_PATHS_NUMBER exceeded");
            return ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
        }
        attr->path[attr->paths_count] = path_start;
        attr->path_len[attr->paths_count++] =
                (uint16_t) (path_end - path_start);
    }

    return 0;
}

static int start_new_exchange(anj_coap_downloader_t *ctx) {
    _anj_exchange_handlers_t handlers = {
        .read_payload = NULL,
        .completion = exchange_completion,
        .write_payload = exchange_write_payload,
        .arg = ctx,
    };

    _anj_coap_msg_t request;
    memset(&request, 0, sizeof(request));
    request.operation = _ANJ_OP_COAP_DOWNLOADER_GET;
    int res = get_paths_from_uri(ctx->uri, &request.attr.downloader_attr);
    if (res) {
        return res;
    }

    // start new exchange, this function can't return error if no payload is get
    // payload pointer can be set to ctx->msg_buffer because it is not used
    _anj_exchange_new_client_request(&ctx->exchange_ctx, &request, &handlers,
                                     ctx->msg_buffer,
                                     ANJ_COAP_DOWNLOADER_MAX_MSG_SIZE);

    if (ctx->next_block2_number > 0) {
        if (!ctx->server_block2_size) {
            return ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
        }
        _anj_exchange_set_next_block2_number(&ctx->exchange_ctx, &request,
                                             ctx->next_block2_number,
                                             ctx->server_block2_size);
    }

    res = _anj_coap_encode_udp(&request, ctx->msg_buffer,
                               ANJ_COAP_DOWNLOADER_MAX_MSG_SIZE,
                               &ctx->out_msg_len);
    if (res) {
        _anj_exchange_terminate(&ctx->exchange_ctx,
                                _ANJ_EXCHANGE_ERROR_PROTOCOL);
        return ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
    }
    return 0;
}

static int check_etag_mismatch(_anj_etag_t *etag,
                               const _anj_etag_t *etag_from_msg) {
    if (etag->size == 0) {
        // No ETag set, so no mismatch
        *etag = *etag_from_msg;
        return 0;
    }
    if (etag->size != etag_from_msg->size) {
        return ANJ_COAP_DOWNLOADER_ERR_ETAG_MISMATCH;
    }
    for (size_t i = 0; i < etag->size; i++) {
        if (etag->bytes[i] != etag_from_msg->bytes[i]) {
            return ANJ_COAP_DOWNLOADER_ERR_ETAG_MISMATCH;
        }
    }
    downloader_log(L_TRACE, "ETag matched");
    return 0;
}

static int
send_encoded_exchange_message(anj_coap_downloader_t *ctx,
                              _anj_coap_msg_t *msg,
                              _anj_exchange_state_t *exchange_state) {
    int result = _anj_srv_conn_send(&ctx->connection_ctx, ctx->msg_buffer,
                                    ctx->out_msg_len);
    if (anj_net_is_inprogress(result)) {
        *exchange_state = _anj_exchange_process(&ctx->exchange_ctx,
                                                ANJ_EXCHANGE_EVENT_NONE, msg);
        return *exchange_state == _ANJ_EXCHANGE_STATE_FINISHED
                       ? ANJ_COAP_DOWNLOADER_ERR_NETWORK
                       : result;
    }
    if (result) {
        return ANJ_COAP_DOWNLOADER_ERR_NETWORK;
    }

    *exchange_state =
            _anj_exchange_process(&ctx->exchange_ctx,
                                  ANJ_EXCHANGE_EVENT_SEND_CONFIRMATION, msg);
    return 0;
}

static int handle_request(anj_coap_downloader_t *ctx) {
    int result = 0;
    _anj_exchange_state_t exchange_state =
            _anj_exchange_get_state(&ctx->exchange_ctx);
    _anj_coap_msg_t msg;
    memset(&msg, 0, sizeof(msg));
    while (1) {
        if (exchange_state == _ANJ_EXCHANGE_STATE_WAITING_SEND_CONFIRMATION
                || exchange_state == _ANJ_EXCHANGE_STATE_MSG_TO_SEND) {
            // For both cases we need to send a message but for new message we
            // also need to build CoAP message first.
            if (exchange_state == _ANJ_EXCHANGE_STATE_MSG_TO_SEND) {
                result = _anj_coap_encode_udp(&msg, ctx->msg_buffer,
                                              ANJ_COAP_DOWNLOADER_MAX_MSG_SIZE,
                                              &ctx->out_msg_len);
                if (result) {
                    return ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
                }
            }
            result = send_encoded_exchange_message(ctx, &msg, &exchange_state);
            if (result) {
                return result;
            }
        }

        if (exchange_state == _ANJ_EXCHANGE_STATE_WAITING_MSG) {
            size_t msg_size;
            result = _anj_srv_conn_receive(&ctx->connection_ctx,
                                           ctx->msg_buffer, &msg_size,
                                           ANJ_COAP_DOWNLOADER_MAX_MSG_SIZE);
            if (anj_net_is_inprogress(result)) {
                return result;
            }
            if (anj_net_is_again(result)) {
                // check for receive timeout, if occurred, it will be set in
                // completion callback
                exchange_state =
                        _anj_exchange_process(&ctx->exchange_ctx,
                                              ANJ_EXCHANGE_EVENT_NONE, &msg);
                if (exchange_state == _ANJ_EXCHANGE_STATE_WAITING_MSG) {
                    // we're still waiting for a message
                    return result;
                }
            } else if (result) {
                return ANJ_COAP_DOWNLOADER_ERR_NETWORK;
            } else {
                result = _anj_coap_decode_udp(ctx->msg_buffer, msg_size, &msg);
                if (result) {
                    return ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
                } else {
                    if (msg.attr.downloader_attr.total_size != 0) {
                        downloader_log(L_INFO,
                                       "Total resource size: %" PRIu32 " bytes",
                                       msg.attr.downloader_attr.total_size);
                    }
                    // check ETag mismatch only for responses that are not
                    // error responses or reset messages
                    if (_anj_coap_is_response(msg.operation)
                            && msg.msg_code < ANJ_COAP_CODE_BAD_REQUEST
                            && check_etag_mismatch(
                                       &ctx->etag,
                                       &msg.attr.downloader_attr.etag)) {
                        downloader_log(L_ERROR, "ETag mismatch");
                        return ANJ_COAP_DOWNLOADER_ERR_ETAG_MISMATCH;
                    }
                    // _anj_exchange_process() may overwrite msg with the next
                    // outbound request, so keep the received Block2 metadata.
                    _anj_block_t response_block = msg.block;
                    exchange_state =
                            _anj_exchange_process(&ctx->exchange_ctx,
                                                  ANJ_EXCHANGE_EVENT_NEW_MSG,
                                                  &msg);
                    store_block2_progress(ctx, &response_block, exchange_state);

                    // A callback may request suspend or terminate. Preserve an
                    // Empty ACK before termination, but do not continue with
                    // any subsequent request.
                    if (ctx->cleanup_action
                            != _ANJ_COAP_DOWNLOADER_CLEANUP_NONE) {
                        if (exchange_state == _ANJ_EXCHANGE_STATE_MSG_TO_SEND
                                && msg.operation == _ANJ_OP_COAP_EMPTY_MSG) {
                            result = _anj_coap_encode_udp(
                                    &msg, ctx->msg_buffer,
                                    ANJ_COAP_DOWNLOADER_MAX_MSG_SIZE,
                                    &ctx->out_msg_len);
                            if (result) {
                                return ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
                            }
                            ctx->pending_empty_ack = true;
                        }
                        return 0;
                    }
                }
            }
        }

        // exchange finished, but operation status is not checked here
        if (exchange_state == _ANJ_EXCHANGE_STATE_FINISHED) {
            return 0;
        }
    }
}

static void handle_event_cb(anj_coap_downloader_t *ctx,
                            anj_coap_downloader_status_t current_status) {
    if (ctx->last_reported_status != current_status) {
        ctx->event_cb(ctx->event_cb_arg, ctx, current_status, NULL, 0);
        ctx->last_reported_status = current_status;
    }
}

static void
request_cleanup(anj_coap_downloader_t *ctx,
                _anj_coap_downloader_cleanup_action_t cleanup_action) {
    // guard for ourselves to not request cleanup with a meaningless state
    assert(cleanup_action != _ANJ_COAP_DOWNLOADER_CLEANUP_NONE);
    ctx->cleanup_action = cleanup_action;
    ctx->status = ANJ_COAP_DOWNLOADER_STATUS_FINISHING;
}

static int get_exchange_termination_reason(const anj_coap_downloader_t *ctx) {
    if (ctx->cleanup_action == _ANJ_COAP_DOWNLOADER_CLEANUP_SUSPEND
            || ctx->cleanup_action == _ANJ_COAP_DOWNLOADER_CLEANUP_TERMINATE) {
        return _ANJ_EXCHANGE_ERROR_TERMINATED;
    }
    return ctx->error_code == ANJ_COAP_DOWNLOADER_ERR_NETWORK
                   ? _ANJ_EXCHANGE_ERROR_NETWORK
                   : _ANJ_EXCHANGE_ERROR_PROTOCOL;
}

static void schedule_retry(anj_coap_downloader_t *ctx) {
    downloader_log(L_WARNING,
                   "Download attempt %" PRIu8 "/%" PRIu8
                   " failed. Next attempt scheduled in %ss",
                   ctx->current_retry_attempts + 1,
                   ctx->retry_count,
                   ANJ_TIME_DURATION_AS_STRING(ctx->retry_delay,
                                               ANJ_TIME_UNIT_S));
    ctx->status = ANJ_COAP_DOWNLOADER_STATUS_WAITING_FOR_RETRY;
    ctx->current_retry_attempts++;
    ctx->scheduled_retry_time =
            anj_time_monotonic_add(anj_time_monotonic_now(), ctx->retry_delay);

    // clean error code the has caused the retry
    ctx->error_code = 0;
}

static void step_finishing(anj_coap_downloader_t *ctx) {
    assert(ctx->cleanup_action != _ANJ_COAP_DOWNLOADER_CLEANUP_NONE);

    if (ctx->pending_empty_ack) {
        _anj_coap_msg_t msg;
        memset(&msg, 0, sizeof(msg));
        _anj_exchange_state_t exchange_state =
                _anj_exchange_get_state(&ctx->exchange_ctx);
        int result = send_encoded_exchange_message(ctx, &msg, &exchange_state);
        if (anj_net_is_inprogress(result)) {
            return;
        }

        ctx->pending_empty_ack = false;
        if (result && !ctx->error_code) {
            ctx->error_code = result;
        }
        // Do not process any follow-up message prepared by the exchange. The
        // next step will terminate the exchange and close the connection.
        return;
    }

    if (_anj_exchange_ongoing_exchange(&ctx->exchange_ctx)) {
        _anj_exchange_terminate(&ctx->exchange_ctx,
                                get_exchange_termination_reason(ctx));
    }

    int result = _anj_srv_conn_close(&ctx->connection_ctx, true);
    if (anj_net_is_inprogress(result)) {
        return;
    }

    if (result && !ctx->error_code) {
        ctx->error_code = ANJ_COAP_DOWNLOADER_ERR_NETWORK;
    }

    _anj_coap_downloader_cleanup_action_t action = ctx->cleanup_action;
    ctx->cleanup_action = _ANJ_COAP_DOWNLOADER_CLEANUP_NONE;

    if (action == _ANJ_COAP_DOWNLOADER_CLEANUP_FINALIZE
            || action == _ANJ_COAP_DOWNLOADER_CLEANUP_TERMINATE) {
        handle_event_cb(ctx, ANJ_COAP_DOWNLOADER_STATUS_FINISHING);
    }

    switch (action) {
    case _ANJ_COAP_DOWNLOADER_CLEANUP_SUSPEND:
        ctx->status = ANJ_COAP_DOWNLOADER_STATUS_SUSPENDED;
        break;

    case _ANJ_COAP_DOWNLOADER_CLEANUP_TERMINATE:
        ctx->error_code = ANJ_COAP_DOWNLOADER_ERR_TERMINATED;
        ctx->status = ANJ_COAP_DOWNLOADER_STATUS_FAILED;
        downloader_log(L_INFO, "Download terminated by user");
        break;

    case _ANJ_COAP_DOWNLOADER_CLEANUP_RETRY:
        schedule_retry(ctx);
        break;

    case _ANJ_COAP_DOWNLOADER_CLEANUP_FINALIZE:
        ctx->status = ctx->error_code ? ANJ_COAP_DOWNLOADER_STATUS_FAILED
                                      : ANJ_COAP_DOWNLOADER_STATUS_FINISHED;
        if (ctx->error_code) {
            downloader_log(L_ERROR, "Download finished with error: %d",
                           ctx->error_code);
        } else {
            downloader_log(L_INFO, "Download finished successfully");
        }
        break;

    default:
        assert(0);
    }
}

void anj_coap_downloader_step(anj_coap_downloader_t *ctx) {
    assert(ctx);

    switch (ctx->status) {
    case ANJ_COAP_DOWNLOADER_STATUS_STARTING:
    case ANJ_COAP_DOWNLOADER_STATUS_RETRYING:
    case ANJ_COAP_DOWNLOADER_STATUS_RESUMING: {
        handle_event_cb(ctx, ctx->status);
        // A callback invoked above may have requested suspension or
        // termination. Handle cleanup before continuing the download.
        if (ctx->cleanup_action != _ANJ_COAP_DOWNLOADER_CLEANUP_NONE) {
            request_cleanup(ctx, ctx->cleanup_action);
            break;
        }
        int result = connect_with_server(ctx);
        if (anj_net_is_inprogress(result)) {
            break;
        }
        if (!anj_net_is_ok(result)) {
            ctx->error_code = ANJ_COAP_DOWNLOADER_ERR_NETWORK;
            request_cleanup(ctx,
                            can_retry(ctx)
                                    ? _ANJ_COAP_DOWNLOADER_CLEANUP_RETRY
                                    : _ANJ_COAP_DOWNLOADER_CLEANUP_FINALIZE);
            break;
        }
        result = start_new_exchange(ctx);
        if (result) {
            ctx->error_code = result;
            request_cleanup(ctx,
                            can_retry(ctx)
                                    ? _ANJ_COAP_DOWNLOADER_CLEANUP_RETRY
                                    : _ANJ_COAP_DOWNLOADER_CLEANUP_FINALIZE);
            break;
        }
        ctx->status = ANJ_COAP_DOWNLOADER_STATUS_DOWNLOADING;
        break;
    }
    case ANJ_COAP_DOWNLOADER_STATUS_DOWNLOADING: {
        int result = handle_request(ctx);
        if (ctx->cleanup_action != _ANJ_COAP_DOWNLOADER_CLEANUP_NONE) {
            request_cleanup(ctx, ctx->cleanup_action);
            break;
        }
        if (anj_net_is_again(result) || anj_net_is_inprogress(result)) {
            break;
        }
        if (result) {
            ctx->error_code = result;
        }

        // ctx->error_code can also be set in exchange_completion() function
        // even if result == 0
        if (ctx->error_code) {
            downloader_log(L_ERROR, "Download failed with error: %d",
                           ctx->error_code);
            request_cleanup(ctx,
                            can_retry(ctx)
                                    ? _ANJ_COAP_DOWNLOADER_CLEANUP_RETRY
                                    : _ANJ_COAP_DOWNLOADER_CLEANUP_FINALIZE);
        } else {
            request_cleanup(ctx, _ANJ_COAP_DOWNLOADER_CLEANUP_FINALIZE);
        }
        break;
    }
    case ANJ_COAP_DOWNLOADER_STATUS_WAITING_FOR_RETRY: {
        handle_event_cb(ctx, ANJ_COAP_DOWNLOADER_STATUS_WAITING_FOR_RETRY);
        if (ctx->cleanup_action != _ANJ_COAP_DOWNLOADER_CLEANUP_NONE) {
            request_cleanup(ctx, ctx->cleanup_action);
            break;
        }
        if (anj_time_monotonic_geq(anj_time_monotonic_now(),
                                   ctx->scheduled_retry_time)) {
            ctx->status = ANJ_COAP_DOWNLOADER_STATUS_RETRYING;
        }
        break;
    }
    case ANJ_COAP_DOWNLOADER_STATUS_FINISHING: {
        step_finishing(ctx);
        break;
    }
    default:
        handle_event_cb(ctx, ctx->status);
        break;
    }
}

int anj_coap_downloader_init(
        anj_coap_downloader_t *ctx,
        const anj_coap_downloader_configuration_t *config) {
    assert(ctx);
    assert(config);
    assert(config->event_cb);

    downloader_log(L_INFO, "Initializing CoAP downloader");

    memset(ctx, 0, sizeof(*ctx));

    ctx->event_cb = config->event_cb;
    ctx->event_cb_arg = config->event_cb_arg;
    ctx->retry_count = config->retry_count;
    ctx->retry_delay = config->retry_delay;
    ctx->current_retry_attempts = 0;
    ctx->next_block2_number = 0;
    ctx->server_block2_size = 0;
    ctx->cleanup_action = _ANJ_COAP_DOWNLOADER_CLEANUP_NONE;

    if (_anj_exchange_init(&ctx->exchange_ctx)) {
        return ANJ_COAP_DOWNLOADER_ERR_INTERNAL;
    }
    if (config->udp_tx_params) {
        _anj_exchange_set_udp_tx_params(&ctx->exchange_ctx,
                                        config->udp_tx_params);
    }

    ctx->status = ANJ_COAP_DOWNLOADER_STATUS_INITIAL;
    ctx->last_reported_status = ANJ_COAP_DOWNLOADER_STATUS_INITIAL;
    return 0;
}

int anj_coap_downloader_get_error(anj_coap_downloader_t *ctx) {
    assert(ctx);
    return ctx->error_code;
}

static int start_download(anj_coap_downloader_t *ctx,
                          const char *uri,
                          const anj_net_config_t *net_config) {
    downloader_log(L_INFO, "Starting CoAP download from %s", uri);

    _anj_core_utils_uri_components_t uri_components;
    if (_anj_core_utils_parse_uri_components(uri, false, &uri_components)) {
        downloader_log(L_ERROR, "Invalid URI scheme");
        return ANJ_COAP_DOWNLOADER_ERR_INVALID_URI;
    }
    ctx->binding = uri_components.binding_type;
    ctx->host = uri_components.host;
    ctx->host_len = uri_components.host_len;
    ctx->port = uri_components.port;
    ctx->port_len = uri_components.port_len;

    ctx->current_retry_attempts = 0;

    if (!net_config && uri_components.binding_type == ANJ_NET_BINDING_DTLS) {
        downloader_log(L_ERROR, "No network configuration for secure CoAP");
        return ANJ_COAP_DOWNLOADER_ERR_INVALID_CONFIGURATION;
    }

    if (net_config) {
        ctx->net_socket_cfg = *net_config;
    }

    ctx->uri = uri;
    ctx->error_code = 0;

    return 0;
}

int anj_coap_downloader_start(anj_coap_downloader_t *ctx,
                              const char *uri,
                              const anj_net_config_t *net_config) {
    assert(ctx);
    assert(uri);

    if (!can_start(ctx)) {
        downloader_log(L_ERROR, "Invalid state to start the download");
        return ANJ_COAP_DOWNLOADER_ERR_IN_PROGRESS;
    }

    const int result = start_download(ctx, uri, net_config);
    if (result) {
        return result;
    }

    ctx->next_block2_number = 0;
    ctx->server_block2_size = 0;
    ctx->etag.size = 0;
    ctx->cleanup_action = _ANJ_COAP_DOWNLOADER_CLEANUP_NONE;
    ctx->pending_empty_ack = false;

    ctx->status = ANJ_COAP_DOWNLOADER_STATUS_STARTING;

    return 0;
}

void anj_coap_downloader_terminate(anj_coap_downloader_t *ctx) {
    assert(ctx);

    if (!can_terminate(ctx)) {
        downloader_log(L_DEBUG, "No download in progress");
        return;
    }
    downloader_log(L_DEBUG, "Terminating CoAP download");
    ctx->error_code = ANJ_COAP_DOWNLOADER_ERR_TERMINATED;
    request_cleanup(ctx, _ANJ_COAP_DOWNLOADER_CLEANUP_TERMINATE);
}

int anj_coap_downloader_suspend(anj_coap_downloader_t *ctx) {
    assert(ctx);

    if (ctx->status == ANJ_COAP_DOWNLOADER_STATUS_SUSPENDED
            || ctx->cleanup_action == _ANJ_COAP_DOWNLOADER_CLEANUP_SUSPEND) {
        downloader_log(L_DEBUG, "Download already suspended");
        return 0;
    }

    if (!can_suspend(ctx)) {
        downloader_log(L_DEBUG, "No download in progress");
        return ANJ_COAP_DOWNLOADER_ERR_INVALID_STATE;
    }
    downloader_log(L_DEBUG, "Suspending CoAP download");

    request_cleanup(ctx, _ANJ_COAP_DOWNLOADER_CLEANUP_SUSPEND);

    return 0;
}

int anj_coap_downloader_resume(anj_coap_downloader_t *ctx) {
    assert(ctx);

    if (!can_resume(ctx)) {
        downloader_log(L_ERROR, "Download is not suspended");
        return ANJ_COAP_DOWNLOADER_ERR_INVALID_STATE;
    }

    const int result = start_download(ctx, ctx->uri, &ctx->net_socket_cfg);
    if (result) {
        return result;
    }

    ctx->status = ANJ_COAP_DOWNLOADER_STATUS_RESUMING;

    return 0;
}

#endif // ANJ_WITH_COAP_DOWNLOADER
