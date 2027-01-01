"""
Controller to interface with Home Assistant
"""

from collections.abc import Callable
from functools import partial
import logging
import threading
from typing import Any

from ..config import APP_HOMEASSISTANT_LOVELACE
from ..error import PyChromecastError
from ..generated.cast_channel_pb2 import (  # pylint: disable=no-name-in-module
    CastMessage,
)
from ..response_handler import chain_on_success
from . import CallbackType, BaseController


APP_NAMESPACE = "urn:x-cast:com.nabucasa.hast"
DEFAULT_HASS_CONNECT_TIMEOUT = 30

# Error codes sent in receiver_error messages
ERR_CONNECTION_FAILED = 1
ERR_AUTHENTICATION_FAILED = 2
ERR_CONNECTION_LOST = 3
ERR_HASS_URL_MISSING = 4
ERR_NO_HTTPS = 5
ERR_WRONG_INSTANCE = 20
ERR_NOT_CONNECTED = 21
ERR_FETCH_CONFIG_FAILED = 22

_LOGGER = logging.getLogger(__name__)


class HomeAssistantController(BaseController):
    """Controller to interact with Home Assistant."""

    def __init__(
        self,
        *,
        hass_url: str,
        hass_uuid: str,
        client_id: str | None,
        refresh_token: str,
        unregister: Callable[[], None],
        app_namespace: str = APP_NAMESPACE,
        app_id: str = APP_HOMEASSISTANT_LOVELACE,
        hass_connect_timeout: float = DEFAULT_HASS_CONNECT_TIMEOUT,
    ) -> None:
        _LOGGER.debug("HomeAssistantController.__init__")
        super().__init__(app_namespace, app_id)
        self.hass_url = hass_url
        self.hass_uuid = hass_uuid
        self.client_id = client_id
        self.refresh_token = refresh_token
        self.unregister = unregister
        self.hass_connect_timeout = hass_connect_timeout
        # {
        #   connected: boolean;
        #   showDemo: boolean;
        #   hassUrl?: string;
        #   lovelacePath?: string | number | null;
        #   urlPath?: string | null;
        # }
        self.status: dict | None = None
        self._hass_connecting_event = threading.Event()
        self._hass_connecting_event.set()
        self._on_connect: list[CallbackType] = []

    @property
    def hass_connected(self) -> bool:
        """Return if connected to Home Assistant."""
        return (
            self.status is not None
            and self.status["connected"]
            and self.status["hassUrl"] == self.hass_url
            and self.status["hassUUID"] == self.hass_uuid
        )

    def channel_connected(self) -> None:
        """Called when a channel has been openend that supports the
        namespace of this controller."""
        _LOGGER.debug("HomeAssistantController.channel_connected")
        # Request status without blocking the SocketClient reader thread,
        # otherwise receive_message() cannot run to unblock _connect_hass().
        self._send_connected_message(
            {
                "type": "get_status",
                "hassUrl": self.hass_url,
                "hassUUID": self.hass_uuid,
            },
            callback_function=None,
            wait=False,
        )

    def channel_disconnected(self) -> None:
        """Called when a channel is disconnected."""
        _LOGGER.debug("HomeAssistantController.channel_disconnected")
        self.status = None
        self._hass_connecting_event.set()
        self._call_on_connect_callbacks(False)

    def receive_message(self, _message: CastMessage, data: dict) -> bool:
        """Called when a message is received."""
        if data.get("type") == "receiver_status":
            _LOGGER.debug("HomeAssistantController.receive_message %s", data)
            if data["hassUrl"] != self.hass_url or data["hassUUID"] != self.hass_uuid:
                self.logger.info("Received status for another instance")
                self.unregister()
                return True

            was_connected = self.hass_connected
            self.status = data

            if was_connected or not self.hass_connected:
                _LOGGER.debug(
                    "HomeAssistantController.receive_message already connected"
                )
                return True

            # We just got connected, call the callbacks.
            self._hass_connecting_event.set()
            self._call_on_connect_callbacks(True)
            return True

        if data.get("type") == "receiver_error":
            _LOGGER.debug("HomeAssistantController.receive_message %s", data)
            if data.get("error_code") == ERR_WRONG_INSTANCE:
                self.logger.info("Received ERR_WRONG_INSTANCE")
                self.unregister()
            return True

        return False

    def _call_on_connect_callbacks(self, msg_sent: bool) -> None:
        """Call on connect callbacks."""
        _LOGGER.debug("HomeAssistantController._call_on_connect_callbacks %s", msg_sent)
        while self._on_connect:
            self._on_connect.pop()(msg_sent, None)

    def _connect_hass(
        self, callback_function: CallbackType, *, wait: bool = True
    ) -> None:
        """Connect to Home Assistant and call the provided callback."""
        _LOGGER.debug("HomeAssistantController._connect_hass")
        self._on_connect.append(callback_function)

        if self._hass_connecting_event.is_set():
            self._hass_connecting_event.clear()
            try:
                self.send_message(
                    {
                        "type": "connect",
                        "refreshToken": self.refresh_token,
                        "clientId": self.client_id,
                        "hassUrl": self.hass_url,
                        "hassUUID": self.hass_uuid,
                    }
                )
            except Exception:  # pylint: disable=broad-except
                _LOGGER.debug(
                    "HomeAssistantController._connect_hass failed to send connect message"
                )
                self._hass_connecting_event.set()
                self._call_on_connect_callbacks(False)
                raise
        else:
            _LOGGER.debug(
                "HomeAssistantController._connect_hass _hass_connecting_event not set"
            )

        if not wait:
            return

        self._hass_connecting_event.wait(self.hass_connect_timeout)
        try:
            if not self._hass_connecting_event.is_set():
                self.logger.warning("_connect_hass failed for %s", self.hass_url)
                self._call_on_connect_callbacks(False)
                raise PyChromecastError()  # pylint: disable=broad-exception-raised
        finally:
            self._hass_connecting_event.set()

    def show_demo(self) -> None:
        """Show the demo."""
        self.send_message({"type": "show_demo"})

    def get_status(self, *, callback_function: CallbackType | None = None) -> None:
        """Get status of Home Assistant Cast."""
        _LOGGER.debug("HomeAssistantController.get_status")
        self._send_connected_message(
            {
                "type": "get_status",
                "hassUrl": self.hass_url,
                "hassUUID": self.hass_uuid,
            },
            callback_function=callback_function,
        )

    def show_lovelace_view(
        self,
        view_path: str | int | None,
        url_path: str | None = None,
        *,
        callback_function: CallbackType | None = None,
    ) -> None:
        """Show a Lovelace UI."""
        _LOGGER.debug("HomeAssistantController.show_lovelace_view")
        self._send_connected_message(
            {
                "type": "show_lovelace_view",
                "hassUrl": self.hass_url,
                "hassUUID": self.hass_uuid,
                "viewPath": view_path,
                "urlPath": url_path,
            },
            callback_function=callback_function,
        )

    def _send_connected_message(
        self,
        data: dict[str, Any],
        callback_function: CallbackType | None,
        *,
        wait: bool = True,
    ) -> None:
        """Send a message to a connected Home Assistant Cast"""
        _LOGGER.debug("HomeAssistantController._send_connected_message %s", data)
        if self.hass_connected:
            _LOGGER.debug(
                "HomeAssistantController._send_connected_message already connected"
            )
            self.send_message_nocheck(data, callback_function=callback_function)
            return

        _LOGGER.debug(
            "HomeAssistantController._send_connected_message not yet connected"
        )
        self._connect_hass(
            chain_on_success(
                partial(self.send_message_nocheck, data), callback_function
            ),
            wait=wait,
        )
