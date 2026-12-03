# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

"""
Integration tests for the Firmware Update Object (/5), in both Pull mode
(over CoAP and CoAPs) and Push mode.

The test app mocks the FOTA process (see app/src/fota_mock.c): for Pull
mode, it performs a real CoAP(s) download of the firmware package (using the
library's CoAP downloader against the coap_file_server started here); for
Push mode, the server writes the package directly to the client. In both
cases, "installing" the package and rebooting are mocked out.

The mocked firmware package format is a 4-byte big-endian Adler-32 checksum
of the payload, followed by the payload (see _build_package() below). The
app verifies this checksum itself, reporting
ANJ_DM_FW_UPDATE_RESULT_INTEGRITY_FAILURE on mismatch.
"""

import base64
import socket
import struct
import time
import zlib

from git import exc
import pytest

import framework_tools.lwm2m.messages as msgs
from framework_tools.coap_file_server import CoapFileServer, CoapFileServerThread
from framework_tools.lwm2m.coap.content_format import ContentFormat
from framework_tools.lwm2m.coap.transport import Transport
from framework_tools.lwm2m.senml_cbor import CBOR, SenmlLabel
from framework_tools.lwm2m.server import Lwm2mServer, coap

from helpers import app_init, lwm2m_ops, servers

import utils

ENDPOINT = "test-fota-endpoint"
LIFETIME = 100

# PSK credentials for the CoAPs firmware download server; unrelated to the
# (nosec) LwM2M Server connection.
FOTA_PSK_IDENTITY = "fota-psk-identity"
FOTA_PSK_KEY = "fota-psk-key"

# PSK credentials for the LwM2M Server connection itself, used by the Push
# mode test below; unrelated to the FOTA download PSK credentials above.
LWM2M_PSK_IDENTITY = "test-identity"
LWM2M_PSK_KEY = "test-key"

# LwM2M Firmware Update Object (/5) resource paths.
FW_PACKAGE = "/5/0/0"
FW_PACKAGE_URI = "/5/0/1"
FW_UPDATE = "/5/0/2"
FW_STATE = "/5/0/3"
FW_UPDATE_RESULT = "/5/0/5"

STATE_IDLE = 0
STATE_DOWNLOADING = 1
STATE_DOWNLOADED = 2
STATE_UPDATING = 3

RESULT_INITIAL = 0
RESULT_SUCCESS = 1
RESULT_CONNECTION_LOST = 4
RESULT_INTEGRITY_FAILURE = 5
RESULT_INVALID_URI = 7
RESULT_FAILED = 8

# Error codes from anj/coap_downloader.h, reported by the diagnostic RPC.
DOWNLOADER_ERR_NETWORK = -5
DOWNLOADER_ERR_TIMEOUT = -7

FIRMWARE_PATH = "/firmware"

CHECKSUM_HEADER_SIZE = 4

DEFAULT_BLOCK_SIZE = 1024


def _build_package(payload):
    checksum = zlib.adler32(payload) & 0xffffffff
    return struct.pack(">I", checksum) + payload


def _corrupt_checksum(package):
    corrupted = bytearray(package)
    corrupted[0] ^= 0xff
    return bytes(corrupted)


def _payload(size):
    return bytes((i % 256 for i in range(size)))


def _blocks_for_size(size):
    return max(1, -(-size // DEFAULT_BLOCK_SIZE))  # ceil division


class PropagatingThreadMixin:
    # anj_coap_downloader closes the DTLS connection right after a completed
    # download; CoapFileServerThread's background thread doesn't handle that
    # gracefully - its recv() loop just lets the resulting RuntimeError
    # (close_notify) propagate out of run(), which by default pytest reports
    # as an unhandled thread exception rather than failing the test. This
    # subclass instead captures that exception and re-raises it from join(),
    # so the test itself can assert on it like any other expected error.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._thread_exception = None

    def run(self):
        try:
            super().run()
        except BaseException as exc:
            self._thread_exception = exc

    def join(self):
        super().join()
        if self._thread_exception is not None:
            raise self._thread_exception


class ShortTimeoutCoapFileServerThread(CoapFileServerThread):
    # By default, CoapFileServerThread's handle_request loop uses a 5s timeout
    # which holds the mutex for a very long time, blocking the test thread
    # from interacting with the file server, which significantly slows tests down.
    #
    # TODO: just make it an argument of CoapFileServerThread instead of subclassing
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def run(self):
        while not self._shutdown:
            try:
                with self._mutex:
                    self._file_server.handle_request(timeout_s=0.1)
            except socket.timeout:
                self._timeout_occurred = True
            time.sleep(0.01)  # yield to the scheduler


class FaultInjectingCoapFileServer(CoapFileServer):
    def __init__(self, coap_server):
        super().__init__(coap_server)
        self.request_handler = None
        self.after_response_handler = None

    def handle_recvd_request(self, req):
        get_request_number = None
        if req.code == coap.Code.REQ_GET:
            get_request_number = 1 + sum(
                request.code == coap.Code.REQ_GET
                for request in self.requests)

        if (self.request_handler is not None
                and self.request_handler(self, req, get_request_number)):
            self.requests.append(req)
        else:
            super().handle_recvd_request(req)

        if self.after_response_handler is not None:
            self.after_response_handler(self, req, get_request_number)


class FaultInjectingShortTimeoutCoapFileServerThread(
        ShortTimeoutCoapFileServerThread):
    def __init__(self):
        coap_server = coap.Server()
        super().__init__(coap_server=coap_server)
        self._file_server = FaultInjectingCoapFileServer(coap_server)

    def run(self):
        while not self._shutdown:
            try:
                with self._mutex:
                    # Some tests deliberately close the server socket to
                    # provoke a real network error in the downloader. Keep
                    # the control thread alive until the test rebinds it.
                    if self._file_server._server.socket is not None:
                        self._file_server.handle_request(timeout_s=0.1)
            except socket.timeout:
                self._timeout_occurred = True
            time.sleep(0.01)  # yield to the scheduler


class PropagatingShortTimeoutCoapFileServerThread(PropagatingThreadMixin, ShortTimeoutCoapFileServerThread):
    pass


class PropagatingFaultInjectingCoapFileServerThread(
        PropagatingThreadMixin,
        FaultInjectingShortTimeoutCoapFileServerThread):
    pass


def _make_file_server_thread(protocol):
    if protocol == "coaps":
        return PropagatingShortTimeoutCoapFileServerThread(coap_server=coap.DtlsServer(
            psk_identity=FOTA_PSK_IDENTITY,
            psk_key=FOTA_PSK_KEY,
        ))
    return PropagatingShortTimeoutCoapFileServerThread()


def _make_fault_injecting_file_server_thread():
    return PropagatingFaultInjectingCoapFileServerThread()


def _download_requests(file_server_thread):
    with file_server_thread.file_server as file_server:
        return [request for request in file_server.requests
                if request.code == coap.Code.REQ_GET]


def _request_block_number(request):
    block2_options = request.get_options(coap.Option.BLOCK2)
    return block2_options[0].seq_num() if block2_options else 0


def _wait_for_download_request_count(file_server_thread, expected_count,
                                     timeout_s=5):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        requests = _download_requests(file_server_thread)
        if len(requests) >= expected_count:
            return requests
        time.sleep(0.05)
    raise AssertionError(
        f"file server received {len(requests)} download requests, expected "
        f"at least {expected_count}")


def _wait_until_downloader_resumes(app, timeout_s=2):
    deadline = time.time() + timeout_s
    result = None
    while time.time() < deadline:
        result = app.rpc.call("downloader_resume")
        if result == 0:
            return
        time.sleep(0.05)
    raise AssertionError(
        f"downloader did not become resumed within {timeout_s}s "
        f"(last resume result: {result})")


def _wait_for_downloader_retry(app, timeout_s=2):
    deadline = time.monotonic() + timeout_s
    diagnostics = None
    while time.monotonic() < deadline:
        diagnostics = app.rpc.call("downloader_get_retries_status")
        if diagnostics["retries_scheduled"]:
            return diagnostics
        time.sleep(0.05)
    raise AssertionError(
        f"downloader did not schedule a retry within {timeout_s}s "
        f"(last diagnostics: {diagnostics})")


def _assert_download_requests(requests, expected_blocks):
    assert len(requests) == expected_blocks
    for i, req in enumerate(requests):
        assert req.code == coap.Code.REQ_GET
        assert req.get_uri_path() == FIRMWARE_PATH
        block2_options = req.get_options(coap.Option.BLOCK2)
        if i == 0:
            # The first GET request lets the server pick the block size, so
            # it never carries a Block2 option itself.
            assert not block2_options
        else:
            assert len(block2_options) == 1
            assert block2_options[0].seq_num() == i


def _read_resource(server, path):
    return lwm2m_ops.read(
        server, path, format=ContentFormat.TEXT_PLAIN).content


def _read_int_resource(server, path):
    return int(_read_resource(server, path))


def _wait_until_resource_equals(server, path, expected_value, timeout_s=10):
    # Cyclically (re-)reads the resource until it reaches the expected value,
    # driving forward state transitions that only happen lazily, e.g. once
    # the client has finished re-registering after a simulated reboot.
    deadline = time.time() + timeout_s
    value = None
    while time.time() < deadline:
        value = _read_int_resource(server, path)
        if value == expected_value:
            return value
        time.sleep(0.2)

    raise AssertionError(
        f"resource {path} did not reach value {expected_value} within "
        f"{timeout_s}s (last observed value: {value})")


def _register(app,
              server,
              endpoint=ENDPOINT,
              lifetime=LIFETIME,
              fota_reboot_required=False,
              protocol="coap",
              fota_coap_udp_tx_params=None,
              fota_retry_delay_s=None,
              fota_retry_count=None):
    extra_config = {
        "fota_config": {
            "reboot_required": fota_reboot_required,
        }
    }
    if protocol == "coaps":
        extra_config["fota_config"]["psk_identity"] = FOTA_PSK_IDENTITY
        extra_config["fota_config"]["psk_key"] = FOTA_PSK_KEY
    if fota_coap_udp_tx_params is not None:
        extra_config["fota_config"]["coap_udp_tx_params"] = fota_coap_udp_tx_params
    if fota_retry_delay_s is not None:
        extra_config["fota_config"]["retry_delay_s"] = fota_retry_delay_s
    if fota_retry_count is not None:
        extra_config["fota_config"]["retry_count"] = fota_retry_count

    app_init.init_app_with_nosec_server(
        app,
        server,
        endpoint=endpoint,
        lifetime=lifetime,
        extra_config=extra_config)

    lwm2m_ops.handle_register(server, endpoint, lifetime)


def _enable_reuse(sock, enable=True):
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, int(enable))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, int(enable))


def _reconnect_dtls_server(server):
    # After a Deregister, the client tears down its DTLS session (sending a
    # close_notify) and immediately opens a new one (with a new local port)
    # to re-register - often before this process even gets a chance to react
    # to the close_notify. server.reset() closes the current socket and only
    # *then* binds a new one, leaving a brief window where nothing is bound
    # to the port; if the client's first new ClientHello lands in that
    # window, it bounces off with an ICMP "port unreachable", forcing a slow
    # (60s by default) registration retry instead of an immediate reconnect.
    #
    # To avoid that, bind the *next* listening socket up front, before
    # waiting for the close_notify, with SO_REUSEADDR/SO_REUSEPORT so it can
    # coexist with the still-open old session socket (which, being connected
    # to a specific peer, keeps exclusively receiving that peer's traffic -
    # e.g. the close_notify - regardless). That way the new socket is
    # already there to catch the new ClientHello the instant it arrives.
    # Only once the close_notify has been read do we hand the new socket to
    # the server directly, instead of calling server.reset() (which would
    # otherwise discard it and bind yet another new socket from scratch).
    from pymbedtls import ServerSocket

    old_socket = server._raw_udp_socket
    new_socket = socket.socket(old_socket.family, socket.SOCK_DGRAM)
    # Both sockets need SO_REUSEADDR/SO_REUSEPORT to be allowed to bind to
    # the same port simultaneously.
    _enable_reuse(old_socket)
    _enable_reuse(new_socket)
    new_socket.bind(('', server.get_listen_port()))
    # Restore the server's usual reuse setting now that the bind is done -
    # old_socket is about to be closed, so there's no need to restore it.
    _enable_reuse(new_socket, server.reuse_port)

    utils.expect_dtls_close_notify(server)

    old_socket.close()
    server.socket = ServerSocket(server._pymbedtls_context, new_socket)
    server.accepted_connection = False


def _expect_deregister(server, endpoint=ENDPOINT, dtls=False):
    lwm2m_ops.handle_deregister(server, endpoint=endpoint)
    if dtls:
        _reconnect_dtls_server(server)
    else:
        # The client opens a new connection (new local port) for the
        # subsequent Register, so the server socket needs to be reset to
        # accept it.
        server.reset()


@pytest.mark.parametrize("protocol", ["coap", "coaps"])
@pytest.mark.parametrize("reboot_required", [False, True],
                        ids=["immediate", "with_reboot"])
@pytest.mark.parametrize(
    "payload_size",
    [
        1,                                                  # single byte
        DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE,           # 1 full block
        DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE + 1,       # 2 blocks, 2nd tiny
        5 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE,       # 5 full blocks
        16 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE,      # 16 full blocks
    ],
    ids=["1B", "1_block", "2_blocks", "5_blocks", "16_blocks"])
def test_fota_coap_pull_mode_success(app_spawner, payload_size,
                                     reboot_required, protocol):
    server = servers.make_nosec_server()
    file_server_thread = _make_file_server_thread(protocol)
    file_server_thread.start()

    package = _build_package(_payload(payload_size))
    expected_blocks = _blocks_for_size(len(package))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server, fota_reboot_required=reboot_required,
                      protocol=protocol)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)

            # Write Package URI (/5/0/1) - starts the real CoAP(s) pull-mode
            # download performed by the app against the file server above.
            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)

            # Reaching Downloaded also confirms the app's own checksum
            # verification passed - see test_fota_coap_pull_mode_integrity_failure
            # for the mismatch case.
            _wait_until_resource_equals(server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL

            with file_server_thread.file_server as file_server:
                _assert_download_requests(file_server.requests,
                                         expected_blocks)

            # Execute Update (/5/0/2).
            lwm2m_ops.execute(server, FW_UPDATE)

            if reboot_required:
                # The app's FOTA mock simulates a device reboot: it
                # de-registers and registers again with the server before
                # reporting a successful update.
                _expect_deregister(server)
                lwm2m_ops.handle_register(
                    server, endpoint=ENDPOINT, lifetime=LIFETIME)
            # else: the app's FOTA mock does not actually install anything
            # or reboot - it reports success right away.

            _wait_until_resource_equals(server, FW_STATE, STATE_IDLE)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_SUCCESS
    finally:
        if protocol == "coaps":
            # See PropagatingCoapFileServerThread: the background thread's
            # recv() loop observes the client closing the DTLS connection
            # right after the completed download, surfacing it here as a
            # close_notify RuntimeError instead of an unhandled thread
            # exception.
            with pytest.raises(RuntimeError) as exc_info:
                file_server_thread.join()
            assert (utils.error_code_from_runtime_error(exc_info.value)
                    == utils.MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY)
        else:
            file_server_thread.join()


def test_fota_coap_pull_mode_integrity_failure(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_file_server_thread("coap")
    file_server_thread.start()

    package = _corrupt_checksum(_build_package(_payload(128)))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)

            # The download completes at the CoAP level, but the app's own
            # checksum verification fails, so it resets to Idle with an
            # Integrity Failure result instead of moving to Downloaded.
            _wait_until_resource_equals(
                server, FW_UPDATE_RESULT, RESULT_INTEGRITY_FAILURE)
            assert _read_int_resource(server, FW_STATE) == STATE_IDLE
    finally:
        file_server_thread.join()


def test_fota_coap_pull_mode_invalid_uri(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        _register(app, server)

        # Not a coap:// or coaps:// URI; the downloader rejects it before
        # any network activity happens.
        lwm2m_ops.write(
            server,
            FW_PACKAGE_URI,
            "not-a-valid-uri",
            error_code=coap.Code.RES_BAD_REQUEST)

        # The object is left in a clean, unchanged state, and reports the
        # failure via the Update Result.
        assert _read_int_resource(server, FW_STATE) == STATE_IDLE
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INVALID_URI


def _reset_fota_with_empty_package_uri(server):
    payload = CBOR.serialize([{
        SenmlLabel.BASE_NAME: FW_PACKAGE_URI,
        SenmlLabel.STRING: "",
    }])

    lwm2m_ops.write(
        server,
        FW_PACKAGE_URI,
        payload,
        format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR)


def test_fota_coap_pull_mode_interrupted_by_empty_uri(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_file_server_thread("coap")
    file_server_thread.start()

    # Use multiple blocks so the first response cannot finish the download.
    payload_size = 16 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE
    package = _build_package(_payload(payload_size))
    expected_blocks = _blocks_for_size(len(package))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                # Serve the first block and leave second GETs unanswered.
                file_server.should_ignore_request = (
                    lambda req: _request_block_number(req) > 0)

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)

            # Wait for download to actually start.
            _wait_for_download_request_count(file_server_thread, expected_count=2)
            assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADING

            # An empty Package URI cancels the download and resets its result.
            _reset_fota_with_empty_package_uri(server)

            assert _read_int_resource(server, FW_STATE) == STATE_IDLE
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL

            # Confirm the download was genuinely interrupted mid-flight,
            # rather than having already finished by the time it was
            # aborted.
            with file_server_thread.file_server as file_server:
                assert 0 < len(file_server.requests) < expected_blocks
    finally:
        file_server_thread.join()


# Number of Block2 GETs the file server answers normally before going silent,
# as if it (or the network) had suddenly died.
BLOCKS_BEFORE_SERVER_DEATH = 3


def test_fota_coap_pull_mode_server_dies_mid_transfer(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_file_server_thread("coap")
    file_server_thread.start()

    payload_size = 16 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE
    package = _build_package(_payload(payload_size))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server, fota_coap_udp_tx_params={
                "ack_timeout_s": 1,
                "ack_random_factor": 1.0,
                "max_retransmit": 0,
            })

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                # Answer the first few blocks normally, then go silent.
                file_server.should_ignore_request = (
                    lambda req: len(file_server.requests)
                    > BLOCKS_BEFORE_SERVER_DEATH)

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)

            assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADING

            # The downloader aborts the download once the request for the
            # block after BLOCKS_BEFORE_SERVER_DEATH goes unanswered and
            # times out.
            _wait_until_resource_equals(
                server, FW_UPDATE_RESULT, RESULT_FAILED)
            assert _read_int_resource(server, FW_STATE) == STATE_IDLE

            with file_server_thread.file_server as file_server:
                assert len(file_server.requests) > BLOCKS_BEFORE_SERVER_DEATH
    finally:
        file_server_thread.join()


FAULT_BLOCK_NUMBER = 3
FAULT_REQUEST_COUNT = FAULT_BLOCK_NUMBER + 1
FAULT_TEST_PAYLOAD_SIZE = 8 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE


def test_fota_coap_pull_mode_suspend_and_resume(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_fault_injecting_file_server_thread()
    file_server_thread.start()

    package = _build_package(_payload(FAULT_TEST_PAYLOAD_SIZE))
    expected_blocks = _blocks_for_size(len(package))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                file_server_port = file_server._server.get_listen_port()
                file_server.should_ignore_request = lambda req: (
                    req.code == coap.Code.REQ_GET
                    and _request_block_number(req) == FAULT_BLOCK_NUMBER)

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)
            _wait_for_download_request_count(file_server_thread,
                                             FAULT_REQUEST_COUNT)

            assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADING
            assert app.rpc.call("downloader_suspend") == 0

            # Suspension is asynchronous: the downloader first closes its
            # socket and only then enters Suspended. Rebind the server to the
            # same port so that the resumed download can use a fresh client
            # socket, then retry Resume until the transition has completed.
            with file_server_thread.file_server as file_server:
                file_server.should_ignore_request = lambda req: False
                file_server._server.reset(file_server_port)
            _wait_until_downloader_resumes(app)

            _wait_until_resource_equals(server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL

            requests = _download_requests(file_server_thread)
            assert [_request_block_number(req) for req in requests] == (
                list(range(FAULT_BLOCK_NUMBER + 1))
                + list(range(FAULT_BLOCK_NUMBER, expected_blocks)))
    finally:
        file_server_thread.join()


def test_fota_coap_pull_mode_terminate(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_fault_injecting_file_server_thread()
    file_server_thread.start()

    package = _build_package(_payload(FAULT_TEST_PAYLOAD_SIZE))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server, fota_coap_udp_tx_params={
                "ack_timeout_s": 1,
                "ack_random_factor": 1.0,
                "max_retransmit": 1,
            })

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                file_server.should_ignore_request = lambda req: (
                    req.code == coap.Code.REQ_GET
                    and _request_block_number(req) == FAULT_BLOCK_NUMBER)

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)
            requests = _wait_for_download_request_count(
                file_server_thread, FAULT_REQUEST_COUNT)

            assert app.rpc.call("downloader_terminate") is None
            _wait_until_resource_equals(
                server, FW_UPDATE_RESULT, RESULT_FAILED)
            assert _read_int_resource(server, FW_STATE) == STATE_IDLE

            # Termination must not leave an exchange that retransmits the
            # unanswered request in the background.
            request_count_after_termination = len(requests)
            time.sleep(1.3)
            assert len(_download_requests(
                file_server_thread)) == request_count_after_termination
    finally:
        file_server_thread.join()


def test_fota_coap_pull_mode_retry_after_missing_response(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_fault_injecting_file_server_thread()
    file_server_thread.start()

    package = _build_package(_payload(FAULT_TEST_PAYLOAD_SIZE))
    expected_blocks = _blocks_for_size(len(package))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server,
                      fota_coap_udp_tx_params={
                          "ack_timeout_s": 1,
                          "ack_random_factor": 1.0,
                          "max_retransmit": 0,
                      },
                      fota_retry_delay_s=2,
                      fota_retry_count=2)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                file_server_port = file_server._server.get_listen_port()
                file_server.should_ignore_request = lambda req: (
                    req.code == coap.Code.REQ_GET
                    and _request_block_number(req) == FAULT_BLOCK_NUMBER)

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)
            _wait_for_download_request_count(file_server_thread,
                                             FAULT_REQUEST_COUNT)

            # Let the unanswered CON request reach its one-second exchange
            # timeout. The retry delay leaves enough time to rebind the UDP
            # server before the downloader reconnects from a new source port.
            time.sleep(1.3)
            with file_server_thread.file_server as file_server:
                file_server.should_ignore_request = lambda req: False
                file_server._server.reset(file_server_port)

            _wait_until_resource_equals(server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL

            requests = _download_requests(file_server_thread)
            assert [_request_block_number(req) for req in requests] == (
                list(range(FAULT_BLOCK_NUMBER + 1))
                + list(range(FAULT_BLOCK_NUMBER, expected_blocks)))
    finally:
        file_server_thread.join()


def test_fota_coap_pull_mode_retry_exhaustion_after_missing_response(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_fault_injecting_file_server_thread()
    file_server_thread.start()

    package = _build_package(_payload(FAULT_TEST_PAYLOAD_SIZE))
    attempt_count = 3
    retry_delay_s = 1

    def ignore_request(file_server, req, get_request_number):
        # Each downloader attempt uses a new client socket. Rebind after
        # receiving a request so that the server can record the next attempt
        # without remaining connected to the previous client's source port.
        # Never send a response, including an empty ACK.
        file_server._server.reset(file_server._server.get_listen_port())
        return True

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server,
                      fota_coap_udp_tx_params={
                          "ack_timeout_s": 1,
                          "ack_random_factor": 1.0,
                          "max_retransmit": 0,
                      },
                      fota_retry_delay_s=retry_delay_s,
                      # retry_count includes the initial download attempt.
                      fota_retry_count=attempt_count)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                file_server.request_handler = ignore_request

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)
            _wait_for_download_request_count(file_server_thread, 1)
            assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADING

            _wait_until_resource_equals(
                server, FW_UPDATE_RESULT, RESULT_FAILED)
            assert _read_int_resource(server, FW_STATE) == STATE_IDLE

            # With CoAP retransmissions disabled, each GET is a separate
            # downloader attempt. Every attempt must request the first block.
            requests = _download_requests(file_server_thread)
            assert [_request_block_number(req) for req in requests] == (
                [0] * attempt_count)
            assert all(req.get_uri_path() == FIRMWARE_PATH for req in requests)
            assert app.rpc.call("downloader_get_retries_status") == {
                "retries_scheduled": attempt_count - 1,
                "last_retry_error": DOWNLOADER_ERR_TIMEOUT,
                "waiting_for_retry": False,
            }

            # Exhaustion must not leave another downloader retry scheduled.
            time.sleep(retry_delay_s + 0.3)
            assert len(_download_requests(file_server_thread)) == attempt_count
            assert _read_int_resource(server, FW_STATE) == STATE_IDLE
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_FAILED
    finally:
        file_server_thread.join()


@pytest.mark.parametrize("invalid_response", ["bad_request", "reset"])
def test_fota_coap_pull_mode_retry_after_invalid_response(
        app_spawner, invalid_response):
    server = servers.make_nosec_server()
    file_server_thread = _make_fault_injecting_file_server_thread()
    file_server_thread.start()

    package = _build_package(_payload(FAULT_TEST_PAYLOAD_SIZE))
    expected_blocks = _blocks_for_size(len(package))

    def send_invalid_response(file_server, req, get_request_number):
        if (req.code != coap.Code.REQ_GET
                or get_request_number != FAULT_REQUEST_COUNT):
            return False
        if invalid_response == "bad_request":
            response = msgs.Lwm2mErrorResponse.matching(req)(
                code=coap.Code.RES_BAD_REQUEST)
        else:
            response = msgs.Lwm2mReset.matching(req)()
        file_server._server.send(response.fill_placeholders())
        return True

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server,
                      fota_retry_delay_s=1,
                      fota_retry_count=2)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                file_server_port = file_server._server.get_listen_port()
                file_server.request_handler = send_invalid_response

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)
            _wait_for_download_request_count(file_server_thread,
                                             FAULT_REQUEST_COUNT)

            with file_server_thread.file_server as file_server:
                file_server.request_handler = None
                file_server._server.reset(file_server_port)

            _wait_until_resource_equals(server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL

            requests = _download_requests(file_server_thread)
            assert [_request_block_number(req) for req in requests] == (
                list(range(FAULT_BLOCK_NUMBER + 1))
                + list(range(FAULT_BLOCK_NUMBER, expected_blocks)))
    finally:
        file_server_thread.join()


def test_fota_coap_pull_mode_retry_after_server_socket_closes(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_fault_injecting_file_server_thread()
    file_server_thread.start()

    package = _build_package(_payload(FAULT_TEST_PAYLOAD_SIZE))
    expected_blocks = _blocks_for_size(len(package))
    close_after_request_count = FAULT_BLOCK_NUMBER

    def close_socket_after_response(file_server, req, get_request_number):
        if (req.code == coap.Code.REQ_GET
                and get_request_number == close_after_request_count):
            file_server.after_response_handler = None
            file_server._server.close()

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server,
                      fota_retry_delay_s=3,
                      fota_retry_count=2)
            assert app.rpc.call("downloader_get_retries_status") == {
                "retries_scheduled": 0,
                "last_retry_error": 0,
                "waiting_for_retry": False,
            }

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                file_server_port = file_server._server.get_listen_port()
                file_server.after_response_handler = (
                    close_socket_after_response)

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)
            _wait_for_download_request_count(file_server_thread,
                                             close_after_request_count)

            # Keep the port unbound until the downloader has actually
            # scheduled a retry because of a socket-level network error.
            assert _wait_for_downloader_retry(app) == {
                "retries_scheduled": 1,
                "last_retry_error": DOWNLOADER_ERR_NETWORK,
                "waiting_for_retry": True,
            }
            with file_server_thread.file_server as file_server:
                assert file_server._server.socket is None
                file_server._server.reset(file_server_port)

            _wait_until_resource_equals(server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL

            requests = _download_requests(file_server_thread)
            _assert_download_requests(requests, expected_blocks)
            assert app.rpc.call("downloader_get_retries_status") == {
                "retries_scheduled": 1,
                "last_retry_error": DOWNLOADER_ERR_NETWORK,
                "waiting_for_retry": False,
            }
    finally:
        file_server_thread.join()


def test_fota_coap_pull_mode_separate_response_with_empty_ack(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_fault_injecting_file_server_thread()
    file_server_thread.start()

    package = _build_package(_payload(FAULT_TEST_PAYLOAD_SIZE))
    expected_blocks = _blocks_for_size(len(package))
    separate_responses = []

    def send_first_block_as_separate_response(file_server, req,
                                              get_request_number):
        if (req.code != coap.Code.REQ_GET or get_request_number != 1):
            return False

        resource = file_server._resources[FIRMWARE_PATH]
        response = msgs.Lwm2mContent.matching(req)(
            content=resource.data[:DEFAULT_BLOCK_SIZE],
            options=[
                coap.Option.BLOCK2(seq_num=0, has_more=True,
                                   block_size=DEFAULT_BLOCK_SIZE),
                coap.Option.ETAG(resource.etag),
            ])
        response.type = coap.Type.CONFIRMABLE
        response.msg_id = (req.msg_id + 1) % (2 ** 16)

        file_server._server.send(msgs.Lwm2mEmpty.matching(req)())
        file_server._server.send(response)
        separate_responses.append(response)
        return True

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                file_server.request_handler = (
                    send_first_block_as_separate_response)

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)
            _wait_until_resource_equals(server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL

            with file_server_thread.file_server as file_server:
                requests = list(file_server.requests)

            _assert_download_requests(
                [req for req in requests if req.code == coap.Code.REQ_GET],
                expected_blocks)
            empty_acks = [req for req in requests
                          if req.code == coap.Code.EMPTY
                          and req.type == coap.Type.ACKNOWLEDGEMENT]
            assert len(separate_responses) == 1
            assert len(empty_acks) == 1
            utils.assert_msg_equal(
                msgs.Lwm2mEmpty.matching(separate_responses[0])(),
                empty_acks[0])
    finally:
        file_server_thread.join()


def _encode_push_package(package, content_format):
    if content_format == "plaintext_base64":
        return base64.b64encode(package), ContentFormat.TEXT_PLAIN
    return package, ContentFormat.APPLICATION_OCTET_STREAM


def _make_lwm2m_server(connection_security):
    if connection_security == "psk":
        return Lwm2mServer(coap.TlsServer(
            psk_identity=LWM2M_PSK_IDENTITY,
            psk_key=LWM2M_PSK_KEY,
            transport=Transport.UDP,
        ))
    return Lwm2mServer()


def _register_for_push_test(app,
                            server,
                            connection_security,
                            endpoint=ENDPOINT,
                            lifetime=LIFETIME,
                            fota_reboot_required=False):
    extra_config = {
        "fota_config": {
            "reboot_required": fota_reboot_required
        }
    }
    if connection_security == "psk":
        app_init.init_app_with_psk_server(
            app,
            server,
            endpoint=endpoint,
            psk_identity=LWM2M_PSK_IDENTITY,
            psk_key=LWM2M_PSK_KEY,
            lifetime=lifetime,
            extra_config=extra_config)
    else:
        app_init.init_app_with_nosec_server(
            app,
            server,
            endpoint=endpoint,
            lifetime=lifetime,
            extra_config=extra_config)

    lwm2m_ops.handle_register(server, endpoint, lifetime)


def _split_into_blocks(data, block_size):
    return [data[i:i + block_size] for i in range(0, len(data), block_size)]


def _send_push_package_blockwise(server, content, format,
                                 final_response_matcher=None):
    chunks = _split_into_blocks(content, DEFAULT_BLOCK_SIZE)
    for idx, chunk in enumerate(chunks):
        has_more = idx != len(chunks) - 1
        write = msgs.Lwm2mWrite(
            FW_PACKAGE, chunk, format=format,
            options=[coap.Option.BLOCK1(seq_num=idx, has_more=has_more,
                                        block_size=DEFAULT_BLOCK_SIZE)])
        server.send(write)
        resp = server.recv()
        if has_more:
            utils.assert_msg_equal(msgs.Lwm2mContinue.matching(write)(), resp)
        elif final_response_matcher is not None:
            utils.assert_msg_equal(final_response_matcher(write), resp)
        else:
            utils.assert_msg_equal(msgs.Lwm2mChanged.matching(write)(), resp)
    return chunks


# plaintext_base64 grows the encoded content to 4/3 of the raw package
# size, so a payload sized for exactly one octet-stream block would spill
# into a second block once base64-encoded; using roughly 3/4 of a block's
# worth of payload keeps it within one block for both content formats.
ONE_BLOCK_PAYLOAD_SIZE = (DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE) * 3 // 4

PUSH_MODE_VARIANTS = [
    (1, False),
    (1, True),
    (ONE_BLOCK_PAYLOAD_SIZE, False),
    (ONE_BLOCK_PAYLOAD_SIZE, True),
    (DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE + 1, True),
    (5 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE, True),
    (16 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE, True),
]
PUSH_MODE_VARIANT_IDS = [
    "1B_single_write",
    "1B_blockwise",
    "1_block_single_write",
    "1_block_blockwise",
    "2_blocks",
    "5_blocks",
    "16_blocks",
]


@pytest.mark.parametrize("content_format", ["octet_stream", "plaintext_base64"])
@pytest.mark.parametrize("connection_security", ["nosec", "psk"])
@pytest.mark.parametrize("reboot_required", [False, True],
                        ids=["immediate", "with_reboot"])
@pytest.mark.parametrize("payload_size, blockwise", PUSH_MODE_VARIANTS,
                        ids=PUSH_MODE_VARIANT_IDS)
def test_fota_push_mode_success(app_spawner, payload_size, blockwise,
                                reboot_required, connection_security,
                                content_format):
    server = _make_lwm2m_server(connection_security)

    package = _build_package(_payload(payload_size))
    # plaintext_base64 grows the representation relative to the raw
    # (octet-stream) package, so the block count must be derived from the
    # encoded content below, not from payload_size/package size.
    content, format_ = _encode_push_package(package, content_format)

    with app_spawner.spawn_app() as app:
        _register_for_push_test(app, server, connection_security,
                                fota_reboot_required=reboot_required)

        if blockwise:
            expected_blocks = _blocks_for_size(len(content))
            chunks = _send_push_package_blockwise(server, content, format_)
            assert len(chunks) == expected_blocks
        else:
            lwm2m_ops.write(
                server, FW_PACKAGE, content, format=format_)

        assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADED
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INITIAL

        # Execute Update (/5/0/2).
        lwm2m_ops.execute(server, FW_UPDATE)

        if reboot_required:
            # The app's FOTA mock simulates a device reboot: it
            # de-registers and registers again with the server before
            # reporting a successful update.
            _expect_deregister(server, dtls=(connection_security == "psk"))
            lwm2m_ops.handle_register(
                server, endpoint=ENDPOINT, lifetime=LIFETIME)
        # else: the app's FOTA mock does not actually install anything
        # or reboot - it reports success right away.

        _wait_until_resource_equals(server, FW_STATE, STATE_IDLE)
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_SUCCESS


@pytest.mark.parametrize("content_format", ["octet_stream", "plaintext_base64"])
def test_fota_push_mode_integrity_failure(app_spawner, content_format):
    server = _make_lwm2m_server("nosec")
    package = _corrupt_checksum(_build_package(_payload(128)))
    content, format_ = _encode_push_package(package, content_format)

    with app_spawner.spawn_app() as app:
        _register_for_push_test(app, server, "nosec")

        # The checksum mismatch is detected while handling the single Write
        # that completes the package, so the library surfaces it as a
        # Write failure (5.00 Internal Server Error) rather than Changed.
        lwm2m_ops.write(
            server,
            FW_PACKAGE,
            content,
            format=format_,
            error_code=coap.Code.RES_INTERNAL_SERVER_ERROR)

        assert _read_int_resource(server, FW_STATE) == STATE_IDLE
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INTEGRITY_FAILURE


def test_fota_push_mode_blockwise_integrity_failure(app_spawner):
    server = _make_lwm2m_server("nosec")

    payload_size = 5 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE
    package = _corrupt_checksum(_build_package(_payload(payload_size)))

    with app_spawner.spawn_app() as app:
        _register_for_push_test(app, server, "nosec")

        # The checksum mismatch is only detected once the last block
        # completes the package, so all but the last block are Continue'd
        # normally, and only the final block's Write fails (5.00 Internal
        # Server Error) instead of Changed.
        _send_push_package_blockwise(
            server, package, ContentFormat.APPLICATION_OCTET_STREAM,
            final_response_matcher=lambda write: msgs.Lwm2mErrorResponse.matching(
                write)(code=coap.Code.RES_INTERNAL_SERVER_ERROR))

        assert _read_int_resource(server, FW_STATE) == STATE_IDLE
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INTEGRITY_FAILURE


PUSH_EXCHANGE_TIMEOUT_ADVANCE_MS = 51_000

def _start_push_package_and_timeout(app, server, content, format_):
    chunks = _split_into_blocks(content, DEFAULT_BLOCK_SIZE)
    assert len(chunks) >= 2

    first_write = msgs.Lwm2mWrite(
        FW_PACKAGE,
        chunks[0],
        format=format_,
        options=[
            coap.Option.BLOCK1(
                seq_num=0,
                has_more=True,
                block_size=DEFAULT_BLOCK_SIZE)
        ])

    server.send(first_write)
    utils.assert_msg_equal(
        msgs.Lwm2mContinue.matching(first_write)(),
        server.recv())

    # The default timeout for receiving the next block of a server request
    # is 50 seconds (ANJ_EXCHANGE_SERVER_REQUEST_TIMEOUT). No subsequent
    # block is sent, so the Push transaction times out and must be rolled back.
    assert app.rpc.call(
        "add_monotonic_time_offset",
        PUSH_EXCHANGE_TIMEOUT_ADVANCE_MS) == 0

    # Give the application loop enough time to process the expired exchange.
    time.sleep(0.2)


def test_fota_push_mode_interrupted_by_exchange_timeout(app_spawner):
    server = _make_lwm2m_server("nosec")

    payload_size = 2 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE
    package = _build_package(_payload(payload_size))

    with app_spawner.spawn_app() as app:
        # Extend lifetime to ensure the exchange timeout occurs
        # before the registration expires.
        _register_for_push_test(app, server, "nosec", lifetime = 2 * LIFETIME)

        _start_push_package_and_timeout(
            app,
            server,
            package,
            ContentFormat.APPLICATION_OCTET_STREAM)

        # The timed-out transaction must leave the FOTA object ready for
        # another download.
        assert _read_int_resource(server, FW_STATE) == STATE_IDLE
        assert _read_int_resource(server, FW_UPDATE_RESULT) == RESULT_INITIAL


def test_fota_push_mode_success_after_exchange_timeout(app_spawner):
    server = _make_lwm2m_server("nosec")

    payload_size = 2 * DEFAULT_BLOCK_SIZE - CHECKSUM_HEADER_SIZE
    package = _build_package(_payload(payload_size))

    with app_spawner.spawn_app() as app:
        # Extend lifetime to ensure the exchange timeout occurs
        # before the registration expires.
        _register_for_push_test(app, server, "nosec", lifetime = 2 * LIFETIME)

        _start_push_package_and_timeout(
            app,
            server,
            package,
            ContentFormat.APPLICATION_OCTET_STREAM)

        # Retry the entire transfer from Block1 number zero.
        _send_push_package_blockwise(
            server,
            package,
            ContentFormat.APPLICATION_OCTET_STREAM)

        assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADED
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INITIAL

        # Execute Update (/5/0/2).
        lwm2m_ops.execute(server, FW_UPDATE)
        # No reboot is expected in this test scenario.
        _wait_until_resource_equals(server, FW_STATE, STATE_IDLE)
        assert _read_int_resource(server, FW_UPDATE_RESULT) == RESULT_SUCCESS


def test_fota_push_mode_rejected_write_preserves_downloaded_package(
        app_spawner):
    server = _make_lwm2m_server("nosec")
    package = _build_package(_payload(128))

    with app_spawner.spawn_app() as app:
        _register_for_push_test(app, server, "nosec")

        lwm2m_ops.write(
            server,
            FW_PACKAGE,
            package,
            format=ContentFormat.APPLICATION_OCTET_STREAM)

        assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADED
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INITIAL

        # A non-empty Package Write is illegal in DOWNLOADED state. Failure of
        # this new transaction must not discard the previously downloaded
        # package.
        lwm2m_ops.write(
            server,
            FW_PACKAGE,
            package,
            format=ContentFormat.APPLICATION_OCTET_STREAM,
            error_code=coap.Code.RES_METHOD_NOT_ALLOWED)

        assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADED
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INITIAL

        # Confirm that the original package is still available.
        lwm2m_ops.execute(server, FW_UPDATE)
        _wait_until_resource_equals(server, FW_STATE, STATE_IDLE)
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_SUCCESS


def test_fota_push_mode_explicit_reset_allows_new_transfer(app_spawner):
    server = _make_lwm2m_server("nosec")
    package = _build_package(_payload(128))

    with app_spawner.spawn_app() as app:
        _register_for_push_test(app, server, "nosec")

        lwm2m_ops.write(
            server,
            FW_PACKAGE,
            package,
            format=ContentFormat.APPLICATION_OCTET_STREAM)

        assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADED

        # Setting Package to NULL ('\0') resets the Firmware Update state machine.
        lwm2m_ops.write(
            server,
            FW_PACKAGE,
            b"\x00",
            format=ContentFormat.APPLICATION_OCTET_STREAM)

        assert _read_int_resource(server, FW_STATE) == STATE_IDLE
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INITIAL

        # A fresh transfer must work after the reset.
        lwm2m_ops.write(
            server,
            FW_PACKAGE,
            package,
            format=ContentFormat.APPLICATION_OCTET_STREAM)

        assert _read_int_resource(server, FW_STATE) == STATE_DOWNLOADED
        assert _read_int_resource(
            server, FW_UPDATE_RESULT) == RESULT_INITIAL


def test_fota_pull_mode_explicit_reset_allows_new_transfer(app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_file_server_thread("coap")
    file_server_thread.start()

    package = _build_package(_payload(128))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)
                file_server_port = file_server._server.get_listen_port()

            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)

            _wait_until_resource_equals(
                server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL

            # Writing an empty Package URI resets the Firmware Update state
            # machine and discards the downloaded package.
            _reset_fota_with_empty_package_uri(server)

            assert _read_int_resource(server, FW_STATE) == STATE_IDLE
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL
            assert _read_resource(server, FW_PACKAGE_URI) == b""

            # The next download uses a new client UDP socket. Rebind the file
            # server so that it can accept traffic from the new source port.
            with file_server_thread.file_server as file_server:
                file_server._server.reset(file_server_port)

            # A fresh Pull transfer must work after the reset.
            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)

            _wait_until_resource_equals(
                server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL
    finally:
        file_server_thread.join()


def test_fota_pull_mode_transaction_failure_aborts_started_download(
        app_spawner):
    server = servers.make_nosec_server()
    file_server_thread = _make_file_server_thread("coap")
    file_server_thread.start()

    package = _build_package(_payload(128))

    try:
        with app_spawner.spawn_app() as app:
            _register(app, server)

            with file_server_thread.file_server as file_server:
                file_server.set_resource(FIRMWARE_PATH, package)
                firmware_uri = file_server.get_resource_uri(FIRMWARE_PATH)

            # The first entry starts a Pull download. The second entry targets
            # a non-existent Firmware Update Object instance, so the whole
            # Write Composite transaction fails.
            write = msgs.Lwm2mWriteComposite(
                format=ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                content=CBOR.serialize([
                    {
                        SenmlLabel.NAME: FW_PACKAGE_URI,
                        SenmlLabel.STRING: firmware_uri,
                    },
                    {
                        SenmlLabel.NAME: "/5/1/1",
                        SenmlLabel.STRING: firmware_uri,
                    },
                ]))

            server.send(write)
            utils.assert_msg_equal(
                msgs.Lwm2mErrorResponse.matching(write)(
                    code=coap.Code.RES_NOT_FOUND),
                server.recv())

            # uri_write_handler() was called for the first entry, but the
            # subsequent transaction failure must abort that download.
            assert _read_int_resource(server, FW_STATE) == STATE_IDLE
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_CONNECTION_LOST

            # Verify that transaction cleanup left the object and downloader
            # ready for another Pull transfer.
            lwm2m_ops.write(server, FW_PACKAGE_URI, firmware_uri)

            _wait_until_resource_equals(
                server, FW_STATE, STATE_DOWNLOADED)
            assert _read_int_resource(
                server, FW_UPDATE_RESULT) == RESULT_INITIAL
    finally:
        file_server_thread.join()
