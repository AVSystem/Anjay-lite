# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

from framework_tools.lwm2m.server import coap
import framework_tools.lwm2m.messages as msgs
from framework_tools.lwm2m.coap.packet import ANY

from .app_init import DEFAULT_ENDPOINT

import utils


def handle_request(
        server,
        endpoint=DEFAULT_ENDPOINT,
        *,
        preferred_content_format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
        content=ANY,
        options=ANY,
        timeout_s=None,
        response_code=coap.Code.RES_CHANGED):
    expected = msgs.Lwm2mRequestBootstrap(
        endpoint_name=endpoint,
        preferred_content_format=preferred_content_format,
        content=content,
        options=options)
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()
    utils.assert_msg_equal(expected, pkt)

    if response_code == coap.Code.RES_CHANGED:
        server.send(msgs.Lwm2mChanged.matching(pkt)())
    elif response_code is not None:
        server.send(
            msgs.Lwm2mErrorResponse.matching(pkt)(code=response_code))

    return pkt


def finish(server,
           *,
           content=ANY,
           options=ANY,
           error_code=None,
           timeout_s=None,
           expect_dtls_close_notify=False):
    request = msgs.Lwm2mBootstrapFinish(content=content, options=options)
    server.send(request)
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()

    if error_code is None:
        expected = msgs.Lwm2mChanged.matching(request)()
    else:
        expected = msgs.Lwm2mErrorResponse.matching(request)(code=error_code)
    utils.assert_msg_equal(expected, pkt)

    if expect_dtls_close_notify:
        utils.expect_dtls_close_notify(server)

    return pkt
