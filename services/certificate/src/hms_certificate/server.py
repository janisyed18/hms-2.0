"""gRPC server entry point for the certificate engine.

Run with::

    python -m hms_certificate.server

or via the console script ``hms-certificate-engine`` (see pyproject).
"""

from __future__ import annotations

import json
import logging
import signal
from concurrent import futures

import grpc
from google.protobuf import empty_pb2, wrappers_pb2
from grpc_health.v1 import health, health_pb2, health_pb2_grpc
from grpc_reflection.v1alpha import reflection

from hms_certificate.config import Settings
from hms_certificate.config import settings as default_settings
from hms_certificate.proto import certificate_pb2 as pb
from hms_certificate.proto import certificate_pb2_grpc as pb_grpc
from hms_certificate.service import CertificateEngineServicer

logger = logging.getLogger("hms_certificate.server")

_SERVICE_NAME = pb.DESCRIPTOR.services_by_name["CertificateEngine"].full_name


def build_server(settings: Settings | None = None) -> grpc.Server:
    settings = settings or default_settings
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=settings.max_workers),
        options=[
            ("grpc.max_send_message_length", 16 * 1024 * 1024),
            ("grpc.max_receive_message_length", 4 * 1024 * 1024),
        ],
    )
    engine = CertificateEngineServicer(settings)
    pb_grpc.add_CertificateEngineServicer_to_server(engine, server)

    if settings.activity_probe_enabled:
        # Internal, read-only RPC. Default OFF; only the independently
        # reviewed, private signer network may enable it.
        def _activity(
            _request: empty_pb2.Empty, _context: grpc.ServicerContext
        ) -> wrappers_pb2.StringValue:
            return wrappers_pb2.StringValue(
                value=json.dumps(engine.activity.snapshot(), sort_keys=True)
            )

        handler = grpc.unary_unary_rpc_method_handler(
            _activity,
            request_deserializer=empty_pb2.Empty.FromString,
            response_serializer=wrappers_pb2.StringValue.SerializeToString,
        )
        server.add_generic_rpc_handlers((
            grpc.method_handlers_generic_handler(
                "hms.certificate.internal.v1.RenderActivity",
                {"Get": handler},
            ),
        ))

    # Standard gRPC health + reflection so orchestrators and grpcurl work.
    health_servicer = health.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
    health_servicer.set(_SERVICE_NAME, health_pb2.HealthCheckResponse.SERVING)
    health_servicer.set("", health_pb2.HealthCheckResponse.SERVING)

    reflection.enable_server_reflection(
        (_SERVICE_NAME, reflection.SERVICE_NAME), server
    )

    server.add_insecure_port(settings.address)
    return server


def serve(settings: Settings | None = None) -> None:
    settings = settings or default_settings
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    server = build_server(settings)
    server.start()
    logger.info("certificate engine listening on %s", settings.address)

    # Graceful shutdown on SIGTERM/SIGINT.
    def _handle(signum, frame):  # noqa: ANN001
        logger.info("received signal %s, shutting down", signum)
        server.stop(settings.shutdown_grace_seconds)

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    server.wait_for_termination()


if __name__ == "__main__":
    serve()
