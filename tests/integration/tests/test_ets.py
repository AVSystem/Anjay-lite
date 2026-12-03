# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

# The tests defined here follow loosely following specification:
# https://www.openmobilealliance.org/release/LightweightM2M/ETS/OMA-ETS-LightweightM2M_INT-V1_2_1-20240312-C.pdf

import time
import pytest

from framework_tools.lwm2m.senml_cbor import CBOR, SenmlLabel
from framework_tools.lwm2m.coap.content_format import ContentFormat

from helpers import app_init, bootstrap, lwm2m_ops, servers

import utils

PSK_IDENTITY = "test-identity"
PSK_KEY = "test-key"
BOOTSTRAP_PSK_KEY = "bootstrap-test-key"
ENDPOINT = "test-endpoint"
LWM2M_VERSION = "1.1"

def _init_and_accept_register(app, server, lifetime=86400):
    app_init.init_app_with_psk_server(
        app, server, lifetime=lifetime)
    lwm2m_ops.handle_register(
        server, lifetime=lifetime, lwm2m_version=LWM2M_VERSION)


def _expect_send_lifetime(server, lifetime=86400):
    pkt = lwm2m_ops.handle_send(server)

    content = CBOR.parse(pkt.content)
    assert len(content) == 1
    assert content[0][SenmlLabel.BASE_NAME] == '/1/0/1'
    assert content[0][SenmlLabel.VALUE] == lifetime

    return pkt


def _send_lifetime(app):
    return app.rpc.call("send", {
        "content_format": "senml_cbor",
        "resources": [{"path": "/1/0/1", "type": "uint"}]
        })

@utils.app_config({'ANJ_WITH_LWM2M12': 'OFF', 'ANJ_WITH_LWM2M_CBOR': 'OFF'})
def test_int_0(app_spawner):
    bootstrap_server = servers.make_psk_server(psk_key=BOOTSTRAP_PSK_KEY)
    server = servers.make_psk_server()

    addr = servers.get_server_uri(server)

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(
            app,
            bootstrap_server,
            endpoint=ENDPOINT,
            psk_identity=PSK_IDENTITY,
            psk_key=BOOTSTRAP_PSK_KEY,
            lifetime=None,
            bootstrap_server=True)

        bootstrap.handle_request(bootstrap_server)

        payload = CBOR.serialize([
            {SenmlLabel.NAME: '/0/1/0', SenmlLabel.STRING: addr},
            {SenmlLabel.NAME: '/0/1/2', SenmlLabel.VALUE: 0},
            {SenmlLabel.NAME: '/0/1/3', SenmlLabel.OPAQUE: PSK_IDENTITY.encode()},
            {SenmlLabel.NAME: '/0/1/5', SenmlLabel.OPAQUE: PSK_KEY.encode()},
            {SenmlLabel.NAME: '/0/1/10', SenmlLabel.VALUE: 67}
        ])
        lwm2m_ops.write(
            bootstrap_server,
            '/0/1',
            payload,
            format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR)

        payload = CBOR.serialize([
            {SenmlLabel.NAME: '/1/0/0', SenmlLabel.VALUE: 67},
            {SenmlLabel.NAME: '/1/0/1', SenmlLabel.VALUE: 60},
            {SenmlLabel.NAME: '/1/0/7', SenmlLabel.STRING: 'U'},
            {SenmlLabel.NAME: '/1/0/6', SenmlLabel.BOOL: False}
        ])
        lwm2m_ops.write(
            bootstrap_server,
            '/1/0',
            payload,
            format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR)

        bootstrap.finish(bootstrap_server)

        pkt = lwm2m_ops.handle_register(
            server,
            lifetime=60,
            lwm2m_version=LWM2M_VERSION,
            response_code=None)
        assert pkt.content is not None


@utils.app_config({'ANJ_WITH_LWM2M12': 'OFF', 'ANJ_WITH_LWM2M_CBOR': 'OFF'})
def test_int_101(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(
            app, server, lifetime=86400)
        pkt = lwm2m_ops.handle_register(
            server,
            lifetime=86400,
            lwm2m_version=LWM2M_VERSION,
            response_code=None)

        assert b'</1>' in pkt.content
        assert b'</0>' not in pkt.content
        assert b'</21>' not in pkt.content


@utils.app_config({'ANJ_WITH_LWM2M12': 'OFF', 'ANJ_WITH_LWM2M_CBOR': 'OFF'})
def test_int_104(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        _init_and_accept_register(app, server, lifetime=20)

        time.sleep(5)

        lwm2m_ops.execute(server, '/1/0/8')

        lwm2m_ops.handle_update(server)

        with pytest.raises(TimeoutError):
            server.recv(timeout_s=8)


@utils.app_config({'ANJ_WITH_LWM2M12': 'OFF', 'ANJ_WITH_LWM2M_CBOR': 'OFF'})
def test_int_201(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        _init_and_accept_register(app, server)

        lwm2m_ops.read(
            server, '/3/0/0', ContentFormat.TEXT_PLAIN, b'AVSystem')
        lwm2m_ops.read(
            server,
            '/3/0/1',
            ContentFormat.TEXT_PLAIN,
            b'Anjay Lite Test App')
        lwm2m_ops.read(
            server, '/3/0/2', ContentFormat.TEXT_PLAIN, b'123456789')


@utils.app_config({'ANJ_WITH_LWM2M12': 'OFF', 'ANJ_WITH_LWM2M_CBOR': 'OFF'})
def test_int_223(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        _init_and_accept_register(app, server)

        lwm2m_ops.read(server, '/1/0')
        lwm2m_ops.read(server, '/3/0')


@utils.app_config({'ANJ_WITH_LWM2M12': 'OFF', 'ANJ_WITH_LWM2M_CBOR': 'OFF'})
def test_int_306(app_spawner):
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        _init_and_accept_register(app, server)

        assert _send_lifetime(app) == 0
        _expect_send_lifetime(server)


@utils.app_config({'ANJ_WITH_LWM2M12': 'OFF', 'ANJ_WITH_LWM2M_CBOR': 'OFF'})
def test_int_307(app_spawner):
    ANJ_SEND_ERR_NOT_ALLOWED = -8
    server = servers.make_psk_server()

    with app_spawner.spawn_app() as app:
        _init_and_accept_register(app, server)

        assert _send_lifetime(app) == 0
        _expect_send_lifetime(server)

        lwm2m_ops.write(server, '/1/0/23', b'1')
        assert _send_lifetime(app) == ANJ_SEND_ERR_NOT_ALLOWED

        lwm2m_ops.write(server, '/1/0/23', b'0')
        assert _send_lifetime(app) == 0

        _expect_send_lifetime(server)
