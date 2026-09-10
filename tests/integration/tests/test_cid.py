# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

from framework_tools.lwm2m.server import coap
from framework_tools.lwm2m.coap.server_with_proxy import *
import framework_tools.lwm2m.messages as msgs

from helpers import app_init, lwm2m_ops, servers

import utils
import pytest

PSK_IDENTITY = "test-identity"
PSK_KEY = "test-key"
ENDPOINT = "test-endpoint"
CONNECTION_ID = "something"


# At the beginning of the test, things look like this:
#
# .------.      .-----------------------.      .-----------------------.      .--------------.
# | demo | <--> | client proxy (port A) |      |                       |      | Lwm2m Server |
# '------'      '-----------------------'      '-----------------------'      '--------------'
#
# That is, there's no path from app to the actual Lwm2m Server.
#
# The path is created when one calls with server.server_proxy(). The call creates
# a "server-side" proxy socket (filling the empty box), forwarding packets from client
# proxy to a backend Lwm2m Server:
#
# .------.      .-----------------------.      .-----------------------.      .--------------.
# | demo | <--> | client proxy (port A) | <--> | server proxy (port B) | <--> | Lwm2m Server |
# '------'      '-----------------------'      '-----------------------'      '--------------'
#
# From the Lwm2m Server perspective, the communication then looks like this (note that
# it sees the client using port B, due to packets being passed-through the "server proxy"):
#
# .--------------.                                       .--------------.
# | demo (port B)|                                       | Lwm2m Server |
# '--------------'                                       '--------------'
#       |    ----------- Client Hello connection_id() -------->   |
#       |                                                         |
#       |                             ...                         |
#       |                                                         |
#       |    <---- Server Hello + connection_id("something") --   |
#       |                                                         |
#       |                             ...                         |
#       |                                                         |
#       |    <--------------- regular LwM2M stuff ------------>   |
#
# After a while, the Client's port changes for some reason. This is represented as
# another call to with server.server_proxy(), which basically creates a new
# "server proxy" socket:
#                                         note the port change -.
#                                                               v
# .------.      .-----------------------.      .-----------------------.      .--------------.
# | demo | <--> | client proxy (port A) | <--> | server proxy (port C) | <--> | Lwm2m Server |
# '------'      '-----------------------'      '-----------------------'      '--------------'
#
# In normal circumstances it'd confuse the Server, and a re-registration or at least
# re-handshake would have happened. However, with connection_id extension, the Server
# recognizes the client and no additional communication is performed.
#
# .--------------.                                       .--------------.
# | demo (port C)|                                       | Lwm2m Server |
# '--------------'                                       '--------------'
#       |  ---- Lwm2M Update + connection_id("something") ---->   |
#       |                                                         |
#       |    <---------------- 2.04 Changed -------------------   |
#
def test_dtls_connection_id(app_spawner):
    server = servers.make_psk_server(with_proxy=True)

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server)

        # Creat a "server-side" proxy socket
        with server.server_proxy():
            lwm2m_ops.handle_register(server, ENDPOINT)

            lwm2m_ops.read(server, '/1/0')

        # Receive messages from all addresses and ports in pymbedtls
        disconnect_socket(server.socket.py_socket)

        # Creat a new "server-side" proxy socket with different port
        with server.server_proxy():
            # Force demo to send Update operation to connect
            # pymbedtls socket with a new proxy port address
            app.rpc.call("send_update")

            update = server.recv()
            server.send(msgs.Lwm2mChanged.matching(update)())


def test_dtls_without_connection_id_on_server_side(app_spawner):
    server = servers.make_psk_server(with_proxy=True, connection_id='')

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server)

        # Creat a "server-side" proxy socket
        with server.server_proxy():
            lwm2m_ops.handle_register(server, ENDPOINT)

            lwm2m_ops.read(server, '/1/0')

        # Receive messages from all addresses and ports in pymbedtls
        disconnect_socket(server.socket.py_socket)

        # Nonetheless, connection_id was not used, so we should expect that the server
        # ignores Update messages messages.
        with server.server_proxy():
            app.rpc.call("send_update")

            with pytest.raises(socket.timeout):
                server.recv()


@utils.app_config(
    {
        'MBEDTLS_CFG_STR': 'MBEDTLS_SSL_DTLS_CONNECTION_ID=OFF;MBEDTLS_SSL_DTLS_CONNECTION_ID_COMPAT=OFF',
    }
)
def test_dtls_without_connection_id_on_client_side(app_spawner):
    server = servers.make_psk_server(with_proxy=True)

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server)

        # Creat a "server-side" proxy socket
        with server.server_proxy():
            lwm2m_ops.handle_register(server, ENDPOINT)

            lwm2m_ops.read(server, '/1/0')

        # Receive messages from all addresses and ports in pymbedtls
        disconnect_socket(server.socket.py_socket)

        # Nonetheless, connection_id was not used, so we should expect that the server
        # ignores Update messages messages.
        with server.server_proxy():
            app.rpc.call("send_update")

            with pytest.raises(socket.timeout):
                server.recv()


def test_dtls_with_connection_id_communication_sequence(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server, communication_retry={
            "retry_count": 2,
            "retry_timer_s": 1,
            "seq_delay_timer_s": 1,
            "seq_retry_count": 2
        })

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Disconnect socket because next register operation will come from different port
        disconnect_socket(server.socket.py_socket)

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Anjay will clean DTLS connection and do a new handshake
        utils.expect_dtls_close_notify(server)
        server.reset()

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Disconnect socket because next register operation will come from different port
        disconnect_socket(server.socket.py_socket)

        # Happy ending
        lwm2m_ops.handle_register(server)

def _dtls_client_hello_received(server):
    # Verify that Anjay send a new client hello msg,
    # Unfortunately, this check means that we have
    # to reject this message, but that’s not a problem,
    # because it will be retransmitted.
    utils.expect_and_drop_dtls_client_hello(server)

def test_dtls_without_connection_id_on_server_side_communication_sequence(app_spawner):
    server = servers.make_psk_server(connection_id='')

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server, communication_retry={
            "retry_count": 2,
            "retry_timer_s": 1,
            "seq_delay_timer_s": 1,
            "seq_retry_count": 2
        })

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Anjay will close socket and do a new handshake
        server.reset()
        _dtls_client_hello_received(server)

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Anjay will clean DTLS connection and do a new handshake
        utils.expect_dtls_close_notify(server)
        server.reset()

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Anjay will close socket and do a new handshake
        server.reset()
        _dtls_client_hello_received(server)

        # Happy ending
        lwm2m_ops.handle_register(server)


@utils.app_config(
    {
        'MBEDTLS_CFG_STR': 'MBEDTLS_SSL_DTLS_CONNECTION_ID=OFF;MBEDTLS_SSL_DTLS_CONNECTION_ID_COMPAT=OFF',
    }
)
def test_dtls_without_connection_id_on_client_side_communication_sequence(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server, communication_retry={
            "retry_count": 2,
            "retry_timer_s": 1,
            "seq_delay_timer_s": 1,
            "seq_retry_count": 2
        })

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Anjay will close socket and do a new handshake
        server.reset()
        _dtls_client_hello_received(server)

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Anjay will clean DTLS connection and do a new handshake
        utils.expect_dtls_close_notify(server)
        server.reset()

        lwm2m_ops.handle_register(server, response_code=coap.Code.RES_BAD_REQUEST)

        # Anjay will close socket and do a new handshake
        server.reset()
        _dtls_client_hello_received(server)

        # Happy ending
        lwm2m_ops.handle_register(server)


def test_dtls_with_connection_id_suspend(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server)

        lwm2m_ops.handle_register(server, ENDPOINT)

        assert app.rpc.call("disable_server", 1) == 0
        lwm2m_ops.handle_deregister(server)

        # Disconnect socket because next register operation will come from different port
        disconnect_socket(server.socket.py_socket)
        lwm2m_ops.handle_register(server, ENDPOINT)

        lwm2m_ops.read(server, '/1/0')


def test_dtls_without_connection_id_on_server_side_suspend(app_spawner):
    server = servers.make_psk_server(connection_id='')

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server)

        lwm2m_ops.handle_register(server, ENDPOINT)

        assert app.rpc.call("disable_server", 1) == 0
        lwm2m_ops.handle_deregister(server)

        # Anjay will close socket and do a new handshake
        server.reset()
        _dtls_client_hello_received(server)

        lwm2m_ops.handle_register(server, ENDPOINT)

        lwm2m_ops.read(server, '/1/0')


@utils.app_config(
    {
        'MBEDTLS_CFG_STR': 'MBEDTLS_SSL_DTLS_CONNECTION_ID=OFF;MBEDTLS_SSL_DTLS_CONNECTION_ID_COMPAT=OFF',
    }
)
def test_dtls_without_connection_id_on_client_side_suspend(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server)

        lwm2m_ops.handle_register(server, ENDPOINT)

        assert app.rpc.call("disable_server", 1) == 0
        lwm2m_ops.handle_deregister(server)

        # Anjay will close socket and do a new handshake
        server.reset()
        _dtls_client_hello_received(server)

        lwm2m_ops.handle_register(server, ENDPOINT)

        lwm2m_ops.read(server, '/1/0')
