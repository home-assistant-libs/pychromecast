"""
Controller to stream a camera to the Home Assistant Cast receiver over WebRTC.

The receiver opens the peer connection, this controller only relays the
signalling. Every message is a JSON object with a `type` and the `session_id`
of the stream.

Sent to the receiver:

* `start`: `configuration` (an RTCConfiguration) and optionally `dataChannel`,
  the label of a data channel the receiver has to create. The receiver answers
  with an `offer` and its candidates.
* `answer`: `answer`, the SDP of the camera's answer.
* `candidate`: `candidate`, an ICE candidate of the camera.
* `error`: `code` and `message`, the camera could not start the stream.
* `pause`: the receiver freezes the picture, the stream keeps flowing.
* `play`: the receiver shows the live picture again.

Sent by the receiver:

* `offer`: `sdp`.
* `candidate`: `candidate`, an ICE candidate of the receiver.
* `playing`: the first video frame is shown.
* `failed`: `reason`, the receiver ended the stream. The reason is
  `media_loaded` when media was loaded on the receiver.

Both sides ignore unknown types.
"""

import abc
from collections.abc import Callable
import threading
from typing import Any

from ..config import APP_HOMEASSISTANT_MEDIA
from ..error import ControllerNotRegistered
from ..generated.cast_channel_pb2 import (  # pylint: disable=no-name-in-module
    CastMessage,
)
from . import BaseController

APP_NAMESPACE = "urn:x-cast:io.home-assistant.webrtc"


class HomeAssistantWebRTCListener(abc.ABC):
    """Listener for receiving the events of a WebRTC stream.

    Called on the socket thread. An exception is logged and goes no further.
    """

    @abc.abstractmethod
    def new_offer(self, sdp: str) -> None:
        """The receiver's SDP offer, answer it with send_answer."""

    @abc.abstractmethod
    def new_candidate(self, candidate: dict[str, Any]) -> None:
        """An ICE candidate of the receiver."""

    @abc.abstractmethod
    def stream_playing(self) -> None:
        """The receiver shows the first video frame."""

    @abc.abstractmethod
    def stream_failed(self, reason: str) -> None:
        """The stream failed, `invalid_offer` or the reason of the receiver."""

    @abc.abstractmethod
    def launch_failed(self) -> None:
        """The receiver app could not be launched.

        Called on the thread which called start() if the launch could not be sent.
        """

    @abc.abstractmethod
    def receiver_disconnected(self) -> None:
        """The running receiver app, or the connection to it, is gone."""


class HomeAssistantWebRTCController(BaseController):
    """Controller to relay WebRTC signalling to the Home Assistant Cast receiver.

    One instance is one stream: register it, then call start() once.

    Only start() launches the receiver. The send methods raise a PyChromecastError
    if the app or the connection is gone. A write which fails doesn't raise, the
    reconnect which follows calls receiver_disconnected. An unregistered
    controller sends and launches nothing, and gets no new events.
    """

    def __init__(
        self,
        session_id: str,
        listener: HomeAssistantWebRTCListener,
        *,
        app_id: str = APP_HOMEASSISTANT_MEDIA,
    ) -> None:
        super().__init__(APP_NAMESPACE, app_id)
        self.session_id = session_id
        self._listener = listener
        # The start message, until it is sent
        self._start_message: dict[str, Any] | None = None
        self._start_lock = threading.Lock()

    def start(
        self, configuration: dict[str, Any], *, data_channel: str | None = None
    ) -> None:
        """Start the stream, launching the receiver first if needed.

        A receiver without support for this namespace is never sent anything, so
        the caller has to time out waiting for the offer.

        Raises a PyChromecastError if not connected. A registered controller which
        had to launch the receiver calls launch_failed first.
        """
        if self._socket_client is not None and self._message_func is None:
            # Unregistered, so it must not launch the receiver either
            return

        message: dict[str, Any] = {"type": "start", "configuration": configuration}
        if data_channel is not None:
            message["dataChannel"] = data_channel
        with self._start_lock:
            self._start_message = message

        # Checked after storing the message, else channel_connected could run in
        # between and neither would send it
        if self.is_active:
            self._send_start()
        else:
            self.launch(callback_function=self._launched)

    def send_answer(self, sdp: str) -> None:
        """Send the camera's SDP answer."""
        self._send({"type": "answer", "answer": sdp})

    def send_candidate(self, candidate: dict[str, Any]) -> None:
        """Send an ICE candidate of the camera."""
        self._send({"type": "candidate", "candidate": candidate})

    def send_error(self, code: str, message: str) -> None:
        """Tell the receiver the camera could not start the stream."""
        self._send({"type": "error", "code": code, "message": message})

    def pause(self) -> None:
        """Freeze the picture, the stream keeps flowing."""
        self._send({"type": "pause"})

    def play(self) -> None:
        """Show the live picture again."""
        self._send({"type": "play"})

    def channel_connected(self) -> None:
        """Called when a channel has been opened that supports the
        namespace of this controller."""
        self._send_start()

    def channel_disconnected(self) -> None:
        """Called when a channel is disconnected."""
        self._notify(self._listener.receiver_disconnected)

    def receive_message(self, _message: CastMessage, data: dict) -> bool:
        """Called when a message is received."""
        message_type = data.get("type")
        if message_type not in ("offer", "candidate", "playing", "failed"):
            return False
        if data.get("session_id") != self.session_id:
            # Left over from an earlier stream
            return True

        if message_type == "offer":
            if isinstance(sdp := data.get("sdp"), str):
                self._listener.new_offer(sdp)
            else:
                self._listener.stream_failed("invalid_offer")
        elif message_type == "candidate":
            if isinstance(candidate := data.get("candidate"), dict):
                self._listener.new_candidate(candidate)
        elif message_type == "playing":
            self._listener.stream_playing()
        else:
            self._listener.stream_failed(str(data.get("reason", "unknown")))
        return True

    def _launched(self, success: bool, _response: dict | None) -> None:
        """Called when the launch of the receiver app is finished."""
        if success:
            # channel_connected sends the start message
            return
        with self._start_lock:
            self._start_message = None
        if self._message_func is not None:  # Not unregistered
            self._notify(self._listener.launch_failed)

    def _notify(self, event: Callable[[], None]) -> None:
        """Call a listener method from where the socket client catches nothing."""
        try:
            event()
        except Exception:  # pylint: disable=broad-except
            self.logger.exception("Exception thrown when calling WebRTC listener")

    def _send_start(self) -> None:
        """Send the start message, only once even if called from two threads."""
        with self._start_lock:
            message, self._start_message = self._start_message, None
        if message is not None:
            self._send(message)

    def _send(self, message: dict[str, Any]) -> None:
        """Send a message to the running app, never launching it."""
        # Not send_message, it launches the app if the namespace is not up. Read
        # once, another thread may unregister the controller.
        if (send := self._message_func) is None:
            if self._socket_client is None:
                raise ControllerNotRegistered
            return
        send(self.namespace, {**message, "session_id": self.session_id})
