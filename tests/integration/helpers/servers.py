# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

from framework_tools.lwm2m.server import Lwm2mServer, coap
from framework_tools.lwm2m.coap.transport import Transport
from framework_tools.lwm2m.coap.server_with_proxy import *

from .certs import CertificateCredentials
from .app_init import DEFAULT_PSK_IDENTITY, DEFAULT_PSK_KEY

DEFAULT_CONNECTION_ID = "something"

def get_server_uri(server):
    if server.security_mode() == "nosec":
        return f'coap://127.0.0.1:{server.get_listen_port()}'
    else:
        return f'coaps://127.0.0.1:{server.get_listen_port()}'

def make_nosec_server():
    return Lwm2mServer(coap.Server(transport=Transport.UDP))

def make_psk_server(psk_identity=DEFAULT_PSK_IDENTITY,
                     psk_key=DEFAULT_PSK_KEY,
                     connection_id=DEFAULT_CONNECTION_ID,
                     with_proxy=False):
    server_support_cid = len(connection_id) != 0
    if with_proxy:
        return Lwm2mServer(CoapServerWithProxy(
            psk_identity=psk_identity,
            psk_key=psk_key,
            connection_id=connection_id,
            server_support_cid=server_support_cid
        ))
    else:
        return Lwm2mServer(coap.TlsServer(
            psk_identity=psk_identity,
            psk_key=psk_key,
            connection_id=connection_id,
            server_support_cid=server_support_cid,
            transport=Transport.UDP
        ))

def make_cert_server(credentials: CertificateCredentials):
    return Lwm2mServer(coap.TlsServer(
        ca_file=str(credentials.dtls_server_client_ca),
        crt_file=str(credentials.dtls_server_cert_chain),
        key_file=str(credentials.dtls_server_private_key),
        transport=Transport.UDP
    ))
