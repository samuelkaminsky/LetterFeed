"""IMAP utility functions for connecting to mail servers and fetching folders."""

import imaplib
import re
import ssl
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version

from app.core.logging import get_logger

logger = get_logger(__name__)


def _get_app_version() -> str:
    """Return the installed backend package version, falling back to 0.4.0."""
    try:
        return version("letterfeed-backend")
    except PackageNotFoundError:
        return "0.4.0"


def _validate_port(port: int) -> int:
    """Validate that an IMAP port is in the TCP port range."""
    if not (1 <= port <= 65535):
        raise ValueError(f"IMAP port must be between 1 and 65535, got {port}")
    return port


def parse_imap_host_port(server: str, default_port: int = 993) -> tuple[str, int]:
    """Parse an IMAP server string into a host and validated port tuple.

    Supports plain hostnames, ``host:port``, and bracketed IPv6 literals such
    as ``[::1]:1143`` or ``[::1]``.
    """
    cleaned = server.strip()
    if not cleaned:
        raise ValueError("IMAP server must not be empty")

    if cleaned.startswith("["):
        close_idx = cleaned.find("]")
        if close_idx == -1:
            raise ValueError(f"Invalid IPv6 IMAP server address: {server!r}")
        host = cleaned[1:close_idx]
        if not host:
            raise ValueError(f"Invalid IPv6 IMAP server address: {server!r}")
        rest = cleaned[close_idx + 1 :]
        if not rest:
            return host, _validate_port(default_port)
        if not rest.startswith(":"):
            raise ValueError(f"Invalid IMAP server address: {server!r}")
        port_part = rest[1:]
        if not port_part.isascii() or not port_part.isdigit():
            raise ValueError(f"Invalid IMAP port in server address: {server!r}")
        return host, _validate_port(int(port_part))

    if cleaned.count(":") == 1:
        host, port_part = cleaned.split(":", 1)
        if not host:
            raise ValueError(f"Invalid IMAP server address: {server!r}")
        if not port_part.isascii() or not port_part.isdigit():
            raise ValueError(f"Invalid IMAP port in server address: {server!r}")
        return host, _validate_port(int(port_part))

    return cleaned, _validate_port(default_port)


def _safe_close_imap(mail: imaplib.IMAP4) -> None:
    """Close an IMAP connection cleanly without masking prior exceptions."""
    try:
        mail.logout()
    except Exception:
        try:
            mail.shutdown()
        except Exception:
            pass


def open_imap_connection(
    server: str,
    port: int = 993,
    use_starttls: bool = False,
    timeout: int = 15,
) -> imaplib.IMAP4:
    """Open an IMAP4 connection using implicit SSL or STARTTLS."""
    host, resolved_port = parse_imap_host_port(server, default_port=port)
    if use_starttls:
        mail = imaplib.IMAP4(host, port=resolved_port, timeout=timeout)
        try:
            mail.starttls(ssl_context=ssl.create_default_context())
        except Exception:
            try:
                mail.shutdown()
            except Exception:
                pass
            raise
        return mail
    return imaplib.IMAP4_SSL(host, port=resolved_port, timeout=timeout)


def parse_folder_name(folder_str: str) -> str | None:
    """Parse folder name from an IMAP LIST response line."""
    match = re.search(r'"([^"]+)"\s*$', folder_str)
    if match:
        return match.group(1)
    parts = folder_str.split()
    if parts:
        return parts[-1].strip('"')
    return None


def quote_mailbox(name: str) -> str:
    """Quote a mailbox name for use in SELECT/COPY.

    imaplib passes mailbox arguments through verbatim, so names containing
    spaces (e.g. "Newsletter Archive") are sent as two atoms and rejected by
    the server. Always quoting is safe under RFC 3501; a name the operator has
    already wrapped in quotes is normalised first so it isn't double-quoted.
    """
    if len(name) >= 2 and name[0] == name[-1] == '"':
        name = name[1:-1]
    name = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{name}"'


def _normalize_capabilities(capabilities: Iterable[str | bytes]) -> set[str]:
    """Normalize IMAP capability tokens to uppercase strings."""
    return {
        capability.decode("ascii", "ignore").upper()
        if isinstance(capability, bytes)
        else str(capability).upper()
        for capability in capabilities
    }


def advertises_capability(mail: imaplib.IMAP4, capability: str) -> bool:
    """Check for an IMAP capability, re-querying after login if needed.

    imaplib caches the capabilities sent before authentication; some servers
    only advertise extensions such as ID or MOVE once logged in.
    """
    target = capability.upper()
    if target in _normalize_capabilities(getattr(mail, "capabilities", ())):
        return True
    try:
        typ, data = mail.capability()
    except Exception as e:
        logger.debug(f"Failed to refresh IMAP capabilities: {e}")
        return False
    if typ != "OK" or not data:
        return False
    tokens: list[str | bytes] = []
    for entry in data:
        if isinstance(entry, (bytes, str)):
            tokens.extend(entry.split())
    normalized = _normalize_capabilities(tokens)
    if normalized:
        try:
            mail.capabilities = tuple(sorted(normalized))
        except (AttributeError, TypeError):
            pass
    return target in normalized


def advertises_move(mail: imaplib.IMAP4) -> bool:
    """Check whether the IMAP server advertises RFC 6851 MOVE support."""
    return advertises_capability(mail, "MOVE")


def advertises_uidplus(mail: imaplib.IMAP4) -> bool:
    """Check whether the IMAP server advertises RFC 4315 UIDPLUS support."""
    return advertises_capability(mail, "UIDPLUS")


def send_client_id(mail: imaplib.IMAP4) -> None:
    """Send IMAP client identity for providers that require RFC 2971 ID."""
    if not advertises_capability(mail, "ID"):
        logger.debug("IMAP server does not advertise RFC 2971 ID, skipping")
        return

    imaplib.Commands.setdefault("ID", ("AUTH", "SELECTED"))
    app_version = _get_app_version()
    try:
        mail._simple_command(
            "ID",
            f'("name" "LetterFeed" "version" "{app_version}" "vendor" "LetterFeed")',
        )
    except Exception as e:
        logger.warning(f"Failed to send IMAP ID command: {e}")


@contextmanager
def _imap_connection(
    server: str,
    timeout: int = 15,
    port: int = 993,
    use_starttls: bool = False,
) -> Iterator[imaplib.IMAP4]:
    """Open an IMAP4 connection and ensure logout/socket cleanup on exit."""
    mail = open_imap_connection(
        server, port=port, use_starttls=use_starttls, timeout=timeout
    )
    try:
        yield mail
    finally:
        _safe_close_imap(mail)


def _test_imap_connection(
    server: str,
    username: str,
    password: str | None,
    port: int = 993,
    use_starttls: bool = False,
) -> tuple[bool, str]:
    """Test the IMAP connection with the given credentials."""
    if not server or not username or not password:
        return False, "IMAP server, username, and password are required."

    logger.info(f"Testing IMAP connection to {server} for user {username}")
    try:
        with _imap_connection(
            server, timeout=15, port=port, use_starttls=use_starttls
        ) as mail:
            mail.login(username, password)
            send_client_id(mail)
        logger.info("IMAP connection successful")
        return True, "Connection successful"
    except Exception as e:
        logger.error(f"IMAP connection failed: {e}")
        return False, str(e)


def get_folders(
    server: str,
    username: str,
    password: str | None,
    port: int = 993,
    use_starttls: bool = False,
) -> list[str]:
    """Fetch a list of IMAP folders from the mail server."""
    if not server or not username or not password:
        logger.debug("IMAP credentials incomplete; skipping folder fetch.")
        return []

    logger.info(f"Fetching IMAP folders from {server} for user {username}")
    try:
        with _imap_connection(
            server, timeout=15, port=port, use_starttls=use_starttls
        ) as mail:
            mail.login(username, password)
            send_client_id(mail)
            status, folders = mail.list()
        if status == "OK" and folders:
            folder_list: list[str] = []
            for folder in folders:
                if not isinstance(folder, bytes):
                    continue
                try:
                    folder_str = folder.decode("utf-8", "ignore")
                    parsed_name = parse_folder_name(folder_str)
                    if parsed_name:
                        folder_list.append(parsed_name)
                except Exception as ex:
                    logger.warning(f"Failed to parse folder line {folder!r}: {ex}")
            logger.info(f"Found {len(folder_list)} folders")
            return folder_list
        logger.warning(f"Failed to list IMAP folders, status: {status}")
        return []
    except Exception as e:
        logger.error(f"Error fetching IMAP folders: {e}")
        return []
