# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

import time

from helpers import app_init, bootstrap, certs, lwm2m_ops, servers

from framework_tools.lwm2m.server import coap
from framework_tools.lwm2m.coap.content_format import ContentFormat
from framework_tools.lwm2m.senml_cbor import CBOR, SenmlLabel
import framework_tools.lwm2m.messages as msgs

import utils


ENDPOINT = "test-endpoint"
PSK_IDENTITY_BS = "bs-test-psk-identity"
PSK_KEY_BS = "bs-test-psk-key"
PSK_IDENTITY = "test-psk-identity"
PSK_KEY = "test-psk-key"
LIFETIME = 100
REGULAR_SSID = 1

SECURITY_MODE_NOSEC = 3
SECURITY_MODE_CERTIFICATE = 2
SECURITY_MODE_PSK = 0


def _init_app_with_bootstrap_nosec_server(app,
                                          bootstrap_server,
                                          endpoint=ENDPOINT,
                                          bootstrap_config=None,
                                          udp_tx_params=None):
    app_init.init_app_with_nosec_server(
        app,
        bootstrap_server,
        endpoint=endpoint,
        bootstrap_server=True,
        bootstrap_config=bootstrap_config,
        udp_tx_params=udp_tx_params)


def _send_bootstrap_write_and_expect_changed(server, path, payload):
    return lwm2m_ops.write(
        server,
        path,
        payload,
        format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR)


def _send_bootstrap_write_and_expect_bad_request(server, path, payload):
    return lwm2m_ops.write(
        server,
        path,
        payload,
        format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
        error_code=coap.Code.RES_BAD_REQUEST)


def _provision_regular_nosec_server_via_bootstrap(bootstrap_server,
                                                  regular_server,
                                                  security_iid=1,
                                                  server_iid=0,
                                                  ssid=REGULAR_SSID,
                                                  lifetime=LIFETIME):
    security_payload = CBOR.serialize([
        {SenmlLabel.NAME: f"/0/{security_iid}/0",
         SenmlLabel.STRING: servers.get_server_uri(regular_server)},
        {SenmlLabel.NAME: f"/0/{security_iid}/1", SenmlLabel.BOOL: False},
        {SenmlLabel.NAME: f"/0/{security_iid}/2", SenmlLabel.VALUE: SECURITY_MODE_NOSEC},
        {SenmlLabel.NAME: f"/0/{security_iid}/10", SenmlLabel.VALUE: ssid}
    ])
    _send_bootstrap_write_and_expect_changed(
        bootstrap_server, f"/0/{security_iid}", security_payload)

    server_payload = CBOR.serialize([
        {SenmlLabel.NAME: f"/1/{server_iid}/0", SenmlLabel.VALUE: ssid},
        {SenmlLabel.NAME: f"/1/{server_iid}/1", SenmlLabel.VALUE: lifetime},
        {SenmlLabel.NAME: f"/1/{server_iid}/6", SenmlLabel.BOOL: False},
        {SenmlLabel.NAME: f"/1/{server_iid}/7", SenmlLabel.STRING: "U"}
    ])
    _send_bootstrap_write_and_expect_changed(
        bootstrap_server, f"/1/{server_iid}", server_payload)


def _provision_bootstrap_nosec_server_via_bootstrap(bootstrap_server,
                                                    new_bootstrap_server,
                                                    security_iid=0):
    security_payload = CBOR.serialize([
        {SenmlLabel.NAME: f"/0/{security_iid}/0",
         SenmlLabel.STRING: servers.get_server_uri(new_bootstrap_server)},
        {SenmlLabel.NAME: f"/0/{security_iid}/1", SenmlLabel.BOOL: True},
        {SenmlLabel.NAME: f"/0/{security_iid}/2", SenmlLabel.VALUE: SECURITY_MODE_NOSEC}
    ])
    _send_bootstrap_write_and_expect_changed(
        bootstrap_server, f"/0/{security_iid}", security_payload)


def _send_confirmable_separate_response(server, request, response):
    server.send(msgs.Lwm2mEmpty.matching(request)())

    response.type = coap.Type.CONFIRMABLE
    response.msg_id = (request.msg_id + 1) % (2 ** 16)
    server.send(response)

    utils.assert_msg_equal(
        msgs.Lwm2mEmpty.matching(response)(), server.recv())


def _trigger_bootstrap_request(server):
    return lwm2m_ops.execute(server, "/1/0/9")


def _complete_bootstrap_and_register_to_nosec_server(bootstrap_server, regular_server):
    _provision_regular_nosec_server_via_bootstrap(
        bootstrap_server, regular_server)
    bootstrap.finish(bootstrap_server)
    lwm2m_ops.handle_register(regular_server)


def test_bootstrap_nosec_with_nosec_registration(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)

        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server, regular_server)


def test_bootstrap_and_registration_with_confirmable_separate_responses(
        app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)

        bootstrap_request = bootstrap.handle_request(
            bootstrap_server, response_code=None)
        _send_confirmable_separate_response(
            bootstrap_server,
            bootstrap_request,
            msgs.Lwm2mChanged.matching(bootstrap_request)())

        _provision_regular_nosec_server_via_bootstrap(
            bootstrap_server, regular_server)
        bootstrap.finish(bootstrap_server)

        register = lwm2m_ops.handle_register(regular_server, response_code=None)
        _send_confirmable_separate_response(
            regular_server,
            register,
            msgs.Lwm2mCreated.matching(register)(
                location=f"/rd/{ENDPOINT}"))


def test_bootstrap_and_registration_recover_from_temporary_packet_loss(
        app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app,
            bootstrap_server,
            udp_tx_params={
                "ack_timeout_s": 1,
                "ack_random_factor": 1.01,
                "max_retransmit": 2,
            })

        first_bootstrap_request = bootstrap.handle_request(
            bootstrap_server, response_code=None)
        bootstrap_retransmission = bootstrap_server.recv(timeout_s=2)
        utils.assert_msg_equal(
            first_bootstrap_request, bootstrap_retransmission)
        bootstrap_server.send(
            msgs.Lwm2mChanged.matching(bootstrap_retransmission)())

        _provision_regular_nosec_server_via_bootstrap(
            bootstrap_server, regular_server)
        bootstrap.finish(bootstrap_server)

        first_register = lwm2m_ops.handle_register(
            regular_server, response_code=None)
        register_retransmission = regular_server.recv(timeout_s=2)
        utils.assert_msg_equal(first_register, register_retransmission)
        regular_server.send(
            msgs.Lwm2mCreated.matching(register_retransmission)(
                location=f"/rd/{ENDPOINT}"))


def _send_bootstrap_write_text_and_expect_changed(server, path, content):
    return lwm2m_ops.write(server, path, content)


def test_bootstrap_with_failed_write_that_does_not_abort_whole_operation(
        app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)

        bootstrap.handle_request(bootstrap_server)

        # A malformed Bootstrap Write shall fail, but it must not abort the
        # whole Bootstrap transaction. Valid Writes and Bootstrap Finish that
        # follow shall still succeed.
        _send_bootstrap_write_and_expect_bad_request(
            bootstrap_server, "/1/0", b"not-a-valid-senml-cbor-payload")

        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server, regular_server)


def test_bootstrap_without_finish_times_out_and_failure(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app,
            bootstrap_server,
            bootstrap_config={
                "retry_count": 0,
                "retry_timeout_s": 2,
                "bootstrap_timeout_s": 2
            })

        bootstrap.handle_request(bootstrap_server)
        _provision_regular_nosec_server_via_bootstrap(
            bootstrap_server, regular_server)

        # Do not send Bootstrap Finish. The client shall abort this Bootstrap
        # attempt after bootstrap_timeout_s and goes to failure state.
        time.sleep(3)
        assert app.rpc.call("get_conn_status") == utils.ConnStatus.FAILURE


def test_bootstrap_without_finish_times_out_and_retry_succeeds(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app,
            bootstrap_server,
            bootstrap_config={
                "retry_count": 1,
                "retry_timeout_s": 2,
                "bootstrap_timeout_s": 2
            })

        bootstrap.handle_request(bootstrap_server)
        _provision_regular_nosec_server_via_bootstrap(
            bootstrap_server, regular_server)

        # Do not send Bootstrap Finish. The client shall abort this Bootstrap
        # attempt after bootstrap_timeout and then retry:
        #  - after 2 seconds (bootstrap_timeout_s) connection is closed
        #  - after 2 more seconds (retry_timeout_s) the client retries the Bootstrap
        time.sleep(3)
        bootstrap_server.reset()
        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server, regular_server)


def test_bootstrap_aborted_by_disable_server_and_resume_succeeds(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app,
            bootstrap_server,
            bootstrap_config={
                "retry_count": 1,
                "retry_timeout_s": 1
            })

        bootstrap.handle_request(bootstrap_server)
        _provision_regular_nosec_server_via_bootstrap(
            bootstrap_server, regular_server)

        # Call anj_core_disable_server(). Calling it during
        # Bootstrap aborts the ongoing operation. After the disable timeout
        # expires, the client shall resume and Bootstrap shall succeed.
        assert app.rpc.call("disable_server", 2) == 0

        time.sleep(1)
        bootstrap_server.reset()
        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server, regular_server)


def test_bootstrap_do_nothing_check_bootstrap_finish(
        app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app,
            bootstrap_server,
            bootstrap_config={
                "retry_count": 1,
                "retry_timeout_s": 2,
                "bootstrap_timeout_s": 2
            })

        bootstrap.handle_request(bootstrap_server)
        bootstrap.finish(
            bootstrap_server,
            error_code=coap.Code.RES_NOT_ACCEPTABLE)

        time.sleep(1)
        bootstrap_server.reset()
        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server, regular_server)


def test_bootstrap_modifies_own_instance_and_next_bootstrap_uses_new_server(
        app_spawner):
    bootstrap_server_1 = servers.make_nosec_server()
    bootstrap_server_2 = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server_1)

        bootstrap.handle_request(bootstrap_server_1)
        _provision_bootstrap_nosec_server_via_bootstrap(
            bootstrap_server_1, bootstrap_server_2)
        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server_1, regular_server)

        _trigger_bootstrap_request(regular_server)
        lwm2m_ops.handle_deregister(regular_server)
        regular_server.reset()

        # The previous Bootstrap operation changed the Bootstrap Server
        # instance URI. The next Bootstrap attempt shall go to the new server.
        bootstrap.handle_request(bootstrap_server_2)
        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server_2, regular_server)


def test_bootstrap_overwrites_only_bootstrap_server_uri_then_finish_fails_and_retry_succeeds(
        app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app,
            bootstrap_server,
            bootstrap_config={
                "retry_count": 1,
                "retry_timeout_s": 2,
                "bootstrap_timeout_s": 2
            })
        bootstrap.handle_request(bootstrap_server)
        _send_bootstrap_write_text_and_expect_changed(
            bootstrap_server, "/0/0/0", servers.get_server_uri(regular_server).encode())
        bootstrap.finish(
            bootstrap_server,
            error_code=coap.Code.RES_NOT_ACCEPTABLE)

        time.sleep(1)
        bootstrap_server.reset()
        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server, regular_server)


def test_bootstrap_timeout_rolls_back_dm_to_previous_successful_bootstrap_state(
        app_spawner):
    bootstrap_server = servers.make_nosec_server()
    management_server_a = servers.make_nosec_server()
    management_server_b = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app,
            bootstrap_server,
            bootstrap_config={
                "retry_count": 1,
                "retry_timeout_s": 2,
                "bootstrap_timeout_s": 2
            })

        # First Bootstrap succeeds and provisions Management Server A.
        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(
            bootstrap_server,
            management_server_a)

        # Prepare the Bootstrap Server before triggering Bootstrap.
        bootstrap_server.reset()

        # Trigger the second Bootstrap from Management Server A.
        _trigger_bootstrap_request(management_server_a)
        lwm2m_ops.handle_deregister(management_server_a)
        management_server_a.reset()

        bootstrap.handle_request(bootstrap_server)

        # The second Bootstrap modifies the Data Model:
        # - regular Security Object instance now points to Management Server B,
        # - Server Object instance for Management Server A is deleted.
        #
        # Bootstrap Finish is intentionally not sent. The Bootstrap timeout
        # shall roll back both changes.
        _send_bootstrap_write_text_and_expect_changed(
            bootstrap_server,
            "/0/1/0",
            servers.get_server_uri(management_server_b).encode())

        lwm2m_ops.delete(bootstrap_server, "/1/0")

        # Wait for Bootstrap timeout and retry scheduling. The exact retry
        # timing is handled by the blocking Bootstrap-Request receive below.
        time.sleep(3)
        bootstrap_server.reset()

        # The retried Bootstrap succeeds without writing anything. This is valid
        # only if the previous timed-out Bootstrap attempt was rolled back and
        # Management Server A is still present in the Data Model.
        bootstrap.handle_request(bootstrap_server)
        bootstrap.finish(bootstrap_server)

        # The client shall register to Management Server A, not B.
        lwm2m_ops.handle_register(management_server_a)


#################### Certificate Bootstrap with external storage ##############

def _init_app_with_bootstrap_cert_server(app,
                                         bootstrap_server,
                                         bootstrap_credentials,
                                         endpoint=ENDPOINT,
                                         bootstrap_config=None,
                                         udp_tx_params=None):
    app_init.init_app_with_cert_server(
        app,
        bootstrap_server,
        bootstrap_credentials,
        endpoint=endpoint,
        lifetime=None,
        bootstrap_server=True,
        bootstrap_config=bootstrap_config,
        udp_tx_params=udp_tx_params)


def _make_regular_cert_credentials_for_bootstrap(certificate_environment):
    regular_credentials = certs.generate_certificate_credentials(
        certificate_environment,
        directory_name="regular",
        endpoint=ENDPOINT)

    # Bootstrap writes Security Object credential resources as opaque bytes.
    # Use DER here to keep the payload compact and avoid PEM-specific handling
    # in the data model write path.
    return certs.convert_credentials_to_der(
        certificate_environment,
        regular_credentials)


def _provision_regular_cert_server_via_bootstrap(bootstrap_server,
                                                 regular_server,
                                                 regular_credentials,
                                                 security_iid=1,
                                                 server_iid=0,
                                                 ssid=REGULAR_SSID,
                                                 lifetime=LIFETIME):
    security_payload = CBOR.serialize([
        {SenmlLabel.NAME: f"/0/{security_iid}/0",
         SenmlLabel.STRING: servers.get_server_uri(regular_server)},
        {SenmlLabel.NAME: f"/0/{security_iid}/1", SenmlLabel.BOOL: False},
        {SenmlLabel.NAME: f"/0/{security_iid}/2",
         SenmlLabel.VALUE: SECURITY_MODE_CERTIFICATE},
        {SenmlLabel.NAME: f"/0/{security_iid}/3",
         SenmlLabel.OPAQUE:
             regular_credentials.anjay_client_cert.read_bytes()},
        {SenmlLabel.NAME: f"/0/{security_iid}/4",
         SenmlLabel.OPAQUE:
             regular_credentials.anjay_server_public_key.read_bytes()},
        {SenmlLabel.NAME: f"/0/{security_iid}/5",
         SenmlLabel.OPAQUE:
             regular_credentials.anjay_client_private_key.read_bytes()},
        {SenmlLabel.NAME: f"/0/{security_iid}/10", SenmlLabel.VALUE: ssid}
    ])
    _send_bootstrap_write_and_expect_changed(
        bootstrap_server, f"/0/{security_iid}", security_payload)

    server_payload = CBOR.serialize([
        {SenmlLabel.NAME: f"/1/{server_iid}/0", SenmlLabel.VALUE: ssid},
        {SenmlLabel.NAME: f"/1/{server_iid}/1", SenmlLabel.VALUE: lifetime},
        {SenmlLabel.NAME: f"/1/{server_iid}/6", SenmlLabel.BOOL: False},
        {SenmlLabel.NAME: f"/1/{server_iid}/7", SenmlLabel.STRING: "U"}
    ])
    _send_bootstrap_write_and_expect_changed(
        bootstrap_server, f"/1/{server_iid}", server_payload)


def _complete_bootstrap_to_cert_server(bootstrap_server,
                                       regular_server,
                                       regular_credentials):
    _provision_regular_cert_server_via_bootstrap(
        bootstrap_server,
        regular_server,
        regular_credentials)
    bootstrap.finish(
        bootstrap_server, expect_dtls_close_notify=True)
    lwm2m_ops.handle_register(regular_server)


@utils.app_config({
    "ANJ_WITH_EXTERNAL_CRYPTO_STORAGE": "ON",
    "ANJ_WITH_CRYPTO_STORAGE_DEFAULT": "OFF"
})
def test_bootstrap_certificates_with_certificates_external_crypto_storage(
        app_spawner,
        certificate_environment):
    bootstrap_credentials = certs.generate_certificate_credentials(
        certificate_environment,
        directory_name="bootstrap",
        endpoint=ENDPOINT)
    regular_credentials = _make_regular_cert_credentials_for_bootstrap(
        certificate_environment)

    bootstrap_server = servers.make_cert_server(bootstrap_credentials)
    regular_server = servers.make_cert_server(regular_credentials)

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_cert_server(
            app,
            bootstrap_server,
            bootstrap_credentials)

        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_to_cert_server(
            bootstrap_server,
            regular_server,
            regular_credentials)


@utils.app_config({
    "ANJ_WITH_EXTERNAL_CRYPTO_STORAGE": "ON",
    "ANJ_WITH_CRYPTO_STORAGE_DEFAULT": "OFF"
})
def test_bootstrap_certificates_external_crypto_storage_timeout_then_retry_succeeds(
        app_spawner,
        certificate_environment):
    bootstrap_credentials = certs.generate_certificate_credentials(
        certificate_environment,
        directory_name="bootstrap",
        endpoint=ENDPOINT)
    regular_credentials = _make_regular_cert_credentials_for_bootstrap(
        certificate_environment)

    bootstrap_server = servers.make_cert_server(bootstrap_credentials)
    regular_server = servers.make_cert_server(regular_credentials)

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_cert_server(
            app,
            bootstrap_server,
            bootstrap_credentials,
            bootstrap_config={
                "retry_count": 1,
                "retry_timeout_s": 2,
                "bootstrap_timeout_s": 2
            })

        bootstrap.handle_request(bootstrap_server)
        _provision_regular_cert_server_via_bootstrap(
            bootstrap_server,
            regular_server,
            regular_credentials)

        # Do not send Bootstrap Finish. The client shall abort the ongoing
        # Bootstrap transaction, close the DTLS connection and retry from the
        # previous Bootstrap Server configuration.
        time.sleep(3)
        utils.expect_dtls_close_notify(bootstrap_server)
        bootstrap_server.reset()

        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_to_cert_server(
            bootstrap_server,
            regular_server,
            regular_credentials)


@utils.app_config({
    "ANJ_WITH_EXTERNAL_CRYPTO_STORAGE": "ON",
    "ANJ_WITH_CRYPTO_STORAGE_DEFAULT": "OFF"
})
def test_bootstrap_certificates_external_crypto_storage_delete_security_and_server_timeout_restores_instances(
        app_spawner,
        certificate_environment):
    bootstrap_credentials = certs.generate_certificate_credentials(
        certificate_environment,
        directory_name="bootstrap",
        endpoint=ENDPOINT)
    regular_credentials = _make_regular_cert_credentials_for_bootstrap(
        certificate_environment)

    bootstrap_server = servers.make_cert_server(bootstrap_credentials)
    regular_server = servers.make_cert_server(regular_credentials)

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_cert_server(
            app,
            bootstrap_server,
            bootstrap_credentials,
            bootstrap_config={
                "retry_count": 0,
                "retry_timeout_s": 2,
                "bootstrap_timeout_s": 2
            })

        # First Bootstrap succeeds and provisions a regular certificate-based
        # LwM2M Server. Credentials are offloaded to external storage after
        # successful Bootstrap Finish.
        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_to_cert_server(
            bootstrap_server,
            regular_server,
            regular_credentials)

        # Prepare the Bootstrap Server before triggering Bootstrap.
        bootstrap_server.reset()

        # Trigger Bootstrap from the regular server.
        _trigger_bootstrap_request(regular_server)
        lwm2m_ops.handle_deregister(regular_server)
        utils.expect_dtls_close_notify(regular_server)
        regular_server.reset()

        bootstrap.handle_request(bootstrap_server)

        # Delete Security and Server Objects, but do not finish Bootstrap.
        # After timeout, the Bootstrap transaction shall be rolled back, so the
        # previously committed Security and Server Object instances remain
        # usable and the client can register again.
        lwm2m_ops.delete(bootstrap_server, "/0")
        lwm2m_ops.delete(bootstrap_server, "/1")

        time.sleep(3)
        utils.expect_dtls_close_notify(bootstrap_server)

        # anjay goes to Failure state
        assert app.rpc.call("get_conn_status") == utils.ConnStatus.FAILURE
        # restart the client to trigger a new registration attempt
        assert app.rpc.call("restart_client") == 0

        # Server and Security Object instances should hold the previous
        # values, so the client can register again without bootstrap.
        lwm2m_ops.handle_register(regular_server, timeout_s=6)


#################### Bootstrap with persistence ##############

def _init_app_with_bootstrap_psk_server(app,
                                          bootstrap_server,
                                          endpoint=ENDPOINT,
                                          bootstrap_config=None,
                                          udp_tx_params=None):
    config = {
        "endpoint": endpoint,
        "servers": [{
            "uri": servers.get_server_uri(bootstrap_server),
            "security": {
                "kind": "psk",
                "psk_identity": PSK_IDENTITY_BS,
                "psk_key": PSK_KEY_BS
            },
            "bootstrap": True
        }]
    }
    if bootstrap_config is not None:
        config["bootstrap_config"] = bootstrap_config
    if udp_tx_params is not None:
        config["udp_tx_params"] = udp_tx_params

    assert app.rpc.call("init", config) == 0

def _provision_regular_psk_server_via_bootstrap(bootstrap_server,
                                                  regular_server,
                                                  security_iid=1,
                                                  server_iid=0,
                                                  ssid=REGULAR_SSID,
                                                  lifetime=LIFETIME):
    security_payload = CBOR.serialize([
        {SenmlLabel.NAME: f"/0/{security_iid}/0",
         SenmlLabel.STRING: servers.get_server_uri(regular_server)},
        {SenmlLabel.NAME: f"/0/{security_iid}/1", SenmlLabel.BOOL: False},
        {SenmlLabel.NAME: f"/0/{security_iid}/2", SenmlLabel.VALUE: SECURITY_MODE_PSK},
        {SenmlLabel.NAME: f"/0/{security_iid}/3", SenmlLabel.OPAQUE: PSK_IDENTITY.encode()},
        {SenmlLabel.NAME: f"/0/{security_iid}/5", SenmlLabel.OPAQUE: PSK_KEY.encode()},
        {SenmlLabel.NAME: f"/0/{security_iid}/10", SenmlLabel.VALUE: ssid}
    ])
    _send_bootstrap_write_and_expect_changed(
        bootstrap_server, f"/0/{security_iid}", security_payload)

    server_payload = CBOR.serialize([
        {SenmlLabel.NAME: f"/1/{server_iid}/0", SenmlLabel.VALUE: ssid},
        {SenmlLabel.NAME: f"/1/{server_iid}/1", SenmlLabel.VALUE: lifetime},
        {SenmlLabel.NAME: f"/1/{server_iid}/6", SenmlLabel.BOOL: False},
        {SenmlLabel.NAME: f"/1/{server_iid}/7", SenmlLabel.STRING: "U"}
    ])
    _send_bootstrap_write_and_expect_changed(
        bootstrap_server, f"/1/{server_iid}", server_payload)


def _complete_bootstrap_and_register_to_psk_server(bootstrap_server, regular_server):
    _provision_regular_psk_server_via_bootstrap(
        bootstrap_server, regular_server)
    bootstrap.finish(bootstrap_server)
    lwm2m_ops.handle_register(regular_server)

def _handle_blockwise_register(server,
                               endpoint=ENDPOINT,
                               lifetime=LIFETIME,
                               queue_mode=False):
    queue_mode_query = "&Q" if queue_mode else ""
    path = (f"/rd?ep={endpoint}&lt={lifetime}&lwm2m=1.2&b=U"
            f"{queue_mode_query}")
    payload = bytearray()
    expected_seq_num = 0

    while True:
        pkt = server.recv()
        block1_options = pkt.get_options(coap.Option.BLOCK1)
        assert len(block1_options) == 1
        block1 = block1_options[0]
        assert block1.seq_num() == expected_seq_num
        utils.assert_msg_equal(
            msgs.Lwm2mRegister(path, options=[block1]), pkt)
        payload.extend(pkt.content)

        if block1.has_more():
            server.send(
                msgs.Lwm2mContinue.matching(pkt)(options=[block1]))
            expected_seq_num += 1
        else:
            server.send(
                msgs.Lwm2mCreated.matching(pkt)(
                    location=f"/rd/{endpoint}"))
            break

    assert expected_seq_num > 0
    return bytes(payload)

def _complete_bootstrap_and_register_to_psk_server_blockwise(bootstrap_server, regular_server):
    _provision_regular_psk_server_via_bootstrap(
        bootstrap_server, regular_server)
    bootstrap.finish(bootstrap_server)
    _handle_blockwise_register(regular_server)

@utils.app_config([
    {"ANJ_WITH_PERSISTENCE": "ON", "ANJ_WITH_EXTERNAL_CRYPTO_STORAGE": "OFF"},
    {"ANJ_WITH_PERSISTENCE": "ON", "ANJ_WITH_EXTERNAL_CRYPTO_STORAGE": "ON"}
]
)
def test_bootstrap_nosec_with_nosec_registration_persistence(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)

        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(bootstrap_server, regular_server)

    regular_server.reset()

    with app_spawner.spawn_app() as app:
        app.rpc.call("init_persistence", ENDPOINT)
        lwm2m_ops.handle_register(regular_server)

@utils.app_config({"ANJ_WITH_PERSISTENCE": "ON"})
def test_bootstrap_sec_with_sec_registration_persistence(app_spawner):
    bootstrap_server = servers.make_psk_server(PSK_IDENTITY_BS, PSK_KEY_BS)
    regular_server = servers.make_psk_server(PSK_IDENTITY, PSK_KEY)

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_psk_server(app, bootstrap_server)

        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_psk_server(bootstrap_server, regular_server)

    regular_server.reset()

    with app_spawner.spawn_app() as app:
        app.rpc.call("init_persistence", ENDPOINT)
        lwm2m_ops.handle_register(regular_server)

@utils.app_config({"ANJ_WITH_PERSISTENCE": "ON", "ANJ_OUT_PAYLOAD_BUFFER_SIZE": 16})
def test_bootstrap_sec_with_sec_registration_persistence_blockwise(app_spawner):
    bootstrap_server = servers.make_psk_server(PSK_IDENTITY_BS, PSK_KEY_BS)
    regular_server = servers.make_psk_server(PSK_IDENTITY, PSK_KEY)

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_psk_server(app, bootstrap_server)

        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_psk_server_blockwise(bootstrap_server, regular_server)

    regular_server.reset()

    with app_spawner.spawn_app() as app:
        app.rpc.call("init_persistence", ENDPOINT)
        _handle_blockwise_register(regular_server)


@utils.app_config({"ANJ_OUT_PAYLOAD_BUFFER_SIZE": 16})
def test_bootstrap_with_blockwise_registration(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)

        bootstrap.handle_request(bootstrap_server)
        _provision_regular_nosec_server_via_bootstrap(
            bootstrap_server, regular_server)
        bootstrap.finish(bootstrap_server)

        payload = _handle_blockwise_register(regular_server)
        assert payload == (
            b"</1>;ver=1.2,</1/0>,"
            b"</3>;ver=1.0,</3/0>,"
            b"</5>;ver=1.0,</5/0>,"
            b"</1234>;ver=1.1,</1234/0>,</1234/1>,</1234/2>"
        )

#################### Bootstrap Write with Object Path ####################

# Helper function to generate the payload for writing to the test object.
def _test_object_write_payload(instances):
    entries = []
    for iid, (value, text) in instances.items():
        entries.append({SenmlLabel.NAME: f"/1234/{iid}/2/0",
                        SenmlLabel.VALUE: value})
        if text is not None:
            entries.append({SenmlLabel.NAME: f"/1234/{iid}/4",
                            SenmlLabel.STRING: text})
    return CBOR.serialize(entries)


# Send all Object Instances in a single object-level Bootstrap Write request.
def _write_test_object_instances(bootstrap_server, instances):
    _send_bootstrap_write_and_expect_changed(
        bootstrap_server, "/1234", _test_object_write_payload(instances))

# Helper function to assert the state of the test object on the server.
# It reads the whole object and verifies that its state matches the expected instances.
def _assert_test_object_state(server, instances):
    labels = ("first", "second", "third", "fourth", "fifth", "sixth")
    entries = []
    for iid, (value, text) in sorted(instances.items()):
        entries.extend([
            {SenmlLabel.NAME: f"/{iid}/0", SenmlLabel.VALUE: float(iid)},
            {SenmlLabel.NAME: f"/{iid}/1",
             SenmlLabel.STRING: labels[iid] if iid < len(labels) else ""}
        ])
        # A scalar describes RIID 0; a mapping describes all Resource Instances.
        resource_instances = value if isinstance(value, dict) else {0: value}
        entries.extend(
            {SenmlLabel.NAME: f"/{iid}/2/{riid}", SenmlLabel.VALUE: ri_value}
            for riid, ri_value in sorted(resource_instances.items()))
        entries.append(
            {SenmlLabel.NAME: f"/{iid}/4", SenmlLabel.STRING: text})
    entries[0] = {SenmlLabel.BASE_NAME: "/1234", **entries[0]}
    # Reading the whole object also detects unexpected surviving instances.
    lwm2m_ops.read(server, "/1234",
                   format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                   content=CBOR.serialize(entries))

# Test that a single Bootstrap Write updates an existing instance without
# resetting omitted resources, creates a new one, and preserves other instances.
def test_bootstrap_write_object_updates_and_creates_instances(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)
        bootstrap.handle_request(bootstrap_server)

        _send_bootstrap_write_text_and_expect_changed(
            bootstrap_server, "/1234/0/4", b"old")
        # Update IID 0 and create IID 3; IID 0's omitted string is preserved.
        _send_bootstrap_write_and_expect_changed(
            bootstrap_server, "/1234",
            _test_object_write_payload({0: (42, None), 3: (84, "new")}))

        _complete_bootstrap_and_register_to_nosec_server(
            bootstrap_server, regular_server)
        _assert_test_object_state(
            regular_server,
            {0: (42, "old"), 1: (0, ""), 2: (0, ""), 3: (84, "new")})

# Test that one object-level Bootstrap Write creates two instances in descending
# IID order, preserving the existing instances.
def test_bootstrap_write_object_creates_two_instances(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()
    instances = {5: (84, "beta"), 3: (42, "alpha")}

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)
        bootstrap.handle_request(bootstrap_server)

        _write_test_object_instances(bootstrap_server, instances)
        _complete_bootstrap_and_register_to_nosec_server(
            bootstrap_server, regular_server)
        _assert_test_object_state(
            regular_server, {0: (0, ""), 1: (0, ""), 2: (0, ""), **instances})

# Test that a Bootstrap Write fails when all object slots are occupied and can
# succeed after the object is deleted.
def test_bootstrap_write_object_no_space_then_retry(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()
    expected = {3: (42, "alpha"), 5: (84, "beta")}

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)
        bootstrap.handle_request(bootstrap_server)

        # Fill all six slots in a single request, updating existing instances
        # and creating the missing ones.
        _write_test_object_instances(
            bootstrap_server,
            {iid: (100 + iid, None) for iid in range(6)})

        # The seventh creation must fail.
        lwm2m_ops.write(
            bootstrap_server, "/1234",
            _test_object_write_payload({6: (106, None)}),
            format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            error_code=coap.Code.RES_INTERNAL_SERVER_ERROR)

        # The successful Write remains part of the Bootstrap transaction.
        # Remove its instances explicitly before retrying with the intended state.
        lwm2m_ops.delete(bootstrap_server, "/1234")
        _write_test_object_instances(bootstrap_server, expected)
        _complete_bootstrap_and_register_to_nosec_server(
            bootstrap_server, regular_server)
        _assert_test_object_state(regular_server, expected)

# Test that a single Bootstrap Write exceeding capacity is rolled back when
# Bootstrap times out.
def test_bootstrap_write_object_no_space_timeout_rolls_back(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()
    original = {0: (0, ""), 1: (0, ""), 2: (0, "")}

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app, bootstrap_server,
            bootstrap_config={"retry_count": 1,
                              "retry_timeout_s": 2,
                              "bootstrap_timeout_s": 2})
        bootstrap.handle_request(bootstrap_server)

        # Write all seven instances in one request, exceeding capacity at IID 6.
        lwm2m_ops.write(
            bootstrap_server, "/1234",
            _test_object_write_payload(
                {iid: (100 + iid, None) for iid in range(7)}),
            format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            error_code=coap.Code.RES_INTERNAL_SERVER_ERROR)

        # A failed Write does not end the Bootstrap transaction. Let the session
        # time out so transaction_end restores the state from transaction_begin.
        time.sleep(3)
        bootstrap_server.reset()
        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(
            bootstrap_server, regular_server)
        # Check both restored values and the absence of newly created instances.
        _assert_test_object_state(regular_server, original)

# Test that writing to multiple resource instances via bootstrap write with
# resource path provided, preserves omitted Resource Instances.
def test_bootstrap_write_multiple_resource_preserves_instances(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)
        bootstrap.handle_request(bootstrap_server)
        _send_bootstrap_write_and_expect_changed(
            bootstrap_server, "/1234/0/2", CBOR.serialize([
                {SenmlLabel.NAME: "/1234/0/2/0", SenmlLabel.VALUE: 11},
                {SenmlLabel.NAME: "/1234/0/2/7", SenmlLabel.VALUE: 22}
            ]))
        _send_bootstrap_write_and_expect_changed(
            bootstrap_server, "/1234/0/2", CBOR.serialize([
                {SenmlLabel.NAME: "/1234/0/2/0", SenmlLabel.VALUE: 44}
            ]))

        _complete_bootstrap_and_register_to_nosec_server(
            bootstrap_server, regular_server)
        _assert_test_object_state(
            regular_server, {0: ({0: 44, 7: 22}, ""), 1: (0, ""), 2: (0, "")})

# Test that a timed-out Bootstrap session rolls back updates and creations
# from a single object-level Bootstrap Write request.
def test_bootstrap_write_object_timeout_rolls_back(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()
    original = {0: (11, "old0"), 1: (22, "old1"), 2: (33, "old2")}

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(
            app, bootstrap_server,
            bootstrap_config={"retry_count": 1,
                              "retry_timeout_s": 2,
                              "bootstrap_timeout_s": 2})
        bootstrap.handle_request(bootstrap_server)
        _complete_bootstrap_and_register_to_nosec_server(
            bootstrap_server, regular_server)

        # Set the committed state before starting the transaction to roll back.
        for iid, (value, text) in original.items():
            lwm2m_ops.write(regular_server, f"/1234/{iid}/2/0",
                            str(value).encode(), format=ContentFormat.TEXT_PLAIN)
            lwm2m_ops.write(regular_server, f"/1234/{iid}/4",
                            text.encode(), format=ContentFormat.TEXT_PLAIN)
        _assert_test_object_state(regular_server, original)

        bootstrap_server.reset()
        _trigger_bootstrap_request(regular_server)
        lwm2m_ops.handle_deregister(regular_server)
        regular_server.reset()
        bootstrap.handle_request(bootstrap_server)
        _write_test_object_instances(
            bootstrap_server,
            {0: (99, "new0"), 3: (42, "alpha"), 5: (84, "beta")})

        # No Finish: the whole Bootstrap transaction must be rolled back.
        time.sleep(3)
        bootstrap_server.reset()
        bootstrap.handle_request(bootstrap_server)
        bootstrap.finish(bootstrap_server)
        lwm2m_ops.handle_register(regular_server)
        _assert_test_object_state(regular_server, original)

# Test that a single object-level Bootstrap Write request provisions Security
# Object instances needed to register.
def test_bootstrap_write_security_object_level_and_register(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)
        bootstrap.handle_request(bootstrap_server)

        # Update the Bootstrap account and create the regular account in one
        # object-level request.
        security_payload = CBOR.serialize([
            {SenmlLabel.NAME: "/0/0/0",
             SenmlLabel.STRING: servers.get_server_uri(bootstrap_server)},
            {SenmlLabel.NAME: "/0/0/1", SenmlLabel.BOOL: True},
            {SenmlLabel.NAME: "/0/0/2",
             SenmlLabel.VALUE: SECURITY_MODE_NOSEC},
            {SenmlLabel.NAME: "/0/1/0",
             SenmlLabel.STRING: servers.get_server_uri(regular_server)},
            {SenmlLabel.NAME: "/0/1/1", SenmlLabel.BOOL: False},
            {SenmlLabel.NAME: "/0/1/2",
             SenmlLabel.VALUE: SECURITY_MODE_NOSEC},
            {SenmlLabel.NAME: "/0/1/10", SenmlLabel.VALUE: REGULAR_SSID}
        ])
        _send_bootstrap_write_and_expect_changed(
            bootstrap_server, "/0", security_payload)
        _send_bootstrap_write_and_expect_changed(
            bootstrap_server, "/1/0", CBOR.serialize([
                {SenmlLabel.NAME: "/1/0/0", SenmlLabel.VALUE: REGULAR_SSID},
                {SenmlLabel.NAME: "/1/0/1", SenmlLabel.VALUE: LIFETIME},
                {SenmlLabel.NAME: "/1/0/6", SenmlLabel.BOOL: False},
                {SenmlLabel.NAME: "/1/0/7", SenmlLabel.STRING: "U"}
            ]))

        # Do not use the provisioning helper here: it would rewrite Security.
        bootstrap.finish(bootstrap_server)
        lwm2m_ops.handle_register(regular_server)

        # Verify that the updated Bootstrap account remains usable as well.
        bootstrap_server.reset()
        _trigger_bootstrap_request(regular_server)
        lwm2m_ops.handle_deregister(regular_server)
        regular_server.reset()
        bootstrap.handle_request(bootstrap_server)
        bootstrap.finish(bootstrap_server)
        lwm2m_ops.handle_register(regular_server)


#################### Bootstrap Delete Operation ####################

def test_bootstrap_delete(app_spawner):
    bootstrap_server = servers.make_nosec_server()
    regular_server = servers.make_nosec_server()

    def assert_discovered_instances(instance_ids):
        request = msgs.Lwm2mDiscover("/1234")
        bootstrap_server.send(request)
        response = bootstrap_server.recv()
        utils.assert_msg_equal(
            msgs.Lwm2mContent.matching(request)(
                format=ContentFormat.APPLICATION_LINK,
                content=response.content),
            response)
        links = {link.strip().split(";", 1)[0]
                 for link in response.content.decode().split(",")}
        assert links == {"</>", "</1234>"} | {
            f"</1234/{iid}>" for iid in instance_ids}

    with app_spawner.spawn_app() as app:
        _init_app_with_bootstrap_nosec_server(app, bootstrap_server)
        bootstrap.handle_request(bootstrap_server)

        _write_test_object_instances(
            bootstrap_server, {
                0: (11, "alpha"),
                1: (22, "beta"),
                2: (33, "gamma"),
                3: (44, "delta"),
                4: (55, "epsilon"),
            })

        # Delete one instance, then all remaining instances of the object.
        assert_discovered_instances({0, 1, 2, 3, 4})
        lwm2m_ops.delete(bootstrap_server, "/1234/1")
        assert_discovered_instances({0, 2, 3, 4})

        lwm2m_ops.delete(bootstrap_server, "/1234")
        assert_discovered_instances(set())

        # An instance-level Write must not remove any surviving instances.
        expected = {1: (42, "recreated")}
        _send_bootstrap_write_and_expect_changed(
            bootstrap_server, "/1234/1",
            _test_object_write_payload(expected))
        _complete_bootstrap_and_register_to_nosec_server(
            bootstrap_server, regular_server)
        _assert_test_object_state(regular_server, expected)
