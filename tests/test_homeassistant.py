"""Tests for HomeAssistantController."""

import threading
import time
from typing import Any
from unittest.mock import MagicMock

import pytest

from pychromecast.controllers.homeassistant import HomeAssistantController
from pychromecast.error import PyChromecastError


def _make_controller(timeout: float = 1.0) -> tuple[HomeAssistantController, list[dict[str, Any]]]:
    """Create a HomeAssistantController with mocked socket client."""
    sent: list[dict[str, Any]] = []

    controller = HomeAssistantController(
        hass_url="https://ha.example.com",
        hass_uuid="test-uuid",
        client_id=None,
        refresh_token="test-token",
        unregister=MagicMock(),
        hass_connect_timeout=timeout,
    )

    def _record_message(
        data: dict[str, Any],
        inc_session_id: bool = False,  # noqa: ARG001
        callback_function: Any = None,
    ) -> None:
        sent.append(data)
        if callback_function is not None:
            callback_function(True, data)

    controller.send_message = MagicMock(side_effect=_record_message)  # type: ignore[method-assign]
    controller.send_message_nocheck = MagicMock(side_effect=_record_message)  # type: ignore[method-assign]
    return controller, sent


def _connected_status() -> dict[str, Any]:
    return {
        "type": "receiver_status",
        "connected": True,
        "hassUrl": "https://ha.example.com",
        "hassUUID": "test-uuid",
    }


def test_channel_connected_does_not_block_and_sends_get_status_on_reply() -> None:
    """channel_connected must return immediately so the socket thread can read replies."""
    controller, sent = _make_controller(timeout=2.0)

    start = time.monotonic()
    controller.channel_connected()
    elapsed = time.monotonic() - start

    assert elapsed < 0.2
    assert [msg["type"] for msg in sent] == ["connect"]

    # Simulate the receiver replying on the same socket reader thread.
    controller.receive_message(MagicMock(), _connected_status())

    assert controller.hass_connected
    assert [msg["type"] for msg in sent] == ["connect", "get_status"]


def test_blocking_call_waits_for_pending_channel_connected_without_duplicate_connect() -> None:
    """A blocking call during an async channel_connected reuses the in-flight connect."""
    controller, sent = _make_controller(timeout=2.0)
    controller.channel_connected()
    assert [msg["type"] for msg in sent] == ["connect"]

    done = threading.Event()
    errors: list[BaseException] = []

    def _call_show() -> None:
        try:
            controller.show_lovelace_view("0", "kitchen-display")
        except BaseException as err:  # noqa: BLE001
            errors.append(err)
        finally:
            done.set()

    worker = threading.Thread(target=_call_show)
    worker.start()
    time.sleep(0.05)

    assert not done.is_set()
    assert [msg["type"] for msg in sent] == ["connect"]

    controller.receive_message(MagicMock(), _connected_status())
    worker.join(timeout=1.0)

    assert not errors
    assert done.is_set()
    assert [msg["type"] for msg in sent] == [
        "connect",
        "show_lovelace_view",
        "get_status",
    ]


def test_blocking_call_times_out_if_channel_connected_never_completes() -> None:
    """A blocking call after an unanswered channel_connected still times out and resets."""
    controller, sent = _make_controller(timeout=0.1)
    controller.channel_connected()

    with pytest.raises(PyChromecastError):
        controller.show_lovelace_view("0", "kitchen-display")

    assert [msg["type"] for msg in sent] == ["connect"]
    assert controller._hass_connecting_event.is_set()  # noqa: SLF001


def test_channel_disconnected_clears_pending_callbacks() -> None:
    """channel_disconnected resets connection state and drops stale queued callbacks."""
    controller, sent = _make_controller(timeout=1.0)
    controller.channel_connected()
    assert [msg["type"] for msg in sent] == ["connect"]

    controller.channel_disconnected()
    assert controller.status is None
    assert controller._hass_connecting_event.is_set()  # noqa: SLF001

    controller.receive_message(MagicMock(), _connected_status())
    # Stale get_status from before disconnect must not be sent.
    assert [msg["type"] for msg in sent] == ["connect"]


def test_channel_connected_when_already_connected_sends_get_status() -> None:
    """When already connected, channel_connected sends get_status without reconnecting."""
    controller, sent = _make_controller(timeout=1.0)
    controller.status = _connected_status()

    controller.channel_connected()

    assert [msg["type"] for msg in sent] == ["get_status"]
