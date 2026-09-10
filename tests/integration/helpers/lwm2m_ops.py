# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

from framework_tools.lwm2m.server import coap
import framework_tools.lwm2m.messages as msgs
from framework_tools.lwm2m.coap.packet import ANY

from .app_init import DEFAULT_ENDPOINT, DEFAULT_LIFETIME

import utils


def read(server,
         path,
         format=None,
         content=ANY,
         *,
         options=ANY,
         error_code=None,
         timeout_s=None):
    request = msgs.Lwm2mRead(path, accept=format, options=options)
    server.send(request)
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()

    if error_code is None:
        expected = msgs.Lwm2mContent.matching(request)(content=content)
    else:
        expected = msgs.Lwm2mErrorResponse.matching(request)(code=error_code)
    utils.assert_msg_equal(expected, pkt)
    return pkt


def write(server,
          path,
          content,
          format=coap.ContentFormat.TEXT_PLAIN,
          *,
          update=False,
          options=ANY,
          error_code=None,
          timeout_s=None):
    request = msgs.Lwm2mWrite(
        path,
        content=content,
        format=format,
        update=update,
        options=options)
    server.send(request)
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()

    if error_code is None:
        expected = msgs.Lwm2mChanged.matching(request)()
    else:
        expected = msgs.Lwm2mErrorResponse.matching(request)(code=error_code)
    utils.assert_msg_equal(expected, pkt)
    return pkt


def execute(server,
            path,
            content=b"",
            *,
            options=ANY,
            error_code=None,
            timeout_s=None):
    request = msgs.Lwm2mExecute(path, content=content, options=options)
    server.send(request)
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()

    if error_code is None:
        expected = msgs.Lwm2mChanged.matching(request)()
    else:
        expected = msgs.Lwm2mErrorResponse.matching(request)(code=error_code)
    utils.assert_msg_equal(expected, pkt)
    return pkt


def create(server,
           path,
           content=b"",
           format=coap.ContentFormat.APPLICATION_LWM2M_TLV,
           *,
           options=ANY,
           error_code=None,
           timeout_s=None):
    request = msgs.Lwm2mCreate(
        path, content=content, format=format, options=options)
    server.send(request)
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()

    if error_code is None:
        expected = msgs.Lwm2mCreated.matching(request)()
    else:
        expected = msgs.Lwm2mErrorResponse.matching(request)(code=error_code)
    utils.assert_msg_equal(expected, pkt)
    return pkt


def delete(server,
           path,
           *,
           options=ANY,
           error_code=None,
           timeout_s=None):
    request = msgs.Lwm2mDelete(path, options=options)
    server.send(request)
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()

    if error_code is None:
        expected = msgs.Lwm2mDeleted.matching(request)()
    else:
        expected = msgs.Lwm2mErrorResponse.matching(request)(code=error_code)
    utils.assert_msg_equal(expected, pkt)
    return pkt


def handle_register(server,
                    endpoint=DEFAULT_ENDPOINT,
                    lifetime=DEFAULT_LIFETIME,
                    *,
                    lwm2m_version="1.2",
                    binding="U",
                    queue_mode=False,
                    timeout_s=None,
                    response_code=coap.Code.RES_CREATED,
                    location=None):
    queue_mode_query = "&Q" if queue_mode else ""
    expected = msgs.Lwm2mRegister(
        f"/rd?ep={endpoint}&lt={lifetime}&lwm2m={lwm2m_version}"
        f"&b={binding}{queue_mode_query}")
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()
    utils.assert_msg_equal(expected, pkt)
    assert pkt.content is not None

    if response_code == coap.Code.RES_CREATED:
        server.send(
            msgs.Lwm2mCreated.matching(pkt)(
                location=location or f"/rd/{endpoint}"))
    elif response_code is not None:
        server.send(
            msgs.Lwm2mErrorResponse.matching(pkt)(code=response_code))

    return pkt


def handle_update(server,
                  endpoint=DEFAULT_ENDPOINT,
                  *,
                  query=None,
                  content=b"",
                  timeout_s=None,
                  response_code=coap.Code.RES_CHANGED):
    expected = msgs.Lwm2mUpdate(
        path=f"/rd/{endpoint}",
        content=content,
        query=query or [])
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()
    utils.assert_msg_equal(expected, pkt)

    if response_code == coap.Code.RES_CHANGED:
        server.send(msgs.Lwm2mChanged.matching(pkt)())
    elif response_code is not None:
        server.send(
            msgs.Lwm2mErrorResponse.matching(pkt)(code=response_code))

    return pkt


def handle_send(server,
                content=ANY,
                *,
                path="/dp",
                format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                options=ANY,
                timeout_s=None,
                response_code=coap.Code.RES_CHANGED):
    expected = msgs.Lwm2mSend(
        path=path, content=content, format=format, options=options)
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()
    utils.assert_msg_equal(expected, pkt)

    if response_code == coap.Code.RES_CHANGED:
        server.send(msgs.Lwm2mChanged.matching(pkt)())
    elif response_code is not None:
        server.send(
            msgs.Lwm2mErrorResponse.matching(pkt)(code=response_code))

    return pkt


def handle_deregister(server,
                      endpoint=DEFAULT_ENDPOINT,
                      *,
                      timeout_s=None,
                      response_code=coap.Code.RES_DELETED):
    expected = msgs.Lwm2mDeregister(f"/rd/{endpoint}")
    pkt = server.recv(
        timeout_s=timeout_s) if timeout_s is not None else server.recv()
    utils.assert_msg_equal(expected, pkt)

    if response_code == coap.Code.RES_DELETED:
        server.send(msgs.Lwm2mDeleted.matching(pkt)())
    elif response_code is not None:
        server.send(
            msgs.Lwm2mErrorResponse.matching(pkt)(code=response_code))

    return pkt
