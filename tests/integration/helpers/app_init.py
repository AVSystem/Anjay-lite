# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

from enum import Enum

from .certs import CertificateCredentials


DEFAULT_ENDPOINT = "test-endpoint"
DEFAULT_LIFETIME = 100
DEFAULT_PSK_IDENTITY = "test-identity"
DEFAULT_PSK_KEY = "test-key"


class AppSecurity(Enum):
    NOSEC = "nosec"
    PSK = "psk"
    CERT = "cert"


def _init_app(app,
              server,
              *,
              security: AppSecurity,
              security_config=None,
              endpoint=DEFAULT_ENDPOINT,
              lifetime=None,
              bootstrap_server=False,
              communication_retry=None,
              udp_tx_params=None,
              bootstrap_config=None,
              trust_store=None,
              extra_config=None):
    server_config = {
        "uri": (f"{'coap' if security == AppSecurity.NOSEC else 'coaps'}"
                f"://127.0.0.1:{server.get_listen_port()}"),
        "security": {
            "kind": security.value,
            **(security_config or {}),
        },
    }

    if lifetime is not None:
        server_config["lifetime"] = lifetime
    if bootstrap_server:
        server_config["bootstrap"] = True
    if communication_retry is not None:
        server_config["communication_retry"] = communication_retry

    config = {
        **(extra_config or {}),
        "endpoint": endpoint,
        "servers": [server_config],
    }

    if udp_tx_params is not None:
        config["udp_tx_params"] = udp_tx_params
    if bootstrap_config is not None:
        config["bootstrap_config"] = bootstrap_config
    if trust_store is not None:
        config["trust_store"] = trust_store

    assert app.rpc.call("init", config) == 0


def init_app_with_nosec_server(app,
                               server,
                               *,
                               endpoint=DEFAULT_ENDPOINT,
                               lifetime=None,
                               bootstrap_server=False,
                               communication_retry=None,
                               udp_tx_params=None,
                               bootstrap_config=None,
                               extra_config=None):
    _init_app(
        app,
        server,
        security=AppSecurity.NOSEC,
        endpoint=endpoint,
        lifetime=lifetime,
        bootstrap_server=bootstrap_server,
        communication_retry=communication_retry,
        udp_tx_params=udp_tx_params,
        bootstrap_config=bootstrap_config,
        extra_config=extra_config)


def init_app_with_psk_server(app,
                             server,
                             *,
                             endpoint=DEFAULT_ENDPOINT,
                             psk_identity=DEFAULT_PSK_IDENTITY,
                             psk_key=DEFAULT_PSK_KEY,
                             lifetime=DEFAULT_LIFETIME,
                             bootstrap_server=False,
                             communication_retry=None,
                             udp_tx_params=None,
                             bootstrap_config=None,
                             extra_config=None):
    _init_app(
        app,
        server,
        security=AppSecurity.PSK,
        security_config={
            "psk_identity": psk_identity,
            "psk_key": psk_key,
        },
        endpoint=endpoint,
        lifetime=lifetime,
        bootstrap_server=bootstrap_server,
        communication_retry=communication_retry,
        udp_tx_params=udp_tx_params,
        bootstrap_config=bootstrap_config,
        extra_config=extra_config)


def init_app_with_cert_server(app,
                              server,
                              credentials: CertificateCredentials,
                              *,
                              endpoint=DEFAULT_ENDPOINT,
                              lifetime=DEFAULT_LIFETIME,
                              with_anjay_server_public_key=True,
                              server_name_indication=None,
                              certificate_usage=None,
                              bootstrap_server=False,
                              communication_retry=None,
                              udp_tx_params=None,
                              bootstrap_config=None,
                              trust_store=None,
                              extra_config=None):
    security_config = {
        "client_cert_path": str(credentials.anjay_client_cert),
        "client_key_path": str(credentials.anjay_client_private_key),
    }
    if with_anjay_server_public_key:
        security_config["server_public_key_path"] = str(
            credentials.anjay_server_public_key)
    if server_name_indication:
        security_config["server_name_indication"] = server_name_indication
    if certificate_usage is not None:
        security_config["certificate_usage"] = certificate_usage

    _init_app(
        app,
        server,
        security=AppSecurity.CERT,
        security_config=security_config,
        endpoint=endpoint,
        lifetime=lifetime,
        bootstrap_server=bootstrap_server,
        communication_retry=communication_retry,
        udp_tx_params=udp_tx_params,
        bootstrap_config=bootstrap_config,
        trust_store=trust_store,
        extra_config=extra_config)
