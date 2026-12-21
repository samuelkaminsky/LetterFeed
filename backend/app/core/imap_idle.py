"""Optional RFC 2177 IMAP IDLE background watcher for near-instant email sync."""

import imaplib
import io
import re
import select
import socket
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.core.database import SessionLocal
from app.core.imap import (
    advertises_capability,
    open_imap_connection,
    quote_mailbox,
    send_client_id,
)
from app.core.logging import get_logger
from app.crud.settings import get_settings
from app.services.email_processor import (
    ProcessingInProgressError,
    start_background_email_processing,
)

logger = get_logger(__name__)

IDLE_RENEW_SECONDS: float = 20 * 60
IDLE_POLL_INTERVAL_SECONDS: float = 1.0
IMAP_CONNECT_TIMEOUT_SECONDS: int = 30
BACKOFF_INITIAL_SECONDS: float = 5.0
BACKOFF_MAX_SECONDS: float = 300.0

_MAX_PRELUDE_LINES = 100
_MAX_DONE_RESPONSE_LINES = 200

_EXISTS_OR_RECENT_RE = re.compile(rb"^\*\s+\d+\s+(?:EXISTS|RECENT)\b", re.IGNORECASE)
_BYE_RE = re.compile(rb"^\*\s+BYE\b", re.IGNORECASE)

_IdleOutcome = Literal["event", "renew", "stop", "disconnected"]
_SessionResult = Literal["unsupported", "stopped", "reconnect"]


@dataclass(frozen=True)
class _ImapIdleConfig:
    """Immutable snapshot of IMAP settings used by an IDLE watcher session."""

    imap_server: str
    imap_port: int
    imap_use_starttls: bool
    imap_username: str
    imap_password: str
    search_folder: str


_lifecycle_lock = threading.RLock()
_state_lock = threading.Lock()
_stop_event = threading.Event()
_watcher_thread: threading.Thread | None = None
_active_mail: imaplib.IMAP4 | None = None
_idle_active = False


def _next_backoff_delay(
    current_delay: float,
    *,
    initial_delay: float = BACKOFF_INITIAL_SECONDS,
    max_delay: float = BACKOFF_MAX_SECONDS,
) -> float:
    """Compute the next exponential backoff delay, capped at max_delay."""
    if current_delay <= 0:
        return min(initial_delay, max_delay)
    return min(current_delay * 2.0, max_delay)


def _set_idle_active(
    active: bool,
    *,
    stop_event: threading.Event | None = None,
) -> None:
    """Update the thread-safe active IDLE status flag."""
    global _idle_active
    with _state_lock:
        if (
            stop_event is not None
            and _watcher_thread is not None
            and stop_event is not _stop_event
        ):
            return
        if active and stop_event is not None and stop_event.is_set():
            _idle_active = False
            return
        _idle_active = active


def is_imap_idle_active() -> bool:
    """Return True only when the watcher is connected and actively idling."""
    with _state_lock:
        return _idle_active


def _set_active_mail(
    mail: imaplib.IMAP4,
    *,
    stop_event: threading.Event,
) -> None:
    """Register the active IMAP connection for the current watcher run."""
    global _active_mail
    with _state_lock:
        if _watcher_thread is None or stop_event is _stop_event:
            _active_mail = mail


def _clear_active_mail(mail: imaplib.IMAP4) -> None:
    """Clear the active IMAP connection reference if it still matches mail."""
    global _active_mail
    with _state_lock:
        if _active_mail is mail:
            _active_mail = None


def _safe_close_connection(mail: imaplib.IMAP4 | None) -> None:
    """Close an IMAP connection cleanly without raising on teardown errors."""
    if mail is None:
        return
    try:
        mail.logout()
    except Exception:
        try:
            mail.shutdown()
        except Exception:
            pass


def _interrupt_active_connection() -> None:
    """Interrupt any active IMAP socket so a blocked watcher exits promptly."""
    with _state_lock:
        mail = _active_mail
    if mail is None:
        return
    try:
        sock = mail.socket()
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass
    try:
        mail.shutdown()
    except Exception:
        pass


def _load_idle_config() -> _ImapIdleConfig | None:
    """Load persisted IMAP settings when IDLE is enabled and credentials exist."""
    db = SessionLocal()
    try:
        db_settings = get_settings(db, with_password=True)
    except Exception as exc:
        logger.warning(f"Unable to load settings for IMAP IDLE watcher: {exc}")
        return None
    finally:
        db.close()

    if not bool(getattr(db_settings, "imap_idle_enabled", False)):
        logger.debug("IMAP IDLE is disabled in settings; watcher will not start.")
        return None

    server = (db_settings.imap_server or "").strip()
    username = (db_settings.imap_username or "").strip()
    password = db_settings.imap_password or ""
    if not server or not username or not password:
        logger.warning(
            "IMAP IDLE is enabled but IMAP settings are incomplete; watcher will not start."
        )
        return None

    return _ImapIdleConfig(
        imap_server=server,
        imap_port=int(db_settings.imap_port)
        if db_settings.imap_port is not None
        else 993,
        imap_use_starttls=bool(db_settings.imap_use_starttls),
        imap_username=username,
        imap_password=password,
        search_folder=db_settings.search_folder or "INBOX",
    )


def _is_tagged_completion(line: bytes, tag: bytes) -> tuple[bool, bytes]:
    """Check whether line is a tagged OK/NO/BAD completion for tag."""
    parts = line.strip().split(None, 2)
    if len(parts) < 2 or parts[0] != tag:
        return False, b""
    status = parts[1].upper()
    if status in (b"OK", b"NO", b"BAD"):
        return True, status
    return False, b""


def _has_buffered_input(mail: imaplib.IMAP4, sock: socket.socket) -> bool:
    """Return True when TLS or BufferedReader already holds unread bytes."""
    if isinstance(sock, ssl.SSLSocket) and sock.pending() > 0:
        return True

    mail_file = getattr(mail, "file", None)
    if not isinstance(mail_file, io.BufferedReader) or mail_file.closed:
        return False

    prev_timeout = sock.gettimeout()
    sock.setblocking(False)
    try:
        return bool(mail_file.peek(1))
    except (BlockingIOError, ssl.SSLWantReadError):
        return False
    finally:
        sock.settimeout(prev_timeout)


def _enter_idle(mail: imaplib.IMAP4) -> tuple[bytes, bool]:
    """Send an RFC 2177 IDLE command and wait for the continuation response.

    Returns ``(tag, event_received)`` where ``event_received`` is True if an
    untagged EXISTS or RECENT response arrived before the ``+`` continuation.
    """
    raw_tag = mail._new_tag()
    tag = raw_tag if isinstance(raw_tag, bytes) else str(raw_tag).encode("ascii")
    mail.send(tag + b" IDLE\r\n")

    event_received = False
    for _ in range(_MAX_PRELUDE_LINES):
        line = mail.readline()
        if not line:
            mail.tagged_commands.pop(tag, None)
            raise imaplib.IMAP4.abort("EOF while waiting for IMAP IDLE continuation")
        stripped = line.strip()
        if stripped.startswith(b"+"):
            return tag, event_received
        if _BYE_RE.match(stripped):
            mail.tagged_commands.pop(tag, None)
            raise imaplib.IMAP4.abort(
                f"IMAP server sent BYE before IDLE continuation: {stripped!r}"
            )
        if _EXISTS_OR_RECENT_RE.match(stripped):
            event_received = True
            continue
        matched, status = _is_tagged_completion(stripped, tag)
        if matched:
            mail.tagged_commands.pop(tag, None)
            raise imaplib.IMAP4.error(
                f"IMAP IDLE rejected ({status.decode('ascii', 'ignore')}): {stripped!r}"
            )

    mail.tagged_commands.pop(tag, None)
    raise imaplib.IMAP4.abort(
        "Exceeded maximum lines waiting for IMAP IDLE continuation"
    )


def _exit_idle(
    mail: imaplib.IMAP4,
    tag: bytes,
    *,
    best_effort: bool = False,
) -> tuple[bool, bool]:
    """Send DONE to end IMAP IDLE and read until the tagged completion.

    Returns ``(completed_ok, event_received)`` where ``event_received`` is True
    if an untagged EXISTS or RECENT response arrived before the tagged reply.
    """
    event_received = False
    try:
        mail.send(b"DONE\r\n")
        for _ in range(_MAX_DONE_RESPONSE_LINES):
            line = mail.readline()
            if not line:
                if best_effort:
                    return False, event_received
                raise imaplib.IMAP4.abort(
                    "EOF while waiting for IMAP IDLE DONE completion"
                )
            stripped = line.strip()
            if _BYE_RE.match(stripped):
                if best_effort:
                    return False, event_received
                raise imaplib.IMAP4.abort(
                    f"IMAP server sent BYE during IDLE DONE: {stripped!r}"
                )
            if _EXISTS_OR_RECENT_RE.match(stripped):
                event_received = True
                continue
            matched, status = _is_tagged_completion(stripped, tag)
            if matched:
                if status == b"OK":
                    return True, event_received
                if best_effort:
                    return False, event_received
                raise imaplib.IMAP4.error(
                    f"IMAP IDLE DONE failed ({status.decode('ascii', 'ignore')}): {stripped!r}"
                )
        if best_effort:
            return False, event_received
        raise imaplib.IMAP4.abort(
            "Exceeded maximum lines waiting for IMAP IDLE DONE completion"
        )
    except Exception:
        if best_effort:
            return False, event_received
        raise
    finally:
        mail.tagged_commands.pop(tag, None)


def _trigger_email_processing() -> None:
    """Trigger background email processing while safely ignoring overlap."""
    try:
        start_background_email_processing()
        logger.info("IMAP IDLE detected new mail; triggered background email sync.")
    except ProcessingInProgressError:
        logger.debug(
            "IMAP IDLE detected new mail, but email processing is already in progress."
        )
    except Exception as exc:
        logger.error(
            f"IMAP IDLE failed to trigger background email processing: {exc}",
            exc_info=True,
        )


def _wait_for_idle_event(
    mail: imaplib.IMAP4,
    stop_event: threading.Event,
    *,
    renew_seconds: float = IDLE_RENEW_SECONDS,
    poll_interval: float = IDLE_POLL_INTERVAL_SECONDS,
) -> _IdleOutcome:
    """Wait in IMAP IDLE for new mail, renewal timeout, stop signal, or disconnect."""
    sock = mail.socket()
    if sock is None:
        return "disconnected"
    deadline = time.monotonic() + renew_seconds

    while not stop_event.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "renew"

        wait_timeout = min(poll_interval, remaining)
        if _has_buffered_input(mail, sock):
            readable = True
        else:
            ready, _, _ = select.select([sock], [], [], wait_timeout)
            readable = bool(ready)

        if not readable:
            continue

        try:
            line = mail.readline()
        except (ssl.SSLWantReadError, TimeoutError):
            continue

        if not line:
            logger.info("IMAP IDLE connection closed by remote server (EOF).")
            return "disconnected"

        stripped = line.strip()
        if _BYE_RE.match(stripped):
            logger.info(f"IMAP IDLE received BYE from server: {stripped!r}")
            return "disconnected"

        if _EXISTS_OR_RECENT_RE.match(stripped):
            logger.debug(f"IMAP IDLE received mailbox notification: {stripped!r}")
            return "event"

        logger.debug(f"IMAP IDLE ignoring untagged server response: {stripped!r}")

    return "stop"


def _run_idle_session(
    config: _ImapIdleConfig,
    stop_event: threading.Event,
    *,
    on_healthy: Callable[[], None] | None = None,
) -> _SessionResult:
    """Connect, verify IDLE capability, select readonly mailbox, and idle until exit."""
    mail = open_imap_connection(
        config.imap_server,
        port=config.imap_port,
        use_starttls=config.imap_use_starttls,
        timeout=IMAP_CONNECT_TIMEOUT_SECONDS,
    )
    _set_active_mail(mail, stop_event=stop_event)
    try:
        if stop_event.is_set():
            return "stopped"

        mail.login(config.imap_username, config.imap_password)
        send_client_id(mail)

        if not advertises_capability(mail, "IDLE"):
            logger.warning(
                f"IMAP server '{config.imap_server}' does not advertise RFC 2177 IDLE; "
                "exiting IDLE watcher and falling back to interval scheduler."
            )
            return "unsupported"

        status, messages = mail.select(
            quote_mailbox(config.search_folder), readonly=True
        )
        if status != "OK":
            raise RuntimeError(
                f"Failed to select mailbox '{config.search_folder}' in readonly mode "
                f"(status={status}, messages={messages})"
            )

        while not stop_event.is_set():
            tag, prelude_event = _enter_idle(mail)
            _set_idle_active(True, stop_event=stop_event)
            try:
                if prelude_event:
                    outcome: _IdleOutcome = "event"
                else:
                    outcome = _wait_for_idle_event(mail, stop_event)
            finally:
                _set_idle_active(False, stop_event=stop_event)

            if outcome == "stop":
                _exit_idle(mail, tag, best_effort=True)
                return "stopped"

            if outcome == "disconnected":
                mail.tagged_commands.pop(tag, None)
                return "reconnect"

            if outcome == "event":
                _exit_idle(mail, tag, best_effort=False)
                if on_healthy is not None:
                    on_healthy()
                _trigger_email_processing()
                continue

            # Periodic RFC 2177 renewal after IDLE_RENEW_SECONDS.
            _, renew_event = _exit_idle(mail, tag, best_effort=False)
            if on_healthy is not None:
                on_healthy()
            logger.debug("IMAP IDLE renewed after timeout; re-entering IDLE.")
            if renew_event:
                _trigger_email_processing()

        return "stopped"
    finally:
        _set_idle_active(False, stop_event=stop_event)
        _safe_close_connection(mail)
        _clear_active_mail(mail)


def _watch_loop(config: _ImapIdleConfig, stop_event: threading.Event) -> None:
    """Run the IMAP IDLE watcher loop with exponential backoff until stopped."""
    backoff_delay = BACKOFF_INITIAL_SECONDS

    def _reset_backoff() -> None:
        nonlocal backoff_delay
        backoff_delay = BACKOFF_INITIAL_SECONDS

    logger.info(
        f"Starting IMAP IDLE watcher for {config.imap_server}:{config.imap_port} "
        f"(folder={config.search_folder!r})"
    )

    while not stop_event.is_set():
        try:
            result = _run_idle_session(
                config,
                stop_event,
                on_healthy=_reset_backoff,
            )
        except Exception as exc:
            if stop_event.is_set():
                logger.debug(f"IMAP IDLE session interrupted during shutdown: {exc}")
                break
            logger.warning(
                f"IMAP IDLE connection error on '{config.imap_server}': {exc}. "
                f"Reconnecting in {backoff_delay:.0f}s."
            )
            if stop_event.wait(backoff_delay):
                break
            backoff_delay = _next_backoff_delay(backoff_delay)
            continue

        if result == "unsupported":
            break
        if result == "stopped" or stop_event.is_set():
            break

        logger.info(
            f"IMAP IDLE disconnected from '{config.imap_server}'. "
            f"Reconnecting in {backoff_delay:.0f}s."
        )
        if stop_event.wait(backoff_delay):
            break
        backoff_delay = _next_backoff_delay(backoff_delay)

    _set_idle_active(False, stop_event=stop_event)
    logger.info("IMAP IDLE watcher stopped.")


def start_imap_idle_watcher() -> bool:
    """Start the background IMAP IDLE watcher thread if enabled and configured."""
    global _idle_active, _stop_event, _watcher_thread
    with _lifecycle_lock:
        with _state_lock:
            existing_thread = _watcher_thread
            existing_stop_event = _stop_event
        if (
            existing_thread is not None
            and existing_thread.is_alive()
            and not existing_stop_event.is_set()
        ):
            logger.debug("IMAP IDLE watcher is already running.")
            return True

        config = _load_idle_config()
        if config is None:
            return False

        run_stop_event = threading.Event()
        thread = threading.Thread(
            target=_watch_loop,
            args=(config, run_stop_event),
            name="letterfeed-imap-idle",
            daemon=True,
        )
        with _state_lock:
            _stop_event = run_stop_event
            _idle_active = False
            _watcher_thread = thread
        thread.start()
        return True


def stop_imap_idle_watcher(timeout: float = 5.0) -> None:
    """Signal the IMAP IDLE watcher to stop, interrupt any active connection, and join."""
    global _idle_active, _watcher_thread
    with _lifecycle_lock:
        with _state_lock:
            stop_event = _stop_event
            thread = _watcher_thread
        stop_event.set()

        if thread is None:
            _set_idle_active(False)
            return

        if thread is threading.current_thread():
            _set_idle_active(False)
            return

        effective_timeout = max(0.0, timeout)
        grace_timeout = min(effective_timeout * 0.5, 1.25)
        if thread.is_alive() and grace_timeout > 0:
            thread.join(timeout=grace_timeout)

        if thread.is_alive():
            _interrupt_active_connection()
            remaining = max(0.0, effective_timeout - grace_timeout)
            thread.join(timeout=remaining)

        with _state_lock:
            if thread.is_alive():
                logger.warning(
                    f"IMAP IDLE watcher thread did not exit within {timeout:.1f}s."
                )
            else:
                _watcher_thread = None
            _idle_active = False


def restart_imap_idle_watcher() -> bool:
    """Stop any active IMAP IDLE watcher and start a fresh one from current settings."""
    with _lifecycle_lock:
        stop_imap_idle_watcher()
        return start_imap_idle_watcher()
