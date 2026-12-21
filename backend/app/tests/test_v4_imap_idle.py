import imaplib
import socket
import ssl
import threading
import time
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.core import imap_idle
from app.core.imap_idle import (
    BACKOFF_INITIAL_SECONDS,
    BACKOFF_MAX_SECONDS,
    IDLE_RENEW_SECONDS,
    _enter_idle,
    _exit_idle,
    _ImapIdleConfig,
    _next_backoff_delay,
    _run_idle_session,
    _wait_for_idle_event,
    _watch_loop,
    is_imap_idle_active,
    restart_imap_idle_watcher,
    start_imap_idle_watcher,
    stop_imap_idle_watcher,
)
from app.services.email_processor import ProcessingInProgressError


@pytest.fixture(autouse=True)
def _ensure_watcher_stopped():
    """Guarantee the module-level IDLE watcher is stopped before and after every test."""
    stop_imap_idle_watcher(timeout=2.0)
    yield
    stop_imap_idle_watcher(timeout=2.0)


def _make_settings(
    *,
    imap_idle_enabled: bool | None = True,
    imap_server: str = "imap.example.com",
    imap_port: int = 993,
    imap_use_starttls: bool = False,
    imap_username: str = "user@example.com",
    imap_password: str | None = "secret",
    search_folder: str = "INBOX",
) -> SimpleNamespace:
    """Create a settings-like namespace for testing _load_idle_config."""
    data: dict[str, object] = {
        "imap_server": imap_server,
        "imap_port": imap_port,
        "imap_use_starttls": imap_use_starttls,
        "imap_username": imap_username,
        "imap_password": imap_password,
        "search_folder": search_folder,
    }
    if imap_idle_enabled is not None:
        data["imap_idle_enabled"] = imap_idle_enabled
    return SimpleNamespace(**data)


def _make_config(search_folder: str = "Newsletter Box") -> _ImapIdleConfig:
    """Build a test _ImapIdleConfig."""
    return _ImapIdleConfig(
        imap_server="imap.example.com",
        imap_port=993,
        imap_use_starttls=False,
        imap_username="user@example.com",
        imap_password="secret",
        search_folder=search_folder,
    )


def _make_fake_imap(
    *,
    capabilities: tuple[str, ...] = ("IMAP4REV1", "IDLE"),
    lines: list[bytes | Exception] | None = None,
    select_status: str = "OK",
) -> MagicMock:
    """Build a mock imaplib.IMAP4 instance with scripted wire responses."""
    mail = MagicMock(spec=imaplib.IMAP4)
    mail.capabilities = capabilities
    mail.capability.return_value = ("OK", [" ".join(capabilities).encode("ascii")])
    mail.select.return_value = (select_status, [b"1"])
    mail.tagged_commands = {}
    mail.sock = MagicMock()
    mail.socket.return_value = mail.sock

    tag_counter = [0]

    def _new_tag() -> bytes:
        tag_counter[0] += 1
        tag = f"TAG{tag_counter[0]}".encode("ascii")
        mail.tagged_commands[tag] = None
        return tag

    mail._new_tag.side_effect = _new_tag

    sent_payloads: list[bytes] = []
    mail.sent_payloads = sent_payloads
    mail.send.side_effect = sent_payloads.append

    response_queue: deque[bytes | Exception] = deque(lines or [])

    def _readline() -> bytes:
        if not response_queue:
            return b""
        item = response_queue.popleft()
        if isinstance(item, Exception):
            raise item
        return item

    mail.readline.side_effect = _readline
    return mail


def test_backoff_progression_matches_spec():
    """Exponential backoff progresses 5 -> 10 -> 20 -> 40 -> 80 -> 160 -> 300 (capped)."""
    delays = [BACKOFF_INITIAL_SECONDS]
    current = BACKOFF_INITIAL_SECONDS
    for _ in range(7):
        current = _next_backoff_delay(current)
        delays.append(current)

    assert delays == [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0]
    assert BACKOFF_MAX_SECONDS == 300.0
    assert _next_backoff_delay(0.0) == BACKOFF_INITIAL_SECONDS
    assert _next_backoff_delay(-5.0) == BACKOFF_INITIAL_SECONDS


@pytest.mark.parametrize(
    "settings_kwargs",
    [
        {"imap_idle_enabled": False},
        {"imap_idle_enabled": None},  # attribute absent (pre-Wave 1 compatibility)
        {"imap_idle_enabled": True, "imap_server": ""},
        {"imap_idle_enabled": True, "imap_server": "   "},
        {"imap_idle_enabled": True, "imap_username": ""},
        {"imap_idle_enabled": True, "imap_password": ""},
        {"imap_idle_enabled": True, "imap_password": None},
    ],
)
def test_start_returns_false_without_opening_socket_when_disabled_or_unconfigured(
    settings_kwargs: dict[str, object],
):
    """Disabled or incomplete settings return False and never open an IMAP socket."""
    fake_settings = _make_settings(**settings_kwargs)
    with (
        patch("app.core.imap_idle.SessionLocal") as mock_session_local,
        patch("app.core.imap_idle.get_settings", return_value=fake_settings),
        patch("app.core.imap_idle.open_imap_connection") as mock_open,
    ):
        mock_db = MagicMock()
        mock_session_local.return_value = mock_db

        started = start_imap_idle_watcher()

        assert started is False
        assert is_imap_idle_active() is False
        mock_open.assert_not_called()
        mock_db.close.assert_called_once()


def test_start_returns_false_when_settings_lookup_fails():
    """Database/settings load errors return False cleanly without opening a socket."""
    with (
        patch("app.core.imap_idle.SessionLocal") as mock_session_local,
        patch(
            "app.core.imap_idle.get_settings",
            side_effect=RuntimeError("Settings not initialized."),
        ),
        patch("app.core.imap_idle.open_imap_connection") as mock_open,
    ):
        mock_db = MagicMock()
        mock_session_local.return_value = mock_db

        assert start_imap_idle_watcher() is False
        assert is_imap_idle_active() is False
        mock_open.assert_not_called()
        mock_db.close.assert_called_once()


def test_unsupported_idle_capability_exits_cleanly_without_retrying(caplog):
    """Servers without IDLE capability log a warning, close cleanly, and do not retry."""
    mail = _make_fake_imap(capabilities=("IMAP4REV1", "MOVE"))
    stop_event = threading.Event()

    with (
        patch(
            "app.core.imap_idle.open_imap_connection", return_value=mail
        ) as mock_open,
        patch("app.core.imap_idle.send_client_id") as mock_client_id,
    ):
        _watch_loop(_make_config(), stop_event)

    assert mock_open.call_count == 1
    mail.login.assert_called_once_with("user@example.com", "secret")
    mock_client_id.assert_called_once_with(mail)
    mail.select.assert_not_called()
    mail.send.assert_not_called()
    mail.logout.assert_called_once()
    assert is_imap_idle_active() is False
    assert "does not advertise RFC 2177 IDLE" in caplog.text


def test_idle_exists_triggers_background_processing_and_reenters_idle():
    """Untagged EXISTS sends DONE, triggers processing, and cleanly re-enters IDLE."""
    mail = _make_fake_imap(
        lines=[
            b"+ idling\r\n",
            b"* OK Still here\r\n",
            b"* 5 EXISTS\r\n",
            b"* 1 RECENT\r\n",
            b"TAG1 OK IDLE terminated\r\n",
            b"+ idling\r\n",
            b"TAG2 OK IDLE terminated\r\n",
        ]
    )
    stop_event = threading.Event()
    active_during_select: list[bool] = []
    select_calls = [0]

    def fake_select(rlist, wlist, xlist, timeout):
        active_during_select.append(is_imap_idle_active())
        select_calls[0] += 1
        if select_calls[0] <= 2:
            # First readable: "* OK Still here", second readable: "* 5 EXISTS"
            return (rlist, [], [])
        # On the second IDLE entry, signal stop so the session exits cleanly.
        stop_event.set()
        return ([], [], [])

    with (
        patch("app.core.imap_idle.open_imap_connection", return_value=mail),
        patch("app.core.imap_idle.send_client_id") as mock_client_id,
        patch("app.core.imap_idle.select.select", side_effect=fake_select),
        patch("app.core.imap_idle.start_background_email_processing") as mock_trigger,
    ):
        result = _run_idle_session(_make_config("Newsletter Box"), stop_event)

    assert result == "stopped"
    assert active_during_select == [True, True, True]
    assert is_imap_idle_active() is False
    mock_client_id.assert_called_once_with(mail)
    mail.select.assert_called_once_with('"Newsletter Box"', readonly=True)
    mock_trigger.assert_called_once()
    assert mail.sent_payloads == [
        b"TAG1 IDLE\r\n",
        b"DONE\r\n",
        b"TAG2 IDLE\r\n",
        b"DONE\r\n",
    ]
    assert mail.tagged_commands == {}
    mail.logout.assert_called_once()


def test_idle_recent_and_processing_in_progress_handled_cleanly():
    """RECENT triggers sync and ProcessingInProgressError does not abort the IDLE loop."""
    mail = _make_fake_imap(
        lines=[
            b"+ idling\r\n",
            b"* 1 RECENT\r\n",
            b"TAG1 OK IDLE completed\r\n",
            b"+ idling\r\n",
            b"TAG2 OK IDLE completed\r\n",
        ]
    )
    stop_event = threading.Event()
    calls = [0]

    def fake_select(rlist, wlist, xlist, timeout):
        calls[0] += 1
        if calls[0] == 1:
            return (rlist, [], [])
        stop_event.set()
        return ([], [], [])

    with (
        patch("app.core.imap_idle.open_imap_connection", return_value=mail),
        patch("app.core.imap_idle.send_client_id"),
        patch("app.core.imap_idle.select.select", side_effect=fake_select),
        patch(
            "app.core.imap_idle.start_background_email_processing",
            side_effect=ProcessingInProgressError("already running"),
        ) as mock_trigger,
    ):
        result = _run_idle_session(_make_config(), stop_event)

    assert result == "stopped"
    mock_trigger.assert_called_once()
    assert mail.sent_payloads == [
        b"TAG1 IDLE\r\n",
        b"DONE\r\n",
        b"TAG2 IDLE\r\n",
        b"DONE\r\n",
    ]
    assert is_imap_idle_active() is False


def test_idle_ssl_want_read_and_timeout_continue_idling():
    """Transient SSLWantReadError and TimeoutError during readline do not break IDLE."""
    mail = _make_fake_imap(
        lines=[
            ssl.SSLWantReadError("want read"),
            TimeoutError("timed out"),
            b"* 3 EXISTS\r\n",
        ]
    )
    stop_event = threading.Event()

    with patch(
        "app.core.imap_idle.select.select",
        side_effect=lambda r, w, x, t: (r, [], []),
    ):
        outcome = _wait_for_idle_event(
            mail, stop_event, renew_seconds=60.0, poll_interval=0.1
        )

    assert outcome == "event"


def test_idle_periodic_done_renewal_resets_backoff_and_reenters_idle():
    """After 20 minutes with no events, IDLE sends DONE, resets backoff, and re-idles."""
    mail = _make_fake_imap(
        lines=[
            b"+ idling\r\n",
            b"TAG1 OK IDLE renewed\r\n",
            b"+ idling\r\n",
            b"TAG2 OK IDLE stopped\r\n",
        ]
    )
    stop_event = threading.Event()
    healthy_callbacks = [0]

    # Simulate monotonic clock advancing past IDLE_RENEW_SECONDS on first IDLE cycle.
    monotonic_values = iter(
        [1000.0, 1000.0, 1000.0 + IDLE_RENEW_SECONDS + 1.0, 5000.0, 5001.0]
    )

    def fake_select(rlist, wlist, xlist, timeout):
        # First call happens during cycle 1 before timeout; second call happens during cycle 2.
        if healthy_callbacks[0] >= 1:
            stop_event.set()
        return ([], [], [])

    with (
        patch("app.core.imap_idle.open_imap_connection", return_value=mail),
        patch("app.core.imap_idle.send_client_id"),
        patch("app.core.imap_idle.time.monotonic", side_effect=monotonic_values),
        patch("app.core.imap_idle.select.select", side_effect=fake_select),
        patch("app.core.imap_idle.start_background_email_processing") as mock_trigger,
    ):
        result = _run_idle_session(
            _make_config(),
            stop_event,
            on_healthy=lambda: healthy_callbacks.__setitem__(
                0, healthy_callbacks[0] + 1
            ),
        )

    assert result == "stopped"
    assert healthy_callbacks[0] == 1
    mock_trigger.assert_not_called()
    assert mail.sent_payloads == [
        b"TAG1 IDLE\r\n",
        b"DONE\r\n",
        b"TAG2 IDLE\r\n",
        b"DONE\r\n",
    ]
    assert mail.tagged_commands == {}


def test_idle_renewal_triggers_sync_if_exists_arrives_during_done_drain():
    """An EXISTS line arriving while draining DONE during renewal still triggers sync."""
    mail = _make_fake_imap(
        lines=[
            b"+ idling\r\n",
            b"* 9 EXISTS\r\n",
            b"TAG1 OK IDLE renewed\r\n",
            b"+ idling\r\n",
            b"TAG2 OK IDLE stopped\r\n",
        ]
    )
    stop_event = threading.Event()
    cycle = [0]

    def fake_wait(m, ev, **kwargs):
        cycle[0] += 1
        return "renew" if cycle[0] == 1 else "stop"

    with (
        patch("app.core.imap_idle.open_imap_connection", return_value=mail),
        patch("app.core.imap_idle.send_client_id"),
        patch("app.core.imap_idle._wait_for_idle_event", side_effect=fake_wait),
        patch("app.core.imap_idle.start_background_email_processing") as mock_trigger,
    ):
        result = _run_idle_session(_make_config(), stop_event)

    assert result == "stopped"
    mock_trigger.assert_called_once()


def test_idle_prelude_exists_before_continuation_triggers_processing():
    """An EXISTS received before '+ idling' still triggers background processing."""
    mail = _make_fake_imap(
        lines=[
            b"* 4 EXISTS\r\n",
            b"+ idling\r\n",
            b"TAG1 OK IDLE completed\r\n",
            b"+ idling\r\n",
            b"TAG2 OK IDLE stopped\r\n",
        ]
    )
    stop_event = threading.Event()

    with (
        patch("app.core.imap_idle.open_imap_connection", return_value=mail),
        patch("app.core.imap_idle.send_client_id"),
        patch("app.core.imap_idle._wait_for_idle_event", return_value="stop"),
        patch("app.core.imap_idle.start_background_email_processing") as mock_trigger,
    ):
        result = _run_idle_session(_make_config(), stop_event)

    assert result == "stopped"
    mock_trigger.assert_called_once()


def test_watch_loop_reconnects_with_exponential_backoff_and_resets_after_healthy_cycle():
    """Transient errors and EOF/BYE back off exponentially and reset after healthy IDLE."""
    stop_event = threading.Event()
    recorded_waits: list[float] = []
    attempt = [0]

    def fake_run_session(config, ev, *, on_healthy=None):
        attempt[0] += 1
        if attempt[0] == 1:
            raise OSError("network unreachable")
        if attempt[0] == 2:
            return "reconnect"  # simulates EOF / BYE before any healthy cycle
        if attempt[0] == 3:
            if on_healthy is not None:
                on_healthy()  # healthy renewal resets backoff to 5s
            return "reconnect"
        return "stopped"

    def fake_wait(delay: float | None = None) -> bool:
        assert delay is not None
        recorded_waits.append(delay)
        return False

    with (
        patch("app.core.imap_idle._run_idle_session", side_effect=fake_run_session),
        patch.object(stop_event, "wait", side_effect=fake_wait),
    ):
        _watch_loop(_make_config(), stop_event)

    assert recorded_waits == [5.0, 10.0, 5.0]


def test_idle_eof_and_bye_trigger_reconnect():
    """Both EOF (empty bytes) and '* BYE' cause _wait_for_idle_event to return disconnected."""
    for wire_line in (b"", b"* BYE Autologout; idle for too long\r\n"):
        mail = _make_fake_imap(lines=[wire_line])
        stop_event = threading.Event()
        with patch(
            "app.core.imap_idle.select.select",
            side_effect=lambda r, w, x, t: (r, [], []),
        ):
            outcome = _wait_for_idle_event(
                mail, stop_event, renew_seconds=60.0, poll_interval=0.1
            )
        assert outcome == "disconnected"


def test_enter_and_exit_idle_error_paths_clean_up_tagged_commands():
    """Rejected IDLE or failed DONE cleans up tagged_commands and raises imaplib errors."""
    rejected_mail = _make_fake_imap(lines=[b"TAG1 NO IDLE disabled\r\n"])
    with pytest.raises(imaplib.IMAP4.error):
        _enter_idle(rejected_mail)
    assert rejected_mail.tagged_commands == {}

    eof_mail = _make_fake_imap(lines=[b""])
    with pytest.raises(imaplib.IMAP4.abort):
        _enter_idle(eof_mail)
    assert eof_mail.tagged_commands == {}

    bad_done_mail = _make_fake_imap(lines=[b"TAG1 BAD malformed\r\n"])
    bad_done_mail.tagged_commands[b"TAG1"] = None
    with pytest.raises(imaplib.IMAP4.error):
        _exit_idle(bad_done_mail, b"TAG1", best_effort=False)
    assert bad_done_mail.tagged_commands == {}

    # best_effort=True swallows errors on shutdown and still clears tagged_commands.
    broken_mail = _make_fake_imap(lines=[b""])
    broken_mail.tagged_commands[b"TAG1"] = None
    ok, saw_event = _exit_idle(broken_mail, b"TAG1", best_effort=True)
    assert ok is False
    assert saw_event is False
    assert broken_mail.tagged_commands == {}


def test_start_idempotent_stop_interrupts_wait_and_clears_active_flag():
    """start is idempotent, active is True while idling, and stop cleanly terminates."""
    entered_idle = threading.Event()
    mail = _make_fake_imap(
        lines=[
            b"+ idling\r\n",
            b"TAG1 OK IDLE terminated\r\n",
        ]
    )

    def fake_select(rlist, wlist, xlist, timeout):
        entered_idle.set()
        # Wait briefly on the module stop event so stop_imap_idle_watcher wakes immediately.
        imap_idle._stop_event.wait(min(timeout, 0.05))
        return ([], [], [])

    fake_settings = _make_settings(imap_idle_enabled=True)
    with (
        patch("app.core.imap_idle.SessionLocal") as mock_session_local,
        patch("app.core.imap_idle.get_settings", return_value=fake_settings),
        patch(
            "app.core.imap_idle.open_imap_connection", return_value=mail
        ) as mock_open,
        patch("app.core.imap_idle.send_client_id"),
        patch("app.core.imap_idle.select.select", side_effect=fake_select),
    ):
        mock_session_local.return_value = MagicMock()

        assert start_imap_idle_watcher() is True
        assert entered_idle.wait(timeout=2.0), "Watcher did not enter IDLE loop"
        assert is_imap_idle_active() is True

        # Idempotent second start returns True without spawning another connection.
        assert start_imap_idle_watcher() is True
        assert mock_open.call_count == 1

        stop_imap_idle_watcher(timeout=3.0)

    assert is_imap_idle_active() is False
    assert b"DONE\r\n" in mail.sent_payloads
    mail.logout.assert_called_once()

    # Stopping when already stopped is a safe no-op.
    stop_imap_idle_watcher(timeout=1.0)
    assert is_imap_idle_active() is False


def test_restart_reloads_settings_and_toggles_watcher():
    """restart_imap_idle_watcher stops existing watcher and applies updated settings."""
    entered_idle = threading.Event()
    mail = _make_fake_imap(
        lines=[
            b"+ idling\r\n",
            b"TAG1 OK IDLE terminated\r\n",
        ]
    )

    def fake_select(rlist, wlist, xlist, timeout):
        entered_idle.set()
        imap_idle._stop_event.wait(min(timeout, 0.05))
        return ([], [], [])

    enabled_settings = _make_settings(imap_idle_enabled=True)
    disabled_settings = _make_settings(imap_idle_enabled=False)

    with (
        patch("app.core.imap_idle.SessionLocal") as mock_session_local,
        patch(
            "app.core.imap_idle.get_settings",
            side_effect=[enabled_settings, disabled_settings],
        ),
        patch("app.core.imap_idle.open_imap_connection", return_value=mail),
        patch("app.core.imap_idle.send_client_id"),
        patch("app.core.imap_idle.select.select", side_effect=fake_select),
    ):
        mock_session_local.return_value = MagicMock()

        assert start_imap_idle_watcher() is True
        assert entered_idle.wait(timeout=2.0)
        assert is_imap_idle_active() is True

        # Restart after disabling IDLE stops the thread and returns False.
        assert restart_imap_idle_watcher() is False
        assert is_imap_idle_active() is False


def test_stop_interrupts_blocked_connection_via_socket_shutdown():
    """stop_imap_idle_watcher shuts down the active socket when the thread is blocked."""
    blocked_in_readline = threading.Event()
    unblock_readline = threading.Event()

    mail = _make_fake_imap()

    def _blocking_readline() -> bytes:
        blocked_in_readline.set()
        unblock_readline.wait(timeout=5.0)
        raise OSError("socket closed")

    def _shutdown_sock(_how: int) -> None:
        unblock_readline.set()

    mail.readline.side_effect = _blocking_readline
    mail.sock.shutdown.side_effect = _shutdown_sock

    fake_settings = _make_settings(imap_idle_enabled=True)
    with (
        patch("app.core.imap_idle.SessionLocal") as mock_session_local,
        patch("app.core.imap_idle.get_settings", return_value=fake_settings),
        patch("app.core.imap_idle.open_imap_connection", return_value=mail),
        patch("app.core.imap_idle.send_client_id"),
    ):
        mock_session_local.return_value = MagicMock()

        assert start_imap_idle_watcher() is True
        assert blocked_in_readline.wait(timeout=2.0)

        stop_imap_idle_watcher(timeout=0.5)

    assert is_imap_idle_active() is False
    mail.sock.shutdown.assert_called_once()
    assert imap_idle._watcher_thread is None


def test_select_failure_raises_and_backs_off():
    """A non-OK readonly SELECT fails the session and backs off before retrying."""
    mail = _make_fake_imap(select_status="NO")
    stop_event = threading.Event()
    recorded_waits: list[float] = []

    def fake_wait(delay: float | None = None) -> bool:
        assert delay is not None
        recorded_waits.append(delay)
        return True  # stop after first backoff wait

    with (
        patch("app.core.imap_idle.open_imap_connection", return_value=mail),
        patch("app.core.imap_idle.send_client_id"),
        patch.object(stop_event, "wait", side_effect=fake_wait),
    ):
        _watch_loop(_make_config("Missing Folder"), stop_event)

    assert recorded_waits == [BACKOFF_INITIAL_SECONDS]
    mail.select.assert_called_once_with('"Missing Folder"', readonly=True)
    mail.logout.assert_called_once()
    assert is_imap_idle_active() is False


def test_buffered_reader_coalesced_lines_wake_immediately_on_real_socketpair():
    """Two IMAP lines sent in one TCP sendall() wake _wait_for_idle_event immediately."""
    client_sock, server_sock = socket.socketpair()
    client_sock.settimeout(5.0)
    client_file = client_sock.makefile("rb")
    try:
        mail = MagicMock(spec=imaplib.IMAP4)
        mail.sock = client_sock
        mail.file = client_file
        mail.socket.return_value = client_sock
        mail.tagged_commands = {}
        mail._new_tag.return_value = b"A001"
        mail.send.side_effect = lambda data: client_sock.sendall(data)
        mail.readline.side_effect = client_file.readline

        # Case 1: "+ idling\r\n" and "* 5 EXISTS\r\n" coalesced in a single read.
        server_sock.sendall(b"+ idling\r\n* 5 EXISTS\r\n")
        tag, prelude_event = _enter_idle(mail)
        assert tag == b"A001"
        assert prelude_event is False

        stop_event = threading.Event()
        started = time.monotonic()
        outcome = _wait_for_idle_event(
            mail, stop_event, renew_seconds=30.0, poll_interval=5.0
        )
        elapsed = time.monotonic() - started
        assert outcome == "event"
        assert elapsed < 1.0
        assert client_sock.gettimeout() == 5.0

        # Case 2: "* OK Still here\r\n" and "* 6 EXISTS\r\n" coalesced during IDLE.
        server_sock.sendall(b"* OK Still here\r\n* 6 EXISTS\r\n")
        started = time.monotonic()
        outcome = _wait_for_idle_event(
            mail, stop_event, renew_seconds=30.0, poll_interval=5.0
        )
        elapsed = time.monotonic() - started
        assert outcome == "event"
        assert elapsed < 1.0
        assert client_sock.gettimeout() == 5.0
    finally:
        client_file.close()
        client_sock.close()
        server_sock.close()


def test_stop_signaled_during_connect_exits_before_login():
    """Stopping while open_imap_connection is in progress skips login and closes socket."""
    mail = _make_fake_imap()
    stop_event = threading.Event()

    def _open_then_stop(*args, **kwargs):
        stop_event.set()
        return mail

    with (
        patch("app.core.imap_idle.open_imap_connection", side_effect=_open_then_stop),
        patch("app.core.imap_idle.send_client_id") as mock_client_id,
    ):
        result = _run_idle_session(_make_config(), stop_event)

    assert result == "stopped"
    mail.login.assert_not_called()
    mock_client_id.assert_not_called()
    mail.select.assert_not_called()
    mail.logout.assert_called_once()


def test_start_does_not_treat_timed_out_dying_thread_as_active():
    """start_imap_idle_watcher starts a fresh watcher if prior thread is still dying."""
    release_dying = threading.Event()
    dying_started = threading.Event()

    def _slow_dying_thread() -> None:
        dying_started.set()
        release_dying.wait(timeout=5.0)

    dying_thread = threading.Thread(target=_slow_dying_thread, daemon=True)
    dying_stop_event = threading.Event()
    dying_stop_event.set()
    dying_thread.start()
    assert dying_started.wait(timeout=2.0)

    entered_new_idle = threading.Event()
    mail = _make_fake_imap(lines=[b"+ idling\r\n", b"TAG1 OK IDLE terminated\r\n"])

    def fake_select(rlist, wlist, xlist, timeout):
        entered_new_idle.set()
        imap_idle._stop_event.wait(min(timeout, 0.05))
        return ([], [], [])

    fake_settings = _make_settings(imap_idle_enabled=True)
    try:
        with imap_idle._state_lock:
            imap_idle._watcher_thread = dying_thread
            imap_idle._stop_event = dying_stop_event

        with (
            patch("app.core.imap_idle.SessionLocal") as mock_session_local,
            patch("app.core.imap_idle.get_settings", return_value=fake_settings),
            patch("app.core.imap_idle.open_imap_connection", return_value=mail),
            patch("app.core.imap_idle.send_client_id"),
            patch("app.core.imap_idle.select.select", side_effect=fake_select),
        ):
            mock_session_local.return_value = MagicMock()

            assert start_imap_idle_watcher() is True
            assert imap_idle._watcher_thread is not dying_thread
            assert entered_new_idle.wait(timeout=2.0)
            assert is_imap_idle_active() is True

            stop_imap_idle_watcher(timeout=2.0)
    finally:
        release_dying.set()
        dying_thread.join(timeout=2.0)
