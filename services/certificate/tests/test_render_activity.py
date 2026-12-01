"""Signer read-only counters; unchanged signing defaults and no key exposure."""
from __future__ import annotations

import json
import socket
from unittest.mock import MagicMock

import grpc
import pytest
from google.protobuf import empty_pb2, wrappers_pb2

from hms_certificate.config import Settings
from hms_certificate.proto import certificate_pb2 as pb
from hms_certificate.server import build_server
from hms_certificate.service import CertificateEngineServicer, RenderActivity


def test_accounting_tracks_active_calls_and_generations() -> None:
    activity = RenderActivity()
    original = activity.snapshot()
    assert original["active_render_calls"] == 0
    activity.begin()
    assert activity.snapshot()["active_render_calls"] == 1
    activity.finish()
    final = activity.snapshot()
    assert final["active_render_calls"] == 0
    assert final["render_started"] == final["render_finished"] == 1
    assert final["server_generation"] == original["server_generation"]


def test_invalid_rpc_abort_still_clears_render_inflight() -> None:
    engine = CertificateEngineServicer(
        Settings(signing_enabled=False, dev_autogenerate_signer=False),
    )
    context = MagicMock()
    context.abort.side_effect = RuntimeError("test-aborted")
    with pytest.raises(RuntimeError, match="test-aborted"):
        engine.Render(pb.RenderRequest(), context)
    assert engine.activity.snapshot()["active_render_calls"] == 0
    assert engine.activity.snapshot()["render_started"] == 1


def test_opt_in_generic_grpc_activity_endpoint_only_reports_counts() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    engine_settings = Settings(
        host="127.0.0.1",
        port=port,
        activity_probe_enabled=True,
        signing_enabled=False,
        dev_autogenerate_signer=False,
    )
    server = build_server(engine_settings)
    server.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            rpc = channel.unary_unary(
                "/hms.certificate.internal.v1.RenderActivity/Get",
                request_serializer=empty_pb2.Empty.SerializeToString,
                response_deserializer=wrappers_pb2.StringValue.FromString,
            )
            response = rpc(empty_pb2.Empty(), timeout=5)
            counters = json.loads(response.value)
            assert counters["schema"] == 1
            assert counters["active_render_calls"] == 0
            assert counters["render_started"] == counters["render_finished"]
            assert set(counters) == {
                "schema", "server_generation", "active_render_calls",
                "render_started", "render_finished",
            }
    finally:
        server.stop(grace=0).wait(timeout=5)


def test_activity_rpc_disabled_by_default() -> None:
    assert Settings().activity_probe_enabled is False
