from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import MappingProxyType

from harnessed.errors import ConfigError, ExtraNotInstalled

try:
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import SpanLimits, TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.util.types import AttributeValue
except ModuleNotFoundError as error:
    if error.name is None or error.name.partition(".")[0] != "opentelemetry":
        raise
    _HAS_OTEL = False
else:
    _HAS_OTEL = True


@asynccontextmanager
async def otlp_provider(
    *,
    service_name: str | None = None,
    endpoint: str | None = None,
    resource_attributes: Mapping[str, AttributeValue] = {},
    max_span_attributes: int | None = None,
) -> AsyncGenerator[TracerProvider]:
    require_otel()
    attributes = dict(resource_attributes)
    if service_name is not None:
        if not service_name.strip():
            raise ConfigError("service_name must not be empty")
        attributes["service.name"] = service_name
    provider = TracerProvider(
        resource=Resource.create(attributes),
        shutdown_on_exit=False,
        span_limits=SpanLimits(max_span_attributes=max_span_attributes),
    )
    try:
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        yield provider
    finally:
        await asyncio.to_thread(provider.shutdown)


def require_otel() -> None:
    if not _HAS_OTEL:
        raise ExtraNotInstalled(
            "Install the OpenTelemetry tracing extra with: uv add 'harnessed[otel]'"
        )


@dataclass(frozen=True, slots=True)
class OTLPExport:
    service_name: str | None = None
    endpoint: str | None = None
    resource_attributes: Mapping[str, AttributeValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        snapshot = MappingProxyType(dict(self.resource_attributes))
        object.__setattr__(self, "resource_attributes", snapshot)
