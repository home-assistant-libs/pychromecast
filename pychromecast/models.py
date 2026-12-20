"""
Chromecast types
"""

import asyncio
from dataclasses import dataclass
from uuid import UUID

import zeroconf

from .const import (
    CAST_TYPE_AUDIO,
    CAST_TYPE_CHROMECAST,
    CAST_TYPE_GROUP,
    CastCapability,
)

# pylint: disable=invalid-name
ZEROCONF_ERRORS: tuple[type[Exception], ...] = (IOError, asyncio.TimeoutError)
if hasattr(zeroconf, "EventLoopBlocked"):
    # Added in zeroconf 0.37.0
    ZEROCONF_ERRORS = (*ZEROCONF_ERRORS, zeroconf.EventLoopBlocked)


@dataclass(frozen=True)
class CastInfo:
    """Cast info container."""

    services: set[HostServiceInfo | MDNSServiceInfo]
    uuid: UUID
    model_name: str | None
    friendly_name: str | None
    host: str
    port: int
    cast_type: str | None
    manufacturer: str | None
    device_capabilities: CastCapability | None = None
    mac_address: str | None = None
    product_name: str | None = None
    cast_build_revision: str | None = None


@dataclass(frozen=True)
class HostServiceInfo:
    """Service info container."""

    host: str
    port: int


@dataclass(frozen=True)
class MDNSServiceInfo:
    """Service info container."""

    name: str


def cast_type_from_capabilities(capabilities: CastCapability | None) -> str | None:
    """Return the cast type for the capabilities, None if they don't tell."""
    if capabilities is None:
        return None
    if CastCapability.VIDEO_OUT in capabilities:
        return CAST_TYPE_CHROMECAST
    if CastCapability.MULTIZONE_GROUP in capabilities:
        return CAST_TYPE_GROUP
    if CastCapability.AUDIO_OUT in capabilities:
        return CAST_TYPE_AUDIO
    return None
