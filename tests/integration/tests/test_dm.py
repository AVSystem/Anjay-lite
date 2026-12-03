# Copyright 2023-2026 AVSystem <avsystem@avsystem.com>
# AVSystem Anjay Lite LwM2M SDK
# All rights reserved.
#
# Licensed under AVSystem Anjay Lite LwM2M Client SDK - Non-Commercial License.
# See the attached LICENSE file for details.

from framework_tools.lwm2m.server import coap
import framework_tools.lwm2m.messages as msgs
from framework_tools.lwm2m.senml_cbor import CBOR, SenmlLabel
from framework_tools.lwm2m.tlv import TLV

from helpers import app_init, lwm2m_ops, servers

import cbor2
import json
import pytest
import utils
import random
import string
from enum import IntEnum
from collections import namedtuple

LIFETIME = 100


def _write_and_read(server, path, format, content, update=False):
    lwm2m_ops.write(
        server, path, content, format=format, update=update)

    lwm2m_ops.read(server, path, format, content)


def test_write_and_read_on_different_path_deep(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # resource instance
        _write_and_read(server, "/1234/0/2/0",
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([{SenmlLabel.BASE_NAME: "/1234/0/2/0", SenmlLabel.VALUE: 2}]))

        # resource
        _write_and_read(server, "/1/0/5",
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([{SenmlLabel.BASE_NAME: "/1/0/5", SenmlLabel.VALUE: 2}]))

        # instance
        lwm2m_ops.write(server, "/1234/0",
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([{SenmlLabel.BASE_NAME: "/1234/0", SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 2},
                                                {SenmlLabel.NAME: "/3", SenmlLabel.VALUE: 2.1}]))

        lwm2m_ops.read(server, "/1234/0",
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=CBOR.serialize([{SenmlLabel.BASE_NAME: "/1234/0", SenmlLabel.NAME: "/0", SenmlLabel.VALUE: 0.0},
                                               {SenmlLabel.NAME: "/1",
                                                SenmlLabel.STRING: "first"},
                                               {SenmlLabel.NAME: "/2/0",
                                                SenmlLabel.VALUE: 2},
                                               {SenmlLabel.NAME: "/4", SenmlLabel.STRING: ""}]))

        # object

        # write operation cannot be performe on Object

        lwm2m_ops.read(server, '/1234',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=CBOR.serialize([
                           {SenmlLabel.BASE_NAME: "/1234",
                            SenmlLabel.NAME: "/0/0", SenmlLabel.VALUE: 0.0},
                           {SenmlLabel.NAME: "/0/1", SenmlLabel.STRING: "first"},
                           {SenmlLabel.NAME: "/0/2/0", SenmlLabel.VALUE: 2},
                           {SenmlLabel.NAME: "/0/4", SenmlLabel.STRING: ""},
                           {SenmlLabel.NAME: "/1/0", SenmlLabel.VALUE: 1.0},
                           {SenmlLabel.NAME: "/1/1", SenmlLabel.STRING: "second"},
                           {SenmlLabel.NAME: "/1/2/0", SenmlLabel.VALUE: 0},
                           {SenmlLabel.NAME: "/1/4", SenmlLabel.STRING: ""},
                           {SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 2.0},
                           {SenmlLabel.NAME: "/2/1", SenmlLabel.STRING: "third"},
                           {SenmlLabel.NAME: "/2/2/0", SenmlLabel.VALUE: 0},
                           {SenmlLabel.NAME: "/2/4", SenmlLabel.STRING: ""}
                       ]))


def test_write_to_non_existing_resource_on_instance_depth(app_spawner):
    server = servers.make_nosec_server()

    class Position(IntEnum):
        BEGINNING = 0
        MIDDLE = 1
        END = 2

    def write_to_non_existing_resource_and_read(format, unexisting_entry, position):
        floating_value = random.uniform(0, 10000)
        integer_value = random.randint(0, 10000)

        if format == coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR:
            content = [{SenmlLabel.NAME: "/1234/0/3",
                        SenmlLabel.VALUE: floating_value},
                       {SenmlLabel.NAME: "/1234/0/2/0",
                        SenmlLabel.VALUE: integer_value}]
            content.insert(int(position), unexisting_entry)
            payload = CBOR.serialize(content)
        elif format == coap.ContentFormat.APPLICATION_LWM2M_TLV:
            content = [TLV.make_multires(2, [(0, integer_value)]),
                       TLV.make_resource(3, floating_value)]
            content.insert(int(position), unexisting_entry)
            payload = b''.join(entry.serialize() for entry in content)
        elif format == coap.ContentFormat.APPLICATION_LWM2M_CBOR:
            content = [(2, {0: integer_value}), (3, floating_value)]
            content.insert(int(position), unexisting_entry)
            payload = cbor2.dumps({(1234, 0): dict(content)})
        else:
            raise ValueError(f"Unsupported content format: {format}")

        lwm2m_ops.write(server, "/1234/0",
                        format=format, content=payload)

        # verify that existing resource instance has been updated
        lwm2m_ops.read(server, "/1234/0/2/0",
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=CBOR.serialize([{SenmlLabel.BASE_NAME: "/1234/0/2/0",
                                                SenmlLabel.VALUE: integer_value}]))

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # APPLICATION_LWM2M_SENML_CBOR Senml Label: String, CBOR Major Type: Text String
        # non-existent resource at the beginning
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            unexisting_entry={
                SenmlLabel.NAME: "/1234/0/8888", SenmlLabel.STRING: "hehe"
            },
            position=Position.BEGINNING)

        # APPLICATION_LWM2M_SENML_CBOR Senml Label: Opaque, CBOR Major Type: Byte String
        # non-existent resource in the middle
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            unexisting_entry={
                SenmlLabel.NAME: "/1234/0/8888", SenmlLabel.OPAQUE: b"hehe"
            },
            position=Position.MIDDLE)

        # APPLICATION_LWM2M_SENML_CBOR Senml Label: Value, CBOR Major Type: Unsigned Integer
        # non-existent resource at the end
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            unexisting_entry={
                SenmlLabel.NAME: "/1234/0/8888", SenmlLabel.VALUE: 5
            },
            position=Position.END)

        # APPLICATION_LWM2M_SENML_CBOR Senml Label: Value, CBOR Major Type: Negative Integer
        # non-existent resource at the beginning
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            unexisting_entry={
                SenmlLabel.NAME: "/1234/0/8888", SenmlLabel.VALUE: -5
            },
            position=Position.BEGINNING)

        # APPLICATION_LWM2M_SENML_CBOR Senml Label: Value, CBOR Major Type: Double-precision Floating-Point
        # non-existent resource in the middle
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            unexisting_entry={
                SenmlLabel.NAME: "/1234/0/8888", SenmlLabel.VALUE: 21.37
            },
            position=Position.MIDDLE)

        # APPLICATION_LWM2M_SENML_CBOR Senml Label: Value, CBOR Major Type: Single-precision Floating-Point
        # non-existent resource at the end
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            unexisting_entry={
                SenmlLabel.NAME: "/1234/0/8888", SenmlLabel.VALUE: 100000.5
            },
            position=Position.END)

        # APPLICATION_LWM2M_SENML_CBOR Senml Label: Bool, CBOR Major Type: Bool
        # non-existent resource at the beginning
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            unexisting_entry={
                SenmlLabel.NAME: "/1234/0/8888", SenmlLabel.BOOL: True
            },
            position=Position.BEGINNING)

        # APPLICATION_LWM2M_SENML_CBOR Senml Label: OBJLNK, CBOR Major Type: String
        # non-existent resource in the middle
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
            unexisting_entry={
                SenmlLabel.NAME: "/1234/0/8888", SenmlLabel.OBJLNK: "21:37"
            },
            position=Position.MIDDLE)

        # APPLICATION_LWM2M_TLV
        # non-existent resource at the end
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_TLV,
            unexisting_entry=TLV.make_resource(8888, 21.37),
            position=Position.END)

        # APPLICATION_LWM2M_TLV
        # non-existent resource at the beginning
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_TLV,
            unexisting_entry=TLV.make_resource(8888, "hehe"),
            position=Position.BEGINNING)

        # APPLICATION_LWM2M_TLV
        # non-existent resource in the middle
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_TLV,
            unexisting_entry=TLV.make_resource(8888, 3),
            position=Position.MIDDLE)

        # APPLICATION_LWM2M_TLV
        # non-existent resource at the end
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_TLV,
            unexisting_entry=TLV.make_resource(8888, -5),
            position=Position.END)

        # APPLICATION_LWM2M_CBOR, CBOR Major Type: Text String
        # non-existent resource at the beginning
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
            unexisting_entry=(8888, "hehe"),
            position=Position.BEGINNING)

        # APPLICATION_LWM2M_CBOR, CBOR Major Type: Byte String
        # non-existent resource in the middle
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
            unexisting_entry=(8888, b"hehe"),
            position=Position.MIDDLE)

        # APPLICATION_LWM2M_CBOR, CBOR Major Type: Unsigned Integer
        # non-existent resource at the end
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
            unexisting_entry=(8888, 5),
            position=Position.END)

        # APPLICATION_LWM2M_CBOR, CBOR Major Type: Negative Integer
        # non-existent resource at the beginning
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
            unexisting_entry=(8888, -5),
            position=Position.BEGINNING)

        # APPLICATION_LWM2M_CBOR, CBOR Major Type: Double-precision Floating-Point
        # non-existent resource in the middle
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
            unexisting_entry=(8888, 21.37),
            position=Position.MIDDLE)

        # APPLICATION_LWM2M_CBOR, CBOR Major Type: Single-precision Floating-Point
        # non-existent resource at the end
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
            unexisting_entry=(8888, 100000.5),
            position=Position.END)

        # APPLICATION_LWM2M_CBOR, CBOR Major Type: Bool
        # non-existent resource at the beginning
        write_to_non_existing_resource_and_read(
            format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
            unexisting_entry=(8888, True),
            position=Position.BEGINNING)

        # Write with only one resource, bool
        lwm2m_ops.write(server, "/1234/0",
                        format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
                        content=cbor2.dumps({(1234, 0): {8888: True}}))

        # Write with only one resource, string
        lwm2m_ops.write(server, "/1234/0",
                        format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
                        content=cbor2.dumps({(1234, 0): {8888: "hehe"}}))

        # Write with only one resource, numeric value
        lwm2m_ops.write(server, "/1234/0",
                        format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
                        content=cbor2.dumps({(1234, 0): {8888: 100}}))


def test_read_all_existing_content_formats(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        lwm2m_ops.read(server, "/1/0/5",
                       options=[coap.Option.ACCEPT(coap.ContentFormat.TEXT_PLAIN),
                                coap.Option.ACCEPT(
                                    coap.ContentFormat.APPLICATION_LINK),
                                coap.Option.ACCEPT(
                           coap.ContentFormat.APPLICATION_OCTET_STREAM),
                           coap.Option.ACCEPT(
                           coap.ContentFormat.APPLICATION_LWM2M_TLV),
                           coap.Option.ACCEPT(
                           coap.ContentFormat.APPLICATION_LWM2M_JSON),
                           coap.Option.ACCEPT(
                               coap.ContentFormat.APPLICATION_CBOR),
                           coap.Option.ACCEPT(
                           coap.ContentFormat.APPLICATION_LWM2M_SENML_JSON),
                           coap.Option.ACCEPT(
                           coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR),
                           coap.Option.ACCEPT(
                           coap.ContentFormat.APPLICATION_LWM2M_CBOR),
                           coap.Option.ACCEPT(
                           coap.ContentFormat.APPLICATION_LWM2M_SENML_ETCH_JSON),
                           coap.Option.ACCEPT(coap.ContentFormat.APPLICATION_LWM2M_SENML_ETCH_CBOR)],
                       content=b'86400')


def test_write_and_read_resource_different_content_formats(app_spawner):
    PATH_TO_DISABLE_TIMEOUT = "/1/0/5"
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        _write_and_read(server, PATH_TO_DISABLE_TIMEOUT,
                        format=coap.ContentFormat.TEXT_PLAIN, content=b'10')

        lwm2m_ops.write(server, PATH_TO_DISABLE_TIMEOUT,
                        format=coap.ContentFormat.APPLICATION_LWM2M_TLV, content=TLV.make_resource(5, 20).serialize())

        # TLV can be decoded, but Anjay cannot encode its own messages in this content format
        lwm2m_ops.read(server, PATH_TO_DISABLE_TIMEOUT,
                       format=coap.ContentFormat.TEXT_PLAIN, content=b'20')

        _write_and_read(server, PATH_TO_DISABLE_TIMEOUT,
                        format=coap.ContentFormat.APPLICATION_CBOR,
                        content=cbor2.dumps(30))

        _write_and_read(server, PATH_TO_DISABLE_TIMEOUT,
                        format=coap.ContentFormat.APPLICATION_LWM2M_CBOR,
                        content=cbor2.dumps({1: {0: {5: 40}}}, indefinite_containers=True))

        _write_and_read(server, PATH_TO_DISABLE_TIMEOUT,
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([{SenmlLabel.BASE_NAME: "/1/0/5", SenmlLabel.VALUE: 50}]))

        _write_and_read(server, PATH_TO_DISABLE_TIMEOUT,
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_ETCH_CBOR,
                        content=CBOR.serialize([{SenmlLabel.BASE_NAME: "/1/0/5", SenmlLabel.VALUE: 60}]))


@pytest.mark.parametrize("format", [
    coap.ContentFormat.APPLICATION_CBOR,
    coap.ContentFormat.APPLICATION_LWM2M_CBOR,
    coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
], ids=["cbor", "lwm2m_cbor", "senml_cbor"])
def test_write_and_read_current_time(app_spawner, format):
    path = "/3/0/13"

    def serialize(value):
        if format == coap.ContentFormat.APPLICATION_CBOR:
            return cbor2.dumps(value)
        if format == coap.ContentFormat.APPLICATION_LWM2M_CBOR:
            return cbor2.dumps({3: {0: {13: value}}},
                               indefinite_containers=True)
        return CBOR.serialize([
            {SenmlLabel.BASE_NAME: path, SenmlLabel.VALUE: value}])

    server = servers.make_nosec_server()
    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # Write and Read with tag 1.
        tagged_time = cbor2.CBORTag(1, 1794435742)
        lwm2m_ops.write(server, path, format=format,
                        content=serialize(tagged_time))
        lwm2m_ops.read(server, path, format=format,
                       content=serialize(tagged_time))

        # Write without a tag; Read still returns tag 1.
        timestamp = 1794435743
        lwm2m_ops.write(server, path, format=format,
                        content=serialize(timestamp))
        lwm2m_ops.read(server, path, format=format,
                       content=serialize(cbor2.CBORTag(1, timestamp)))


def test_write_empty_string_plaintext(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # Write the initial value.
        lwm2m_ops.write(server,
                        "/1234/0/4",
                        format=coap.ContentFormat.TEXT_PLAIN,
                        content=b"ddD")
        # Verify the initial value.
        lwm2m_ops.read(server,
                       "/1234/0/4",
                       format=coap.ContentFormat.TEXT_PLAIN,
                       content=b"ddD")
        # An empty Plain Text payload represents an empty string.
        lwm2m_ops.write(server,
                        "/1234/0/4",
                        format=coap.ContentFormat.TEXT_PLAIN,
                        content=b"")
        # Verify that the previous value has been replaced.
        lwm2m_ops.read(server,
                       "/1234/0/4",
                       format=coap.ContentFormat.TEXT_PLAIN,
                       content=b"")


def test_write_and_read_resource_unsupported_content_format(app_spawner):
    PATH_TO_DISABLE_TIMEOUT = "/1/0/5"
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        lwm2m_ops.write(server, PATH_TO_DISABLE_TIMEOUT,
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_JSON,
                        content=json.dumps({'n': '/1/0/5', 'v': 70}), error_code=coap.Code.RES_UNSUPPORTED_CONTENT_FORMAT)

        lwm2m_ops.read(server, PATH_TO_DISABLE_TIMEOUT,
                       format=coap.ContentFormat.APPLICATION_LWM2M_TLV,
                       error_code=coap.Code.RES_NOT_ACCEPTABLE)


def test_write_and_read_resource_unexisting_path(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        lwm2m_ops.write(server, '/1/0/56',
                        format=coap.ContentFormat.TEXT_PLAIN,
                        content=b'80', error_code=coap.Code.RES_NOT_FOUND),

        lwm2m_ops.read(server, '/1/0/56',
                       format=coap.ContentFormat.APPLICATION_LWM2M_TLV,
                       error_code=coap.Code.RES_NOT_FOUND)


def test_read_write_on_unsupported_resources(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        lwm2m_ops.write(server, '/1234/0/0',
                        format=coap.ContentFormat.TEXT_PLAIN,
                        content=b'2.1', error_code=coap.Code.RES_METHOD_NOT_ALLOWED),

        lwm2m_ops.read(server, '/1234/0/3',
                       format=coap.ContentFormat.APPLICATION_LWM2M_TLV,
                       error_code=coap.Code.RES_METHOD_NOT_ALLOWED)


def test_write_resource_instances(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # write to resource instance
        _write_and_read(server, '/1234/0/2/0',
                        format=coap.ContentFormat.TEXT_PLAIN, content=b'7')

        # write to resource instance with create (without removing already existing resource instances)
        lwm2m_ops.write(server, '/1234/0',
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([
                            {SenmlLabel.BASE_NAME: "/1234/0/2/2137",
                                SenmlLabel.VALUE: 12},
                        ]), update=True)

        # check updated content
        lwm2m_ops.read(server, '/1234/0/2',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=CBOR.serialize([
                           {SenmlLabel.BASE_NAME: "/1234/0/2",
                            SenmlLabel.NAME: "/0", SenmlLabel.VALUE: 7},
                           {SenmlLabel.NAME: "/2137", SenmlLabel.VALUE: 12},
                       ]))

        # write to resource instance with create (with removing already existing resource instances)
        lwm2m_ops.write(server, '/1234/0',
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([
                            {SenmlLabel.NAME: "/1234/0/2/6666",
                                SenmlLabel.VALUE: 38},
                        ]))

        # check updated content
        lwm2m_ops.read(server, '/1234/0/2',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=CBOR.serialize([
                           {SenmlLabel.BASE_NAME: "/1234/0/2",
                            SenmlLabel.NAME: "/6666", SenmlLabel.VALUE: 38}
                       ]))

        # write too many resurce instances
        lwm2m_ops.write(server, '/1234/0',
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([
                            {SenmlLabel.NAME: "/1234/0/2/6666",
                                SenmlLabel.VALUE: 38},
                            {SenmlLabel.NAME: "/1234/0/2/6767",
                                SenmlLabel.VALUE: 39},
                            {SenmlLabel.NAME: "/1234/0/2/6969",
                                SenmlLabel.VALUE: 40},
                        ]), error_code=coap.Code.RES_INTERNAL_SERVER_ERROR)

        # check that other instances are untouched
        lwm2m_ops.read(server, '/1234',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=CBOR.serialize([
                           {SenmlLabel.BASE_NAME: "/1234",
                            SenmlLabel.NAME: "/0/0", SenmlLabel.VALUE: 0.0},
                           {SenmlLabel.NAME: "/0/1", SenmlLabel.STRING: "first"},
                           {SenmlLabel.NAME: "/0/2/6666", SenmlLabel.VALUE: 38},
                           {SenmlLabel.NAME: "/0/4", SenmlLabel.STRING: ""},
                           {SenmlLabel.NAME: "/1/0", SenmlLabel.VALUE: 1.0},
                           {SenmlLabel.NAME: "/1/1", SenmlLabel.STRING: "second"},
                           {SenmlLabel.NAME: "/1/2/0", SenmlLabel.VALUE: 0},
                           {SenmlLabel.NAME: "/1/4", SenmlLabel.STRING: ""},
                           {SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 2.0},
                           {SenmlLabel.NAME: "/2/1", SenmlLabel.STRING: "third"},
                           {SenmlLabel.NAME: "/2/2/0", SenmlLabel.VALUE: 0},
                           {SenmlLabel.NAME: "/2/4", SenmlLabel.STRING: ""}
                       ]))


def test_write_to_the_server_on_instance_level(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        lwm2m_ops.write(server, "/1/0",
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([{SenmlLabel.BASE_NAME: "/1/0", SenmlLabel.NAME: "/1",
                                                 SenmlLabel.VALUE: 100},
                                                {SenmlLabel.NAME: "/7",
                                                 SenmlLabel.STRING: 'U'}
                                                ]))


def _read_composite(server, paths, format, content=None, error_code=None):
    read_composite = msgs.Lwm2mReadComposite(paths, accept=format)
    server.send(read_composite)
    if error_code is None:
        utils.assert_msg_equal(
            msgs.Lwm2mContent.matching(read_composite)(content=content),
            server.recv())
    else:
        utils.assert_msg_equal(
            msgs.Lwm2mErrorResponse.matching(read_composite)(code=error_code),
            server.recv())


def _write_composite(server, format, content, error_code=None):
    write_composite = msgs.Lwm2mWriteComposite(format=format, content=content)
    server.send(write_composite)
    if error_code is None:
        utils.assert_msg_equal(
            msgs.Lwm2mChanged.matching(write_composite)(), server.recv())
    else:
        utils.assert_msg_equal(
            msgs.Lwm2mErrorResponse.matching(write_composite)(code=error_code),
            server.recv())


def test_read_composite(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # read from two different resources
        _read_composite(server, ['/1/0/1', '/1234/0/0'],
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([
                            {SenmlLabel.NAME: "/1/0/1", SenmlLabel.VALUE: 100},
                            {SenmlLabel.NAME: "/1234/0/0", SenmlLabel.VALUE: 0.0}
                        ]))

        # read from existing and not existing resource
        _read_composite(server, ['/1/0/1', '/1244/23/34'],
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([
                            {SenmlLabel.NAME: "/1/0/1", SenmlLabel.VALUE: 100},
                        ]))

        # more records than ANJ_DM_MAX_COMP_READ_ENTRIES
        _read_composite(server, ['/1/0/1', '/1/0/2', '/1/0/3', '/1/0/5', '/1/0/6', "/1234/0/0"],
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        error_code=coap.Code.RES_INTERNAL_SERVER_ERROR)


def test_write_composite(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # Write to two resources
        _write_composite(server,
                         format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                         content=CBOR.serialize([
                             {SenmlLabel.NAME: "/1/0/5", SenmlLabel.VALUE: 7312},
                             {SenmlLabel.NAME: "/1234/0/2/0", SenmlLabel.VALUE: 200}
                         ]))

        # check updated content
        _read_composite(server, ['/1/0/5', '/1234/0/2/0'],
                        format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                        content=CBOR.serialize([
                            {SenmlLabel.NAME: "/1/0/5", SenmlLabel.VALUE: 7312},
                            {SenmlLabel.NAME: "/1234/0/2/0", SenmlLabel.VALUE: 200}
                        ]))

        # Write to one existing and one non-existing resource
        _write_composite(server,
                         format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                         content=CBOR.serialize([
                             {SenmlLabel.NAME: "/1/0/5", SenmlLabel.VALUE: 4567},
                             {SenmlLabel.NAME: "/3/0/15", SenmlLabel.VALUE: 200.0}
                         ]), error_code=coap.Code.RES_NOT_FOUND)
        # TODO anjay behavior depends on senml type
        _write_composite(server,
                         format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                         content=CBOR.serialize([
                             {SenmlLabel.NAME: "/1/0/5", SenmlLabel.VALUE: 4567},
                             {SenmlLabel.NAME: "/3/0/15",
                                 SenmlLabel.STRING: "hehe"}
                         ]))


def test_create(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # third object instance doesn't exist
        lwm2m_ops.read(server, '/1234/3',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       error_code=coap.Code.RES_NOT_FOUND)

        # create without payload
        lwm2m_ops.create(server, '/1234')

        # now third object instance exists
        lwm2m_ops.read(server, '/1234/3',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=CBOR.serialize([
                           {SenmlLabel.BASE_NAME: "/1234/3",
                            SenmlLabel.NAME: "/0", SenmlLabel.VALUE: 3.0},
                           {SenmlLabel.NAME: "/1", SenmlLabel.STRING: 'fourth'},
                           {SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 0},
                           {SenmlLabel.NAME: "/4", SenmlLabel.STRING: ""}
                       ]))

        # fifth object instance doesn't exist
        lwm2m_ops.read(server, '/1234/5',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       error_code=coap.Code.RES_NOT_FOUND)

        # create with payload
        lwm2m_ops.create(server, '/1234',
                         format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                         content=CBOR.serialize([
                             {SenmlLabel.BASE_NAME: "/1234/5",
                              SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 100},
                             {SenmlLabel.NAME: "/2/1", SenmlLabel.VALUE: 200}
                         ]))

        # now fifth object instance exists
        fifth_object_state = CBOR.serialize([
            {SenmlLabel.BASE_NAME: "/1234/5",
                SenmlLabel.NAME: "/0", SenmlLabel.VALUE: 5.0},
            {SenmlLabel.NAME: "/1", SenmlLabel.STRING: 'sixth'},
            {SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 100},
            {SenmlLabel.NAME: "/2/1", SenmlLabel.VALUE: 200},
            {SenmlLabel.NAME: "/4", SenmlLabel.STRING: ""}
        ])
        lwm2m_ops.read(server, '/1234/5',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=fifth_object_state)

        # try to create already existing instance
        lwm2m_ops.create(server, '/1234',
                         format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                         content=CBOR.serialize([
                             {SenmlLabel.BASE_NAME: "/1234/5",
                              SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 500}
                         ]), error_code=coap.Code.RES_BAD_REQUEST)

        # instance stay unchanged
        lwm2m_ops.read(server, '/1234/5',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=fifth_object_state)

        # create with payload, too many resource instances
        lwm2m_ops.create(server, '/1234',
                         format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                         content=CBOR.serialize([
                             {SenmlLabel.BASE_NAME: "/1234/6",
                              SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 100},
                             {SenmlLabel.NAME: "/2/1", SenmlLabel.VALUE: 200},
                             {SenmlLabel.NAME: "/2/2", SenmlLabel.VALUE: 300}
                         ]), error_code=coap.Code.RES_INTERNAL_SERVER_ERROR)

        # create without payload, try to create too many instances
        lwm2m_ops.create(server, '/1234')
        lwm2m_ops.create(
            server, '/1234', error_code=coap.Code.RES_INTERNAL_SERVER_ERROR)


def test_delete(app_spawner):
    server = servers.make_nosec_server()

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_nosec_server(
            app, server, lifetime=LIFETIME)
        lwm2m_ops.handle_register(server)

        # second object instance exists
        lwm2m_ops.read(server, '/1234/2',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       content=CBOR.serialize([
                           {SenmlLabel.BASE_NAME: "/1234/2",
                            SenmlLabel.NAME: "/0", SenmlLabel.VALUE: 2.0},
                           {SenmlLabel.NAME: "/1", SenmlLabel.STRING: 'third'},
                           {SenmlLabel.NAME: "/2/0", SenmlLabel.VALUE: 0},
                           {SenmlLabel.NAME: "/4", SenmlLabel.STRING: ""}
                       ]))

        # delete resource instance
        lwm2m_ops.delete(server, '/1234/2/2/0')

        # zeroth resource instance doesn't exist
        lwm2m_ops.read(server, '/1234/2/2/0',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       error_code=coap.Code.RES_NOT_FOUND)

        # delete non-existing object instance
        lwm2m_ops.delete(server, '/1234/2/2/0',
                         error_code=coap.Code.RES_NOT_FOUND)

        # delete object instance
        lwm2m_ops.delete(server, '/1234/2')

        # second object instance doesn't exist
        lwm2m_ops.read(server, '/1234/2',
                       format=coap.ContentFormat.APPLICATION_LWM2M_SENML_CBOR,
                       error_code=coap.Code.RES_NOT_FOUND)

        # delete non-existing object instance
        lwm2m_ops.delete(server, '/1234/2', error_code=coap.Code.RES_NOT_FOUND)


def test_dtls_blockwise(app_spawner):
    server = servers.make_psk_server()
    A_LOT = 10000
    A_LOT_OF_STUFF = b''.join([random.choice(
        string.ascii_letters + string.digits).encode('ascii') for _ in range(A_LOT)])
    BLOCK_SIZE = 1024
    PATH = "/1234/0/4"

    Chunk = namedtuple('Chunk', ('idx', 'size', 'content'))

    def equal_chunk_splitter(chunk_size):
        def split(data):
            return (Chunk(idx, chunk_size, chunk)
                    for idx, chunk in enumerate(data[i:i + chunk_size]
                                                for i in range(0, len(data), chunk_size)))

        return split

    def packets_from_chunks(chunks, path=None,
                            format=coap.ContentFormat.TEXT_PLAIN):
        for idx, chunk in enumerate(chunks):
            has_more = (idx != len(chunks) - 1)

            options = ([coap.Option.CONTENT_FORMAT(format),
                        coap.Option.BLOCK1(seq_num=chunk.idx, has_more=has_more, block_size=chunk.size)])

            yield msgs.Lwm2mWrite(path=path, options=options, content=chunk.content)

    def assertBlockResponse(response, seq_num, has_more, block_size):
        assert response.get_options(coap.Option.BLOCK2)[
            0].has_more() == has_more
        assert response.get_options(coap.Option.BLOCK2)[0].seq_num() == seq_num
        assert response.get_options(coap.Option.BLOCK2)[
            0].block_size() == block_size

    def read_bytes(server, path, seq_num=None, block_size=None):
        opts = [coap.Option.BLOCK2(seq_num=seq_num, has_more=0, block_size=block_size)] \
            if seq_num is not None and block_size else []

        return lwm2m_ops.read(server, path, coap.ContentFormat.TEXT_PLAIN, options=opts)

    with app_spawner.spawn_app() as app:
        app_init.init_app_with_psk_server(app, server)
        lwm2m_ops.handle_register(server)

        # write long string to the resource
        chunks = list(equal_chunk_splitter(BLOCK_SIZE)(A_LOT_OF_STUFF))
        packets = list(packets_from_chunks(chunks, path=PATH))
        for packet in packets:
            server.send(packet)
            res = server.recv()
            if packet is packets[-1]:
                utils.assert_msg_equal(
                    msgs.Lwm2mChanged.matching(packet)(), res)
            else:
                utils.assert_msg_equal(
                    msgs.Lwm2mContinue.matching(packet)(), res)

        # read the same string
        data = b''
        block_size = BLOCK_SIZE
        seq_num = 0
        response = read_bytes(server, path=PATH, seq_num=None, block_size=None)
        assertBlockResponse(response, seq_num=seq_num,
                            has_more=True, block_size=block_size)
        data += response.content
        for seq_num in range(1, len(packets)):
            response = read_bytes(
                server, path=PATH, seq_num=seq_num, block_size=block_size)
            assertBlockResponse(response, seq_num=seq_num, has_more=seq_num != (
                len(packets) - 1), block_size=block_size)
            data += response.content

        assert data == A_LOT_OF_STUFF
