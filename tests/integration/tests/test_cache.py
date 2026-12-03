# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

from helpers import app_init, lwm2m_ops, servers
import utils
import pytest
import socket

from framework_tools.lwm2m.server import coap
from framework_tools.lwm2m.senml_cbor import CBOR, SenmlLabel
import framework_tools.lwm2m.messages as msgs

LIFETIME = 100


def _send(app, resources, content_format="senml_cbor"):
    return app.rpc.call("send", {
        "content_format": content_format,
        "resources": resources,
    })


def _record(path, data_type):
    return {"path": path, "type": data_type}


@pytest.mark.parametrize("operation", [msgs.Lwm2mChanged, msgs.Lwm2mReset])
def test_server_and_client_msg_id_collision(app_spawner, operation):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # Force a Send operation to get message ID
        assert _send(app, [_record("/1/0/1", "uint")]) == 0
        packet = lwm2m_ops.handle_send(server)

        # Anjay Lite increments the message ID by one after each client request,
        # so we know that it will use send_msg_id + 1 for the next request
        next_send_msg_id = (packet.msg_id + 1) % pow(2, 16)

        # Send a Read request to put the response into Anjay's cache
        request = msgs.Lwm2mRead(
            "/1/0/1", accept=coap.ContentFormat.TEXT_PLAIN, msg_id=next_send_msg_id)
        server.send(request)
        pkt = server.recv()

        utils.assert_msg_equal(msgs.Lwm2mContent.matching(
            request)(content=b"100"), pkt)

        # Force a Send operation to observe Anjay's behavior when it receives
        # an ACK/RST with a message ID that is already in its cache
        assert _send(app, [_record("/1/0/1", "uint")]) == 0
        packet = lwm2m_ops.handle_send(server, response_code=None)
        server.send(operation.matching(packet)())

        # Check the above assumption
        assert packet.msg_id == next_send_msg_id

        # The ACK/RST must not trigger retransmission of the cached Read response.
        # Verify the above statement by executing another Read operation.
        lwm2m_ops.read(server, "/1/0/5",
                       format=coap.ContentFormat.TEXT_PLAIN, content=b"86400")
