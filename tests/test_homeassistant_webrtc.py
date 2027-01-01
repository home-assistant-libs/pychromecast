"""Tests for pychromecast.controllers.homeassistant_webrtc."""

from collections.abc import Generator
import json
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from pychromecast.controllers.homeassistant_webrtc import (
    APP_NAMESPACE,
    HomeAssistantWebRTCController,
)
from pychromecast.error import ControllerNotRegistered, UnsupportedNamespace
from pychromecast.generated.cast_channel_pb2 import (  # pylint: disable=no-name-in-module
    CastMessage,
)
from pychromecast.socket_client import SocketClient

CONFIGURATION = {"iceServers": [{"urls": "stun:stun.example.com"}]}


@pytest.fixture(name="socket_client")
def socket_client_fixture() -> Generator[SocketClient]:
    """Return a socket client which records messages instead of sending them."""
    client = SocketClient(
        cast_type="cast",
        tries=1,
        timeout=10,
        retry_wait=0.01,
        services=set(),
        zconf=None,
    )
    with (
        patch.object(client, "send_message"),
        patch.object(client.receiver_controller, "launch_app"),
    ):
        yield client
    for sock in client.socketpair:
        sock.close()
    client.selector.close()


@pytest.fixture(name="listener")
def listener_fixture() -> MagicMock:
    """Return a listener."""
    return MagicMock()


@pytest.fixture(name="controller")
def controller_fixture(
    socket_client: SocketClient, listener: MagicMock
) -> HomeAssistantWebRTCController:
    """Return a registered controller."""
    controller = HomeAssistantWebRTCController("session-1", listener)
    socket_client.register_handler(controller)
    return controller


def _app_status(client: SocketClient, namespaces: list[str]) -> None:
    """Receive a cast status with the receiver app running."""
    app = {
        "appId": "B45F4572",
        "namespaces": [{"name": namespace} for namespace in namespaces],
        "sessionId": "app-session",
        "transportId": "transport-1",
    }
    # pylint: disable-next=protected-access
    client.receiver_controller._process_get_status({"status": {"applications": [app]}})


def _sent(client: SocketClient) -> list[dict]:
    """Return the messages sent on the WebRTC namespace."""
    return [
        sent.args[2]
        for sent in client.send_message.call_args_list  # type: ignore[attr-defined]
        if sent.args[1] == APP_NAMESPACE
    ]


def _launch(client: SocketClient) -> MagicMock:
    """Return the mock of launch_app."""
    return client.receiver_controller.launch_app  # type: ignore[return-value]


def _receive(
    client: SocketClient, controller: HomeAssistantWebRTCController, data: dict
) -> bool:
    """Receive a message from the receiver app."""
    message = CastMessage(
        protocol_version=CastMessage.CASTV2_1_0,
        source_id="transport-1",
        destination_id=client.source_id,
        namespace=APP_NAMESPACE,
        payload_type=CastMessage.STRING,
        payload_utf8=json.dumps(data),
    )
    return controller.receive_message(message, data)


def test_start_launches_the_receiver(
    socket_client: SocketClient, controller: HomeAssistantWebRTCController
) -> None:
    """Test start is sent once the launched receiver is up."""
    controller.start(CONFIGURATION, data_channel="data")

    _launch(socket_client).assert_called_once()
    assert _launch(socket_client).call_args.args == ("B45F4572",)
    assert not _sent(socket_client)

    _app_status(socket_client, [APP_NAMESPACE])
    controller.channel_connected()

    assert _sent(socket_client) == [
        {
            "type": "start",
            "configuration": CONFIGURATION,
            "dataChannel": "data",
            "session_id": "session-1",
        }
    ]


def test_start_with_the_receiver_running(
    socket_client: SocketClient, controller: HomeAssistantWebRTCController
) -> None:
    """Test start is sent right away when the namespace is up."""
    _app_status(socket_client, [APP_NAMESPACE])

    controller.start(CONFIGURATION)

    _launch(socket_client).assert_not_called()
    assert _sent(socket_client) == [
        {"type": "start", "configuration": CONFIGURATION, "session_id": "session-1"}
    ]

    controller.channel_connected()
    assert len(_sent(socket_client)) == 1


def test_start_sent_once_when_connected_while_sending(
    socket_client: SocketClient, controller: HomeAssistantWebRTCController
) -> None:
    """Test the channel connecting during start doesn't send a second start."""
    _app_status(socket_client, [APP_NAMESPACE])
    socket_client.send_message.side_effect = (  # type: ignore[attr-defined]
        lambda *args, **kwargs: controller.channel_connected()
    )

    controller.start(CONFIGURATION)

    assert len(_sent(socket_client)) == 1


def test_start_sent_when_connected_before_the_check(
    socket_client: SocketClient, controller: HomeAssistantWebRTCController
) -> None:
    """Test start is sent if the channel connects before start checks for it."""
    socket_client.app_namespaces = [APP_NAMESPACE]
    socket_client.destination_id = "transport-1"

    def connect() -> bool:
        controller.channel_connected()
        return False

    with patch.object(
        HomeAssistantWebRTCController,
        "is_active",
        new_callable=PropertyMock,
        side_effect=connect,
    ):
        controller.start(CONFIGURATION)

    assert len(_sent(socket_client)) == 1


def test_start_while_the_status_is_processed(
    socket_client: SocketClient, controller: HomeAssistantWebRTCController
) -> None:
    """Test start has a destination as soon as the namespace is up."""

    def set_namespaces(client: SocketClient, namespaces: list[str]) -> None:
        client.__dict__["app_namespaces"] = namespaces
        controller.start(CONFIGURATION)

    with patch.object(
        SocketClient,
        "app_namespaces",
        property(lambda client: client.__dict__["app_namespaces"], set_namespaces),
        create=True,
    ):
        _app_status(socket_client, [APP_NAMESPACE])

    assert len(_sent(socket_client)) == 1


def test_receiver_without_webrtc(
    socket_client: SocketClient,
    controller: HomeAssistantWebRTCController,
    listener: MagicMock,
) -> None:
    """Test nothing is sent to a receiver app without the namespace."""
    controller.start(CONFIGURATION)
    _app_status(socket_client, ["urn:x-cast:com.google.cast.media"])
    _launch(socket_client).call_args.kwargs["callback_function"](True, {})

    assert not _sent(socket_client)
    assert not listener.method_calls


def test_launch_failed(
    socket_client: SocketClient,
    controller: HomeAssistantWebRTCController,
    listener: MagicMock,
) -> None:
    """Test a failed launch is reported and start is not sent later."""
    controller.start(CONFIGURATION)
    _launch(socket_client).call_args.kwargs["callback_function"](False, None)
    listener.launch_failed.assert_called_once_with()

    _app_status(socket_client, [APP_NAMESPACE])

    assert not _sent(socket_client)


def test_launch_failed_after_unregistered(
    socket_client: SocketClient,
    controller: HomeAssistantWebRTCController,
    listener: MagicMock,
) -> None:
    """Test an unregistered controller doesn't report a failed launch."""
    controller.start(CONFIGURATION)
    socket_client.unregister_handler(controller)

    _launch(socket_client).call_args.kwargs["callback_function"](False, None)

    assert not listener.method_calls


@pytest.mark.parametrize(
    ("method", "args", "message"),
    [
        ("send_answer", ("sdp",), {"type": "answer", "answer": "sdp"}),
        (
            "send_candidate",
            ({"candidate": "c", "sdpMid": "0"},),
            {"type": "candidate", "candidate": {"candidate": "c", "sdpMid": "0"}},
        ),
        (
            "send_error",
            ("code", "why"),
            {"type": "error", "code": "code", "message": "why"},
        ),
        ("pause", (), {"type": "pause"}),
        ("play", (), {"type": "play"}),
    ],
)
def test_send(
    socket_client: SocketClient,
    controller: HomeAssistantWebRTCController,
    method: str,
    args: tuple,
    message: dict,
) -> None:
    """Test the messages sent to the receiver."""
    _app_status(socket_client, [APP_NAMESPACE])

    getattr(controller, method)(*args)

    assert _sent(socket_client) == [{**message, "session_id": "session-1"}]


def test_send_does_not_launch(
    socket_client: SocketClient, controller: HomeAssistantWebRTCController
) -> None:
    """Test sending after the app stopped raises instead of launching it."""
    with pytest.raises(UnsupportedNamespace):
        controller.send_candidate({"candidate": "c"})

    _launch(socket_client).assert_not_called()


def test_unregistered(
    socket_client: SocketClient, controller: HomeAssistantWebRTCController
) -> None:
    """Test an unregistered controller neither sends nor launches."""
    _app_status(socket_client, [APP_NAMESPACE])
    socket_client.unregister_handler(controller)

    controller.pause()
    controller.start(CONFIGURATION)
    socket_client.app_namespaces = []
    controller.start(CONFIGURATION)

    assert not _sent(socket_client)
    _launch(socket_client).assert_not_called()


def test_send_after_tear_down(controller: HomeAssistantWebRTCController) -> None:
    """Test sending raises once the socket client is torn down."""
    controller.tear_down()

    with pytest.raises(ControllerNotRegistered):
        controller.play()


@pytest.mark.parametrize(
    ("data", "method", "args"),
    [
        ({"type": "offer", "sdp": "sdp"}, "new_offer", ("sdp",)),
        ({"type": "offer"}, "stream_failed", ("invalid_offer",)),
        ({"type": "offer", "sdp": 1}, "stream_failed", ("invalid_offer",)),
        ({"type": "failed"}, "stream_failed", ("unknown",)),
        (
            {"type": "candidate", "candidate": {"candidate": "c"}},
            "new_candidate",
            ({"candidate": "c"},),
        ),
        ({"type": "playing"}, "stream_playing", ()),
        (
            {"type": "failed", "reason": "media_loaded"},
            "stream_failed",
            ("media_loaded",),
        ),
    ],
)
def test_receive(
    socket_client: SocketClient,
    controller: HomeAssistantWebRTCController,
    listener: MagicMock,
    data: dict,
    method: str,
    args: tuple,
) -> None:
    """Test the messages of the receiver reach the listener."""
    assert _receive(socket_client, controller, {**data, "session_id": "session-1"})

    getattr(listener, method).assert_called_once_with(*args)
    assert len(listener.method_calls) == 1


@pytest.mark.parametrize(
    ("data", "handled"),
    [
        ({"type": "playing", "session_id": "session-2"}, True),
        ({"type": "candidate", "candidate": "c", "session_id": "session-1"}, True),
        ({"type": "something", "session_id": "session-1"}, False),
    ],
)
def test_receive_ignored(
    socket_client: SocketClient,
    controller: HomeAssistantWebRTCController,
    listener: MagicMock,
    data: dict,
    handled: bool,
) -> None:
    """Test other sessions, invalid candidates and unknown types are ignored."""
    assert _receive(socket_client, controller, data) is handled

    assert not listener.method_calls


def test_receiver_disconnected(
    socket_client: SocketClient,
    controller: HomeAssistantWebRTCController,
    listener: MagicMock,
) -> None:
    """Test the listener is told when the receiver app goes away."""
    _app_status(socket_client, [APP_NAMESPACE])
    assert controller.is_active

    # pylint: disable-next=protected-access
    socket_client.receiver_controller._process_get_status({"status": {}})

    listener.receiver_disconnected.assert_called_once_with()


def test_listener_error_is_logged(
    socket_client: SocketClient,
    controller: HomeAssistantWebRTCController,
    listener: MagicMock,
) -> None:
    """Test a failing listener doesn't break the socket client."""
    listener.launch_failed.side_effect = RuntimeError
    listener.receiver_disconnected.side_effect = RuntimeError

    controller.start(CONFIGURATION)
    _launch(socket_client).call_args.kwargs["callback_function"](False, None)
    _app_status(socket_client, [APP_NAMESPACE])
    # pylint: disable-next=protected-access
    socket_client.receiver_controller._process_get_status({"status": {}})

    assert not controller.is_active
    assert socket_client.destination_id is None
