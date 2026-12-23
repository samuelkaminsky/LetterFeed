import imaplib
from email.message import Message
from unittest.mock import MagicMock, call, patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.imap import get_folders
from app.crud.entries import get_entries_by_newsletter
from app.crud.newsletters import create_newsletter, get_newsletters
from app.crud.settings import create_or_update_settings
from app.models.newsletters import Newsletter
from app.schemas.newsletters import NewsletterCreate
from app.schemas.settings import Settings, SettingsCreate
from app.services.email_processor import (
    _process_single_email,
    _send_notification_email,
    process_emails,
)


def _make_uid_mock(
    *,
    fetch_payload: bytes | None = None,
    search_uids: bytes = b"1",
    copy_status: tuple[str, list[bytes]] = ("OK", [b"[COPYUID ...]"]),
    move_status: tuple[str, list[bytes]] = ("OK", [b"[COPYUID ...]"]),
):
    """Build a side_effect callable dispatching IMAP UID commands."""

    def _uid(command: str, *args: str):
        if command == "SEARCH":
            return ("OK", [search_uids])
        if command == "FETCH":
            if fetch_payload is None:
                return ("NO", [])
            return ("OK", [(b"1 (UID 1 RFC822)", fetch_payload)])
        if command == "COPY":
            return copy_status
        if command == "MOVE":
            return move_status
        if command == "STORE":
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

    return _uid


def _setup_test_email_processing(
    db_session: Session,
    newsletter_create_data: NewsletterCreate,
    settings_create_data: SettingsCreate,
) -> tuple[MagicMock, Newsletter, Settings]:
    """Help to set up mocks and data for email processing tests."""
    settings = create_or_update_settings(db_session, settings_create_data)
    newsletter = create_newsletter(db_session, newsletter_create_data)

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    msg = Message()
    msg["From"] = newsletter_create_data.sender_emails[0]
    msg["Subject"] = "Test Email"
    msg["Message-ID"] = "<test-message-id>"
    msg.set_payload("<html><body><p>Original Body</p></body></html>", "utf-8")
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    return mock_mail, newsletter, settings


def test_process_single_email_with_newsletter_move_folder(db_session: Session):
    """Test that the per-newsletter move_to_folder is used, overriding the global setting."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        move_to_folder="GlobalArchive",
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        move_to_folder="NewsletterArchive",
    )
    mock_mail, newsletter, settings = _setup_test_email_processing(
        db_session, newsletter_data, settings_data
    )
    sender_map = {newsletter.senders[0].email: newsletter}

    deleted = _process_single_email("1", mock_mail, db_session, sender_map, settings)

    assert deleted is True
    mock_mail.uid.assert_any_call("COPY", "1", '"NewsletterArchive"')
    mock_mail.uid.assert_any_call("STORE", "1", "+FLAGS", "\\Deleted")


def test_process_single_email_with_global_move_folder(db_session: Session):
    """Test that the global move_to_folder is used when the per-newsletter one is not set."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        move_to_folder="GlobalArchive",
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter", sender_emails=["test@example.com"]
    )
    mock_mail, newsletter, settings = _setup_test_email_processing(
        db_session, newsletter_data, settings_data
    )
    sender_map = {newsletter.senders[0].email: newsletter}

    deleted = _process_single_email("1", mock_mail, db_session, sender_map, settings)

    assert deleted is True
    mock_mail.uid.assert_any_call("COPY", "1", '"GlobalArchive"')
    mock_mail.uid.assert_any_call("STORE", "1", "+FLAGS", "\\Deleted")


def test_process_single_email_not_deleted_when_copy_fails(db_session: Session):
    """A failed COPY must not flag the email for deletion (avoids data loss)."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        move_to_folder="GlobalArchive",
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter", sender_emails=["test@example.com"]
    )
    mock_mail, newsletter, settings = _setup_test_email_processing(
        db_session, newsletter_data, settings_data
    )
    msg = Message()
    msg["From"] = "test@example.com"
    msg["Subject"] = "Test Email"
    msg["Message-ID"] = "<test-message-id>"
    msg.set_payload("<html><body><p>Original Body</p></body></html>", "utf-8")
    mock_mail.uid.side_effect = _make_uid_mock(
        fetch_payload=msg.as_bytes(),
        copy_status=("NO", [b"[TRYCREATE] Mailbox does not exist"]),
    )
    sender_map = {newsletter.senders[0].email: newsletter}

    deleted = _process_single_email("1", mock_mail, db_session, sender_map, settings)

    assert deleted is False
    mock_mail.uid.assert_any_call("COPY", "1", '"GlobalArchive"')
    delete_calls = [
        c
        for c in mock_mail.uid.call_args_list
        if c.args == ("STORE", "1", "+FLAGS", "\\Deleted")
    ]
    assert delete_calls == []


@patch("app.services.email_processor._connect_to_imap_detailed")
def test_process_emails_uses_newsletter_search_folder(
    mock_connect_detailed,
    db_session: Session,
):
    """Test that the per-newsletter search_folder is used, overriding the global setting."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        search_folder="GlobalInbox",
    )
    create_or_update_settings(db_session, settings_data)

    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        search_folder="NewsletterInbox",
    )
    create_newsletter(db_session, newsletter_data)

    mock_connect_detailed.return_value = (None, "connect failed")

    process_emails(db_session)

    mock_connect_detailed.assert_called_once()
    call_args = mock_connect_detailed.call_args[0]
    assert call_args[1] == "NewsletterInbox"


@patch("app.services.email_processor._connect_to_imap_detailed")
def test_process_emails_uses_global_search_folder(
    mock_connect_detailed,
    db_session: Session,
):
    """Test that the global search_folder is used when the per-newsletter one is not set."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        search_folder="GlobalInbox",
    )
    create_or_update_settings(db_session, settings_data)

    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        search_folder=None,
    )
    create_newsletter(db_session, newsletter_data)

    mock_connect_detailed.return_value = (None, "connect failed")

    process_emails(db_session)

    mock_connect_detailed.assert_called_once()
    call_args = mock_connect_detailed.call_args[0]
    assert call_args[1] == "GlobalInbox"


@patch("app.services.email_processor._extract_and_clean_html")
def test_process_single_email_with_content_extraction(
    mock_extract_clean,
    db_session: Session,
):
    """Test that the cleaning function is called when extract_content is True."""
    mock_extract_clean.return_value = {
        "title": "Extracted Title",
        "body": "Extracted Body",
    }
    settings_data = SettingsCreate(
        imap_server="test.com", imap_username="test", imap_password="password"
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        extract_content=True,
    )
    mock_mail, newsletter, settings = _setup_test_email_processing(
        db_session, newsletter_data, settings_data
    )
    sender_map = {newsletter.senders[0].email: newsletter}

    with patch("app.services.email_processor.create_entry") as mock_create_entry:
        _process_single_email("1", mock_mail, db_session, sender_map, settings)

    mock_extract_clean.assert_called_once()
    mock_create_entry.assert_called_once()
    entry_create_arg = mock_create_entry.call_args[0][1]
    assert entry_create_arg.body == "Extracted Body"
    assert entry_create_arg.subject == "Test Email"


def test_process_single_email_sanitizes_body_without_extraction(db_session: Session):
    """Raw email HTML must be sanitized even when extract_content is disabled."""
    settings_data = SettingsCreate(
        imap_server="test.com", imap_username="test", imap_password="password"
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        extract_content=False,
    )
    settings = create_or_update_settings(db_session, settings_data)
    newsletter = create_newsletter(db_session, newsletter_data)

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    msg = Message()
    msg["From"] = "test@example.com"
    msg["Subject"] = "Malicious Email"
    msg["Message-ID"] = "<test-message-id-xss>"
    malicious = (
        "<p>Hello</p>"
        "<script>alert(1)</script>"
        '<img src=x onerror="alert(2)">'
        '<a href="javascript:alert(3)">click</a>'
    )
    msg.set_payload(malicious, "utf-8")
    msg.set_type("text/html")
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    sender_map = {newsletter.senders[0].email: newsletter}

    with patch("app.services.email_processor.create_entry") as mock_create_entry:
        _process_single_email("1", mock_mail, db_session, sender_map, settings)

    mock_create_entry.assert_called_once()
    stored_body = mock_create_entry.call_args[0][1].body
    assert "<script>" not in stored_body
    assert "onerror" not in stored_body
    assert "javascript:" not in stored_body
    assert "Hello" in stored_body


def test_process_single_email_with_encoded_from_header(db_session: Session):
    """Test that an encoded From header is correctly decoded for the newsletter name."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auto_add_new_senders=True,
    )
    settings = create_or_update_settings(db_session, settings_data)

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    msg = Message()
    from_header = "=?utf-8?B?0JrQuNGA0LjQu9C7?= <test@example.com>"
    msg["From"] = from_header
    msg["Subject"] = "Test Email"
    msg["Message-ID"] = "<test-message-id-encoded-from>"
    msg.set_payload("<html><body><p>Body</p></body></html>", "utf-8")
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    sender_map = {}

    _process_single_email("1", mock_mail, db_session, sender_map, settings)

    newsletters = get_newsletters(db_session)
    assert len(newsletters) == 1
    assert newsletters[0].name == "Кирилл"
    assert newsletters[0].senders[0].email == "test@example.com"


def test_process_single_email_with_null_bytes_in_body(db_session: Session):
    """Test that an email with NULL bytes in its body is handled gracefully."""
    settings_data = SettingsCreate(
        imap_server="test.com", imap_username="test", imap_password="password"
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        extract_content=True,
    )
    settings = create_or_update_settings(db_session, settings_data)
    newsletter = create_newsletter(db_session, newsletter_data)

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    msg = Message()
    msg["From"] = "test@example.com"
    msg["Subject"] = "Test Email with NULLs"
    msg["Message-ID"] = "<test-message-id-nulls>"
    body_with_nulls = "<html><body><p>Hello\x00 World</p></body></html>"
    msg.set_payload(body_with_nulls, "utf-8")
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    sender_map = {newsletter.senders[0].email: newsletter}

    with (
        patch("app.services.email_processor.logger") as mock_logger,
        patch("app.services.email_processor.create_entry") as mock_create_entry,
    ):
        with patch("app.services.email_processor.Document") as mock_document:
            mock_document.side_effect = ValueError("Simulated lxml failure")
            _process_single_email("1", mock_mail, db_session, sender_map, settings)

            any_warning_call = any(
                "Failed to extract content" in call_args[0][0]
                for call_args in mock_logger.warning.call_args_list
            )
            assert any_warning_call, (
                "Expected a warning log containing 'Failed to extract content'"
            )

        mock_create_entry.assert_called_once()
        entry_create_arg = mock_create_entry.call_args[0][1]
        assert "\x00" not in entry_create_arg.body
        assert "Hello World" in entry_create_arg.body


def test_process_single_email_already_processed_still_archived(db_session: Session):
    """Test that a previously processed email is still marked as read and archived."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        move_to_folder="GlobalArchive",
        mark_as_read=True,
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
    )
    mock_mail, newsletter, settings = _setup_test_email_processing(
        db_session, newsletter_data, settings_data
    )
    sender_map = {newsletter.senders[0].email: newsletter}

    from app.crud.entries import create_entry
    from app.schemas.entries import EntryCreate

    entry_schema = EntryCreate(
        subject="Test Email",
        body="Already Processed Body",
        message_id="<test-message-id>",
    )
    create_entry(db_session, entry_schema, newsletter.id)

    with patch("app.services.email_processor.create_entry") as mock_create_entry:
        deleted = _process_single_email(
            "1", mock_mail, db_session, sender_map, settings
        )

    assert deleted is True
    assert mock_mail.uid.call_args_list == [
        call(
            "FETCH",
            "1",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        ),
        call("STORE", "1", "+FLAGS", "\\Seen"),
        call("COPY", "1", '"GlobalArchive"'),
        call("STORE", "1", "+FLAGS", "\\Deleted"),
    ]
    mock_create_entry.assert_not_called()


def test_find_archive_folder():
    """Test that _find_archive_folder correctly auto-detects Archive folders."""
    from app.services.email_processor import _find_archive_folder

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Archive) "/" "ServerArchive"',
            b'(\\HasNoChildren) "/" "Trash"',
        ],
    )
    assert _find_archive_folder(mock_mail) == "ServerArchive"

    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren) "/" "Archive"',
        ],
    )
    assert _find_archive_folder(mock_mail) == "Archive"

    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren) "/" "archived"',
        ],
    )
    assert _find_archive_folder(mock_mail) == "archived"

    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren) "/" "All Mail"',
            b'(\\HasNoChildren) "/" "archived"',
        ],
    )
    assert _find_archive_folder(mock_mail) == "archived"


def test_process_single_email_with_auto_detected_archive_fallback(db_session: Session):
    """Test that fallback detected_archive is used when no folder is explicitly set."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        move_to_folder=None,
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        move_to_folder=None,
    )
    mock_mail, newsletter, settings = _setup_test_email_processing(
        db_session, newsletter_data, settings_data
    )
    sender_map = {newsletter.senders[0].email: newsletter}

    _process_single_email(
        "1",
        mock_mail,
        db_session,
        sender_map,
        settings,
        detected_archive="DetectedArchive",
    )

    mock_mail.uid.assert_any_call("COPY", "1", '"DetectedArchive"')
    mock_mail.uid.assert_any_call("STORE", "1", "+FLAGS", "\\Deleted")


def test_process_single_email_malformed_date_and_missing_subject(db_session: Session):
    """Malformed Date and missing Subject headers should not raise exceptions."""
    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            move_to_folder=None,
        ),
    )
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="Fallback Header NL", sender_emails=["hdr@example.com"]),
    )

    msg = Message()
    msg["From"] = "hdr@example.com"
    msg["Message-ID"] = "<malformed-date-missing-subject>"
    msg["Date"] = "not-a-valid-rfc2822-date"
    msg.set_payload("<html><body><p>Body</p></body></html>", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    deleted = _process_single_email(
        "1",
        mock_mail,
        db_session,
        {"hdr@example.com": [newsletter]},
        settings,
    )
    assert deleted is False
    entries = get_entries_by_newsletter(db_session, newsletter.id)
    assert len(entries) == 1
    assert entries[0].subject == "(No Subject)"
    assert entries[0].received_at is not None


def test_process_emails_skips_inactive_newsletter_and_does_not_revive(
    db_session: Session,
):
    """Inactive newsletters are skipped even when auto_add_new_senders is enabled."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            auto_add_new_senders=True,
            move_to_folder="Archive",
        ),
    )
    inactive_nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Paused NL",
            sender_emails=["paused@example.com"],
            is_active=False,
        ),
    )

    msg = Message()
    msg["From"] = "paused@example.com"
    msg["Subject"] = "Should Be Skipped"
    msg["Message-ID"] = "<paused-msg-1>"
    msg.set_payload("<html><body><p>Ignored</p></body></html>", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
        process_emails(db_session)

    fetch_calls = [c for c in mock_mail.uid.call_args_list if c.args[0] == "FETCH"]
    assert len(fetch_calls) == 1
    assert len(get_newsletters(db_session)) == 1
    assert get_entries_by_newsletter(db_session, inactive_nl.id) == []
    mock_mail.expunge.assert_not_called()


def test_process_emails_empty_folder_auto_add_detects_archive_and_expunges(
    db_session: Session,
):
    """Auto-add with no existing newsletters detects Archive and calls expunge iff Deleted."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            auto_add_new_senders=True,
            move_to_folder=None,
        ),
    )

    msg = Message()
    msg["From"] = "Auto NL <auto@example.com>"
    msg["Subject"] = "Hello Auto"
    msg["Message-ID"] = "<auto-msg-1>"
    msg.set_payload("<html><body><p>Content</p></body></html>", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.list.return_value = (
        "OK",
        [b'(\\HasNoChildren \\Archive) "/" "Archive"'],
    )
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
        process_emails(db_session)

    mock_mail.list.assert_called_once()
    mock_mail.uid.assert_any_call("COPY", "1", '"Archive"')
    mock_mail.uid.assert_any_call("STORE", "1", "+FLAGS", "\\Deleted")
    mock_mail.expunge.assert_called_once()

    mock_mail.expunge.reset_mock()
    mock_mail.uid.side_effect = _make_uid_mock(search_uids=b"")
    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
        process_emails(db_session)

    mock_mail.expunge.assert_not_called()


def test_send_notification_email_from_fallback_and_empty_guard():
    """Notification email falls back to imap_username and skips if no From exists."""
    with (
        patch("app.services.email_processor.env_settings") as mock_env,
        patch("app.services.email_processor.smtplib.SMTP") as mock_smtp_cls,
    ):
        mock_env.smtp_server = "smtp.example.com"
        mock_env.smtp_port = 587
        mock_env.notification_email_to = "dest@example.com"
        mock_env.smtp_username = ""
        mock_env.smtp_password = ""
        mock_env.imap_username = ""

        _send_notification_email("Test NL", "news@example.com", "http://feed/1")
        mock_smtp_cls.assert_not_called()

        _send_notification_email(
            "Test NL",
            "news@example.com",
            "http://feed/1",
            imap_username="imap@example.com",
        )
        mock_smtp = mock_smtp_cls.return_value.__enter__.return_value
        mock_smtp.send_message.assert_called_once()
        sent_msg = mock_smtp.send_message.call_args[0][0]
        assert sent_msg["From"] == "imap@example.com"


def test_get_folders_short_circuits_on_empty_credentials():
    """get_folders returns [] without opening an IMAP socket when creds are missing."""
    with patch("app.core.imap.imaplib.IMAP4_SSL") as mock_imap:
        assert get_folders("", "user", "pass") == []
        assert get_folders("imap.example.com", "", "pass") == []
        assert get_folders("imap.example.com", "user", "") == []
        mock_imap.assert_not_called()


def test_imap_process_endpoint_returns_generic_500_on_unexpected_error(
    client: TestClient,
):
    """POST /imap/process hides exception details on unexpected 500 errors."""
    with patch(
        "app.routers.imap.start_background_email_processing",
        side_effect=RuntimeError("sensitive-credential-leak"),
    ):
        response = client.post("/imap/process")

    assert response.status_code == 500
    assert response.json()["detail"] == "Internal server error during email processing."
    assert "sensitive-credential-leak" not in response.text


def test_process_single_email_skips_body_fetch_for_unmatched_sender(
    db_session: Session,
):
    """Unmatched senders only trigger a header fetch and never download the body."""
    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
        ),
    )
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="Subscribed NL", sender_emails=["sub@example.com"]),
    )

    msg = Message()
    msg["From"] = "other@example.com"
    msg["Subject"] = "Not A Newsletter"
    msg["Message-ID"] = "<unmatched-msg-1>"
    msg.set_payload("<html><body><p>Huge Attachment</p></body></html>", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    deleted = _process_single_email(
        "1",
        mock_mail,
        db_session,
        {"sub@example.com": [newsletter]},
        settings,
    )

    assert deleted is False
    assert mock_mail.uid.call_args_list == [
        call(
            "FETCH",
            "1",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        )
    ]


def test_process_single_email_synthetic_message_id_and_dedup(
    db_session: Session,
):
    """Emails without a Message-ID are ingested with a deterministic synthetic ID and deduped."""
    import hashlib
    from datetime import UTC, datetime, timedelta
    from email.utils import format_datetime

    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
        ),
    )
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="Subscribed NL", sender_emails=["sub@example.com"]),
    )

    date_hdr = format_datetime(
        datetime.now(UTC).replace(microsecond=0) - timedelta(days=1), usegmt=True
    )
    msg = Message()
    msg["From"] = "sub@example.com"
    msg["Subject"] = "Missing Message-ID"
    msg["Date"] = date_hdr
    msg.set_type("text/html")
    msg.set_payload("<html><body><p>Body</p></body></html>", "utf-8")

    expected_digest = hashlib.sha256(
        f"sub@example.com|{date_hdr}|Missing Message-ID".encode("utf-8")
    ).hexdigest()
    expected_id = f"<synthetic-{expected_digest}@letterfeed.local>"

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    _process_single_email(
        "1",
        mock_mail,
        db_session,
        {"sub@example.com": [newsletter]},
        settings,
    )
    entries = get_entries_by_newsletter(db_session, newsletter.id)
    assert len(entries) == 1
    assert entries[0].message_id == expected_id

    mock_mail.uid.reset_mock()
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())
    _process_single_email(
        "1",
        mock_mail,
        db_session,
        {"sub@example.com": [newsletter]},
        settings,
    )
    assert mock_mail.uid.call_args_list == [
        call(
            "FETCH",
            "1",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        )
    ]
    assert len(get_entries_by_newsletter(db_session, newsletter.id)) == 1


def test_process_single_email_does_not_archive_when_full_body_fetch_fails(
    db_session: Session,
):
    """A failed full body fetch leaves the email untouched instead of archiving it."""
    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            move_to_folder="Archive",
            mark_as_read=True,
        ),
    )
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="Subscribed NL", sender_emails=["sub@example.com"]),
    )

    header_bytes = (
        b"From: sub@example.com\r\n"
        b"Subject: Will Fail Body Fetch\r\n"
        b"Message-ID: <fail-body-1>\r\n\r\n"
    )
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = [
        (
            "OK",
            [
                (
                    b"1 (UID 1 BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT)])",
                    header_bytes,
                )
            ],
        ),
        ("NO", []),
    ]

    deleted = _process_single_email(
        "1",
        mock_mail,
        db_session,
        {"sub@example.com": [newsletter]},
        settings,
    )

    assert deleted is False
    assert mock_mail.uid.call_args_list == [
        call(
            "FETCH",
            "1",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        ),
        call("FETCH", "1", "(BODY.PEEK[])"),
    ]
    assert get_entries_by_newsletter(db_session, newsletter.id) == []


def test_process_emails_batches_header_fetch_and_only_downloads_matching_new_bodies(
    db_session: Session,
):
    """process_emails batches headers by UID and downloads bodies only for new matching mail."""
    from app.crud.entries import create_entry
    from app.schemas.entries import EntryCreate

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            move_to_folder="Archive",
            mark_as_read=True,
        ),
    )
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="Batch NL", sender_emails=["news@example.com"]),
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Old Issue",
            body="<p>Old</p>",
            message_id="<dup-msg-2>",
        ),
        newsletter.id,
    )

    header_1 = (
        b"From: spam@other.com\r\n"
        b"Subject: Unmatched\r\n"
        b"Message-ID: <unmatched-1>\r\n\r\n"
    )
    header_2 = (
        b"From: news@example.com\r\n"
        b"Subject: Old Issue\r\n"
        b"Message-ID: <dup-msg-2>\r\n\r\n"
    )
    header_3 = (
        b"From: news@example.com\r\n"
        b"Subject: New Issue\r\n"
        b"Message-ID: <new-msg-3>\r\n\r\n"
    )
    full_body_3 = (
        b"From: news@example.com\r\n"
        b"Subject: New Issue\r\n"
        b"Message-ID: <new-msg-3>\r\n\r\n"
        b"<p>Fresh Content</p>"
    )

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
    mock_mail.select.return_value = ("OK", [b"3"])

    def fake_uid(command: str, *args: str):
        if command == "SEARCH":
            return ("OK", [b"10 20 30"])
        if command == "FETCH":
            seq_set, spec = args
            if seq_set == "10,20,30" and "HEADER.FIELDS" in spec:
                return (
                    "OK",
                    [
                        (
                            b"1 (UID 10 BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)] {75}",
                            header_1,
                        ),
                        b")",
                        (
                            b"2 (BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)] {75}",
                            header_2,
                        ),
                        b" UID 20)",
                        (
                            b"3 (UID 30 BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)] {75}",
                            header_3,
                        ),
                        b")",
                    ],
                )
            if seq_set == "30" and spec == "(BODY.PEEK[])":
                return ("OK", [(b"3 (UID 30 BODY[] {100}", full_body_3)])
        if command == "COPY":
            return ("OK", [b"[COPYUID 1 1 1]"])
        if command == "STORE":
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID call: {command!r}, {args!r}")

    mock_mail.uid.side_effect = fake_uid

    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
        process_emails(db_session)

    fetch_calls = [c for c in mock_mail.uid.call_args_list if c.args[0] == "FETCH"]
    assert fetch_calls == [
        call(
            "FETCH",
            "10,20,30",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        ),
        call("FETCH", "30", "(BODY.PEEK[])"),
    ]
    entries = get_entries_by_newsletter(db_session, newsletter.id)
    assert {e.message_id for e in entries} == {"<dup-msg-2>", "<new-msg-3>"}
    copy_calls = [c for c in mock_mail.uid.call_args_list if c.args[0] == "COPY"]
    assert copy_calls == [
        call("COPY", "20", '"Archive"'),
        call("COPY", "30", '"Archive"'),
    ]
    mock_mail.expunge.assert_called_once()


def test_process_emails_chunks_large_header_batches(db_session: Session):
    """Header fetches are chunked to _HEADER_FETCH_BATCH_SIZE."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            move_to_folder="Archive",
        ),
    )
    create_newsletter(
        db_session,
        NewsletterCreate(name="Chunk NL", sender_emails=["news@example.com"]),
    )

    def make_header(idx: bytes) -> bytes:
        return (
            b"From: unmatched@example.org\r\n"
            b"Subject: Skip\r\n"
            b"Message-ID: <skip-" + idx + b">\r\n\r\n"
        )

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
    mock_mail.select.return_value = ("OK", [b"5"])

    def fake_uid(command: str, *args: str):
        if command == "SEARCH":
            return ("OK", [b"1 2 3 4 5"])
        if command == "FETCH":
            seq_set, spec = args
            assert "HEADER.FIELDS" in spec
            return (
                "OK",
                [
                    (
                        b"1 (UID "
                        + seq.encode("ascii")
                        + b" BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)]",
                        make_header(seq.encode("ascii")),
                    )
                    for seq in seq_set.split(",")
                ],
            )
        raise AssertionError(f"Unexpected UID call: {command!r}, {args!r}")

    mock_mail.uid.side_effect = fake_uid

    with (
        patch("app.services.email_processor._HEADER_FETCH_BATCH_SIZE", 2),
        patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail),
    ):
        process_emails(db_session)

    header_spec = "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
    fetch_calls = [c for c in mock_mail.uid.call_args_list if c.args[0] == "FETCH"]
    assert fetch_calls == [
        call("FETCH", "1,2", header_spec),
        call("FETCH", "3,4", header_spec),
        call("FETCH", "5", header_spec),
    ]


def test_process_emails_falls_back_to_single_fetch_when_batch_header_fetch_fails(
    db_session: Session,
):
    """If batch header fetch returns non-OK, per-email header fetch still ingests mail."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            move_to_folder="Archive",
        ),
    )
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="Fallback NL", sender_emails=["news@example.com"]),
    )

    msg_1_bytes = (
        b"From: news@example.com\r\n"
        b"Subject: Recovered\r\n"
        b"Message-ID: <recovered-1>\r\n\r\n"
        b"<p>Recovered Body</p>"
    )
    header_2_bytes = (
        b"From: other@example.org\r\n"
        b"Subject: Unmatched\r\n"
        b"Message-ID: <unmatched-2>\r\n\r\n"
    )
    header_spec = "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
    mock_mail.select.return_value = ("OK", [b"2"])
    mock_mail.uid.side_effect = [
        ("OK", [b"1 2"]),
        ("NO", [b"Batch error"]),
        (
            "OK",
            [
                (
                    b"1 (UID 1 BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
                    msg_1_bytes,
                )
            ],
        ),
        ("OK", [(b"1 (UID 1 BODY[] {100})", msg_1_bytes)]),
        ("OK", [b"[COPYUID 1 1 1]"]),
        ("OK", [b""]),
        (
            "OK",
            [
                (
                    b"2 (UID 2 BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
                    header_2_bytes,
                )
            ],
        ),
    ]

    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
        process_emails(db_session)

    fetch_calls = [c for c in mock_mail.uid.call_args_list if c.args[0] == "FETCH"]
    assert fetch_calls == [
        call("FETCH", "1,2", header_spec),
        call("FETCH", "1", header_spec),
        call("FETCH", "1", "(BODY.PEEK[])"),
        call("FETCH", "2", header_spec),
    ]
    entries = get_entries_by_newsletter(db_session, newsletter.id)
    assert len(entries) == 1
    assert entries[0].message_id == "<recovered-1>"
    assert entries[0].subject == "Recovered"
    mock_mail.uid.assert_any_call("COPY", "1", '"Archive"')
    mock_mail.expunge.assert_called_once()


def test_process_emails_single_email_header_failure_does_not_retry(
    db_session: Session,
):
    """A failed header fetch for a single-email batch is not retried redundantly."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            move_to_folder="Archive",
        ),
    )
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="Single Fail NL", sender_emails=["news@example.com"]),
    )

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.uid.side_effect = [
        ("OK", [b"1"]),
        ("NO", [b"Fetch error"]),
    ]

    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
        process_emails(db_session)

    fetch_calls = [c for c in mock_mail.uid.call_args_list if c.args[0] == "FETCH"]
    assert fetch_calls == [
        call(
            "FETCH",
            "1",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        )
    ]
    assert get_entries_by_newsletter(db_session, newsletter.id) == []


def test_process_single_email_skips_body_fetch_when_missing_sender(
    db_session: Session,
):
    """Emails with a Message-ID but no From header are skipped after inspecting headers."""
    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            auto_add_new_senders=True,
        ),
    )

    msg = Message()
    msg["Subject"] = "Missing From"
    msg["Message-ID"] = "<missing-from-1>"
    msg.set_payload("<html><body><p>Body</p></body></html>", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    deleted = _process_single_email(
        "1",
        mock_mail,
        db_session,
        {},
        settings,
    )

    assert deleted is False
    assert mock_mail.uid.call_args_list == [
        call(
            "FETCH",
            "1",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        )
    ]
    assert get_newsletters(db_session) == []


def test_process_single_email_wildcard_multimatch_and_header_filters(
    db_session: Session,
):
    """All exact and wildcard matches are evaluated, deduplicated, and filtered before body fetch."""
    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            auto_add_new_senders=True,
        ),
    )
    nl_exact = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Exact Substring",
            sender_emails=["digest@example.com"],
            subject_filter="weekly",
        ),
    )
    nl_wild_1 = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Wildcard Glob",
            sender_emails=["dig*@example.com"],
            subject_filter="weekly * #*",
            list_id_filter="<news.example.com>",
        ),
    )
    nl_wild_2 = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Wildcard Filtered Out",
            sender_emails=["*@example.com"],
            list_id_filter="other-list",
        ),
    )
    assert nl_exact and nl_wild_1 and nl_wild_2

    sender_map = {
        "digest@example.com": [nl_exact],
        "dig*@example.com": [nl_exact, nl_wild_1],
        "*@example.com": [nl_wild_2],
    }

    msg = Message()
    msg["From"] = "digest@example.com"
    msg["Subject"] = "=?utf-8?Q?Weekly_Roundup_#42?="
    msg["List-Id"] = "Example Digest <news.example.com>"
    msg["Message-ID"] = "<multi-1>"
    msg.set_type("text/html")
    msg.set_payload("<p>Hello Multi</p>", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    _process_single_email("1", mock_mail, db_session, sender_map, settings)

    assert len(get_entries_by_newsletter(db_session, nl_exact.id)) == 1
    assert len(get_entries_by_newsletter(db_session, nl_wild_1.id)) == 1
    assert len(get_entries_by_newsletter(db_session, nl_wild_2.id)) == 0
    assert len(get_newsletters(db_session)) == 3

    filtered_msg = Message()
    filtered_msg["From"] = "digest@example.com"
    filtered_msg["Subject"] = "Account Receipt"
    filtered_msg["List-Id"] = "<billing.example.com>"
    filtered_msg["Message-ID"] = "<filtered-1>"
    mock_mail.uid.reset_mock()
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=filtered_msg.as_bytes())

    _process_single_email("2", mock_mail, db_session, sender_map, settings)
    assert mock_mail.uid.call_args_list == [
        call(
            "FETCH",
            "2",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        )
    ]
    assert len(get_newsletters(db_session)) == 3


def test_process_single_email_normalizes_date_to_utc_and_formats_plain_text(
    db_session: Session,
):
    """Aware Date headers convert to naive UTC and plain-text emails convert via format_plain_text_as_html."""
    from datetime import UTC, datetime, timedelta, timezone
    from email.utils import format_datetime

    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
        ),
    )
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Plain UTC NL", sender_emails=["plain@example.com"]),
    )
    assert nl

    target_utc = datetime.now(UTC).replace(microsecond=0) - timedelta(days=1)
    ist = timezone(timedelta(hours=5, minutes=30))
    msg = Message()
    msg["From"] = "plain@example.com"
    msg["Subject"] = "Plain Text Issue"
    msg["Message-ID"] = "<plain-utc-1>"
    msg["Date"] = format_datetime(target_utc.astimezone(ist))
    msg.set_type("text/plain")
    msg.set_payload("Line 1\nLine 2 <tag>\n\nParagraph 2", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg.as_bytes())

    _process_single_email(
        "1", mock_mail, db_session, {"plain@example.com": [nl]}, settings
    )
    entries = get_entries_by_newsletter(db_session, nl.id)
    assert len(entries) == 1
    assert entries[0].received_at == target_utc.replace(tzinfo=None)
    assert entries[0].body == "<p>Line 1<br>Line 2 &lt;tag&gt;</p><p>Paragraph 2</p>"


def test_sync_status_transitions_and_background_lock_behavior(db_session: Session):
    """process_emails updates sync_status; lock contention raises without recording an error."""
    import threading

    import pytest

    from app.core.sync_status import get_sync_status, reset_sync_status
    from app.services.email_processor import (
        ProcessingInProgressError,
        _processing_lock,
        start_background_email_processing,
    )

    reset_sync_status()
    try:
        assert get_sync_status().last_status == "idle"

        assert _processing_lock.acquire(blocking=False)
        try:
            with pytest.raises(ProcessingInProgressError):
                process_emails(db_session)
            assert get_sync_status().last_status == "idle"
            with pytest.raises(ProcessingInProgressError):
                start_background_email_processing()
            assert get_sync_status().last_status == "idle"
        finally:
            _processing_lock.release()

        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Sync NL", sender_emails=["sync@example.com"]),
        )
        msg_bytes = (
            b"From: sync@example.com\r\n"
            b"Subject: Count Me\r\n"
            b"Message-ID: <sync-1>\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n\r\n"
            b"<p>Body</p>"
        )
        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1", "ID")
        mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg_bytes)

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        status = get_sync_status()
        assert status.is_running is False
        assert status.last_status == "success"
        assert status.last_emails_processed == 1
        assert status.last_success_at is not None
        assert len(status.recent_runs) == 1
        assert status.recent_runs[0].id is not None

        with (
            patch(
                "app.services.email_processor.get_settings",
                side_effect=RuntimeError("db down"),
            ),
            pytest.raises(RuntimeError, match="db down"),
        ):
            process_emails(db_session)

        err_status = get_sync_status()
        assert err_status.is_running is False
        assert err_status.last_status == "error"
        assert err_status.last_error == "db down"
        assert err_status.consecutive_failures == 1

        with (
            patch(
                "app.services.email_processor.threading.Thread",
                side_effect=RuntimeError("no threads"),
            ),
            pytest.raises(RuntimeError, match="no threads"),
        ):
            start_background_email_processing()
        thread_err = get_sync_status()
        assert thread_err.is_running is False
        assert thread_err.last_status == "error"
        assert thread_err.last_error == "no threads"
        assert _processing_lock.acquire(blocking=False)
        _processing_lock.release()

        noop_thread = MagicMock()
        with patch(
            "app.services.email_processor.threading.Thread", return_value=noop_thread
        ):
            start_background_email_processing()
        try:
            immediate_status = get_sync_status()
            assert immediate_status.is_running is True
            assert immediate_status.last_status == "running"
            assert immediate_status.last_error is None
            noop_thread.start.assert_called_once_with()
        finally:
            _processing_lock.release()

        done = threading.Event()
        fake_session = MagicMock()

        def fake_locked(db):
            assert db is fake_session
            assert get_sync_status().last_status in ("running", "error")
            done.set()

        with (
            patch(
                "app.services.email_processor.SessionLocal", return_value=fake_session
            ),
            patch(
                "app.services.email_processor._process_emails_locked",
                side_effect=fake_locked,
            ),
        ):
            start_background_email_processing()
            assert done.wait(timeout=5)
            assert _processing_lock.acquire(timeout=5)
            _processing_lock.release()
        fake_session.close.assert_called_once()
    finally:
        reset_sync_status()


def test_process_emails_uses_uid_move_when_advertised_without_expunge(
    db_session: Session,
):
    """RFC 6851 UID MOVE is used without expunge when the server advertises MOVE."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            move_to_folder="Newsletter Archive",
            mark_as_read=True,
        ),
    )
    create_newsletter(
        db_session,
        NewsletterCreate(name="Move NL", sender_emails=["move@example.com"]),
    )
    msg_bytes = (
        b"From: move@example.com\r\n"
        b"Subject: Move Me\r\n"
        b"Message-ID: <move-1>\r\n\r\n"
        b"<p>Moved</p>"
    )
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "MOVE")
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.uid.side_effect = _make_uid_mock(
        fetch_payload=msg_bytes, search_uids=b"42"
    )

    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
        process_emails(db_session)

    assert imaplib.Commands["MOVE"] == ("SELECTED",)
    assert call("MOVE", "42", '"Newsletter Archive"') in mock_mail.uid.call_args_list
    assert not any(c.args[0] == "COPY" for c in mock_mail.uid.call_args_list)
    assert not any(
        c.args == ("STORE", "42", "+FLAGS", "\\Deleted")
        for c in mock_mail.uid.call_args_list
    )
    mock_mail.expunge.assert_not_called()

    # Failed MOVE leaves the email untouched and does not copy/delete/expunge.
    mock_mail.uid.reset_mock()
    mock_mail.uid.side_effect = _make_uid_mock(
        fetch_payload=msg_bytes,
        search_uids=b"43",
        move_status=("NO", [b"Cannot move"]),
    )
    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
        process_emails(db_session)

    assert call("MOVE", "43", '"Newsletter Archive"') in mock_mail.uid.call_args_list
    assert not any(c.args[0] == "COPY" for c in mock_mail.uid.call_args_list)
    mock_mail.expunge.assert_not_called()


def test_fetch_email_headers_batch_parses_trailing_uid_and_filters_seq_fallback():
    """Batch header fetch reads trailing UID tokens and rejects unmatched seq numbers."""
    from app.services.email_processor import _fetch_email_headers_batch

    hdr_10 = b"From: a@example.com\r\nSubject: A\r\nMessage-ID: <a10>\r\n\r\n"
    hdr_20 = b"From: b@example.com\r\nSubject: B\r\nMessage-ID: <b20>\r\n\r\n"
    hdr_30 = b"From: c@example.com\r\nSubject: C\r\nMessage-ID: <c30>\r\n\r\n"

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.return_value = (
        "OK",
        [
            (b"1 (BODY[HEADER.FIELDS (...)] {60}", hdr_10),
            b" UID 10)",
            (b"2 (BODY[HEADER.FIELDS (...)] {60}", hdr_20),
            b")",
            (b"30 (BODY[HEADER.FIELDS (...)] {60}", hdr_30),
            b")",
        ],
    )

    result = _fetch_email_headers_batch(mock_mail, [b"10", b"20", b"30"])
    assert set(result.keys()) == {b"10", b"30"}
    assert result[b"10"]["Message-ID"] == "<a10>"
    assert result[b"30"]["Message-ID"] == "<c30>"


def test_process_single_email_partial_failure_leaves_email_unread_and_unmoved(
    db_session: Session,
):
    """If any matching newsletter fails to persist, do not mark seen or move/delete."""
    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            move_to_folder="Archive",
            mark_as_read=True,
        ),
    )
    nl_ok = create_newsletter(
        db_session, NewsletterCreate(name="OK NL", sender_emails=["same@example.com"])
    )
    nl_fail = create_newsletter(
        db_session,
        NewsletterCreate(name="Fail NL", sender_emails=["s*@example.com"]),
    )
    msg_bytes = (
        b"From: same@example.com\r\n"
        b"Subject: Partial\r\n"
        b"Message-ID: <partial-1>\r\n\r\n"
        b"<p>Body</p>"
    )
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _make_uid_mock(fetch_payload=msg_bytes)

    from app.crud.entries import create_entry as real_create_entry

    def fail_second(db, entry_schema, newsletter_id, sanitize=True):
        if newsletter_id == nl_fail.id:
            return None
        return real_create_entry(db, entry_schema, newsletter_id, sanitize=sanitize)

    with patch("app.services.email_processor.create_entry", side_effect=fail_second):
        from app.services.email_processor import _process_single_email_with_count

        deleted, created = _process_single_email_with_count(
            "7",
            mock_mail,
            db_session,
            {"same@example.com": [nl_ok, nl_fail]},
            settings,
            supports_move=True,
        )

    assert deleted is False
    assert created == 1
    assert not any(
        c.args[0] in ("STORE", "COPY", "MOVE") for c in mock_mail.uid.call_args_list
    )


def test_folder_errors_and_abort_surface_in_sync_status_and_persist_sync_run(
    db_session: Session,
):
    """Connection failures, SEARCH NO, and IMAP4.abort/OSError persist error SyncRuns."""
    from sqlalchemy import select

    from app.core.sync_status import get_sync_status
    from app.models.sync_runs import SyncRun

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
        ),
    )
    create_newsletter(
        db_session, NewsletterCreate(name="Err NL", sender_emails=["err@example.com"])
    )

    # 1. Connection failure
    with patch(
        "app.core.imap.imaplib.IMAP4_SSL", side_effect=OSError("connection refused")
    ):
        process_emails(db_session)

    status = get_sync_status()
    assert status.last_status == "error"
    assert status.last_error is not None
    assert "connection refused" in status.last_error
    assert status.consecutive_failures == 1

    # 2. UID SEARCH non-OK
    search_fail_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    search_fail_mail.capabilities = ("IMAP4REV1",)
    search_fail_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    search_fail_mail.select.return_value = ("OK", [b"1"])
    search_fail_mail.uid.return_value = ("NO", [b"Search denied"])
    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=search_fail_mail):
        process_emails(db_session)

    status = get_sync_status()
    assert status.last_status == "error"
    assert "Failed to search" in (status.last_error or "")
    assert status.consecutive_failures == 2

    # 3. IMAP4.abort during processing aborts folder immediately
    abort_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    abort_mail.capabilities = ("IMAP4REV1",)
    abort_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    abort_mail.select.return_value = ("OK", [b"2"])
    abort_mail.uid.side_effect = [
        ("OK", [b"1 2"]),
        imaplib.IMAP4.abort("socket EOF"),
    ]
    with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=abort_mail):
        process_emails(db_session)

    status = get_sync_status()
    assert status.last_status == "error"
    assert "socket EOF" in (status.last_error or "")
    assert status.consecutive_failures == 3
    rows = db_session.execute(select(SyncRun)).scalars().all()
    assert len(rows) == 3
    assert all(row.status == "error" for row in rows)


def test_sync_failure_alert_threshold_cooldown_and_reset(db_session: Session):
    """SMTP failure alert fires at threshold, respects cooldown, and resets on success."""
    from app.services.email_processor import reset_failure_alert_state

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="imap-user@example.com",
            imap_password="password",
        ),
    )
    create_newsletter(
        db_session,
        NewsletterCreate(name="Alert NL", sender_emails=["alert@example.com"]),
    )

    reset_failure_alert_state()
    with (
        patch("app.services.email_processor.env_settings") as mock_env,
        patch("app.services.email_processor.smtplib.SMTP") as mock_smtp_cls,
    ):
        mock_env.smtp_server = "smtp.example.com"
        mock_env.smtp_port = 587
        mock_env.smtp_username = "alerts@example.com"
        mock_env.smtp_password = "pw"
        mock_env.imap_username = ""
        mock_env.notification_email_to = "ops@example.com"
        mock_env.app_base_url = "https://feeds.example.com"
        mock_env.feed_retention_days = None
        mock_env.sync_failure_alert_threshold = 3
        mock_env.sync_failure_alert_cooldown_minutes = 360

        with patch(
            "app.core.imap.imaplib.IMAP4_SSL", side_effect=OSError("imap offline")
        ):
            process_emails(db_session)
            process_emails(db_session)
            mock_smtp_cls.assert_not_called()

            # 3rd failure fires the alert.
            process_emails(db_session)
            assert mock_smtp_cls.call_count == 1
            sent_msg = mock_smtp_cls.return_value.__enter__.return_value.send_message.call_args[
                0
            ][0]
            assert "3 consecutive" in sent_msg["Subject"]
            assert "imap offline" in sent_msg.get_content()

            # 4th failure within cooldown is suppressed.
            process_emails(db_session)
            assert mock_smtp_cls.call_count == 1

        # Successful sync resets consecutive failures and cooldown state.
        ok_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        ok_mail.capabilities = ("IMAP4REV1",)
        ok_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
        ok_mail.select.return_value = ("OK", [b"0"])
        ok_mail.uid.return_value = ("OK", [b""])
        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=ok_mail):
            process_emails(db_session)

        # After recovery, hitting threshold again sends a new alert immediately.
        with patch(
            "app.core.imap.imaplib.IMAP4_SSL", side_effect=OSError("imap offline again")
        ):
            process_emails(db_session)
            process_emails(db_session)
            assert mock_smtp_cls.call_count == 1
            process_emails(db_session)
            assert mock_smtp_cls.call_count == 2


def test_backfill_newsletter_emails_readonly_newest_first_filters_and_limit(
    db_session: Session,
):
    """backfill_newsletter_emails uses EXAMINE, SINCE, newest-first order, filters, and limit."""
    from datetime import UTC, datetime

    import pytest

    from app.crud.entries import create_entry
    from app.schemas.entries import EntryCreate
    from app.services.email_processor import backfill_newsletter_emails

    # Missing newsletter raises LookupError
    with pytest.raises(LookupError):
        backfill_newsletter_emails(db_session, "missing")

    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Backfill NL",
            sender_emails=["news@example.com"],
            subject_filter="weekly",
            list_id_filter="<digest.example.com>",
        ),
    )
    assert nl is not None

    # Unconfigured IMAP raises ValueError
    from app.crud.settings import create_initial_settings

    create_initial_settings(db_session)
    with pytest.raises(ValueError, match="not configured"):
        backfill_newsletter_emails(db_session, nl.id)

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            search_folder="INBOX",
            move_to_folder="Archive",
            mark_as_read=True,
        ),
    )

    # Newsletter without senders short-circuits without connecting
    empty_nl = create_newsletter(
        db_session, NewsletterCreate(name="Empty NL", sender_emails=[])
    )
    with patch("app.core.imap.imaplib.IMAP4_SSL") as mock_imap_unused:
        res_empty = backfill_newsletter_emails(db_session, empty_nl.id)
    assert res_empty.model_dump() == {
        "checked": 0,
        "ingested": 0,
        "skipped_existing": 0,
    }
    mock_imap_unused.assert_not_called()

    # Pre-seed an existing entry to verify duplicate skipping
    create_entry(
        db_session,
        EntryCreate(
            subject="Weekly #3",
            body="<p>Existing</p>",
            message_id="<bf-3>",
        ),
        nl.id,
    )

    def make_msg(sender: str, subject: str, list_id: str, msg_id: str) -> bytes:
        return (
            f"From: {sender}\r\n"
            f"Subject: {subject}\r\n"
            f"List-Id: {list_id}\r\n"
            f"Message-ID: {msg_id}\r\n\r\n"
            f"<p>Body {msg_id}</p>"
        ).encode()

    messages_by_uid = {
        "10": make_msg(
            "news@example.com", "Weekly #1", "<digest.example.com>", "<bf-1>"
        ),
        "20": make_msg(
            "news@example.com", "Weekly #2", "<digest.example.com>", "<bf-2>"
        ),
        "30": make_msg(
            "news@example.com", "Weekly #3", "<digest.example.com>", "<bf-3>"
        ),
        "40": make_msg(
            "news@example.com", "Daily Promo", "<digest.example.com>", "<bf-4>"
        ),
        "50": make_msg(
            "other@example.com", "Weekly #5", "<digest.example.com>", "<bf-5>"
        ),
    }

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    mock_mail.select.return_value = ("OK", [b"5"])

    def fake_uid(command: str, *args: str):
        if command == "SEARCH":
            return ("OK", [b"10 20 30 40 50"])
        if command == "FETCH":
            seq_set, spec = args
            if "HEADER.FIELDS" in spec:
                return (
                    "OK",
                    [
                        (
                            f"{idx} (UID {u} BODY[HEADER.FIELDS (...)])".encode(
                                "ascii"
                            ),
                            messages_by_uid[u],
                        )
                        for idx, u in enumerate(seq_set.split(","), start=1)
                    ],
                )
            return (
                "OK",
                [
                    (
                        f"1 (UID {seq_set} BODY[])".encode("ascii"),
                        messages_by_uid[seq_set],
                    )
                ],
            )
        raise AssertionError(
            f"Unexpected mutating UID command in backfill: {command!r}"
        )

    mock_mail.uid.side_effect = fake_uid

    fixed_now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    with (
        patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail),
        patch("app.services.email_processor.datetime") as mock_dt,
    ):
        mock_dt.now.return_value = fixed_now
        res = backfill_newsletter_emails(db_session, nl.id, days=7, limit=1)

    mock_mail.select.assert_called_once_with('"INBOX"', readonly=True)
    mock_mail.uid.assert_any_call(
        "SEARCH", '(SINCE 13-Dec-2026 FROM "news@example.com")'
    )
    mock_mail.expunge.assert_not_called()
    mock_mail.logout.assert_called_once()
    # Checked newest-first: 50 (wrong sender), 40 (wrong subject), 30 (dup), 20 (ingested -> hits limit=1)
    assert res.model_dump() == {
        "checked": 4,
        "ingested": 1,
        "skipped_existing": 1,
    }
    entries = get_entries_by_newsletter(db_session, nl.id)
    assert {e.message_id for e in entries} == {"<bf-3>", "<bf-2>"}

    # Connection error raises RuntimeError
    with (
        patch("app.core.imap.imaplib.IMAP4_SSL", side_effect=OSError("unreachable")),
        pytest.raises(RuntimeError, match="unreachable"),
    ):
        backfill_newsletter_emails(db_session, nl.id)

    # Search error (both FROM and fallback SINCE fail) raises RuntimeError and logs out cleanly
    mock_mail.logout.reset_mock()
    mock_mail.uid.side_effect = None
    mock_mail.uid.return_value = ("NO", [b"Bad search"])
    with (
        patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail),
        pytest.raises(RuntimeError, match="Failed to search"),
    ):
        backfill_newsletter_emails(db_session, nl.id)
    mock_mail.logout.assert_called_once()


def test_backfill_mid_session_imap_errors_return_502_with_headers(
    client: TestClient, db_session: Session
):
    """Mid-backfill IMAP4.abort, IMAP4.error, and OSError become 502 with security/CORS headers."""
    import pytest

    from app.core.security import SECURITY_HEADERS
    from app.services.email_processor import backfill_newsletter_emails

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test",
            imap_password="password",
            search_folder="INBOX",
        ),
    )
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Mid Err NL", sender_emails=["news@example.com"]),
    )
    assert nl is not None

    header_bytes = (
        b"From: news@example.com\r\nSubject: Issue\r\nMessage-ID: <mid-err-1>\r\n\r\n"
    )
    scenarios: list[tuple[str, list[object], str]] = [
        ("search abort", [imaplib.IMAP4.abort("eof on search")], "eof on search"),
        (
            "batch fetch abort",
            [("OK", [b"1 2"]), imaplib.IMAP4.abort("batch dropped")],
            "batch dropped",
        ),
        (
            "single fetch error",
            [("OK", [b"1"]), imaplib.IMAP4.error("bad fetch")],
            "bad fetch",
        ),
        (
            "single fetch oserror",
            [("OK", [b"1"]), OSError("reset by peer")],
            "reset by peer",
        ),
        (
            "full fetch abort",
            [
                ("OK", [b"1"]),
                ("OK", [(b"1 (UID 1 BODY[HEADER.FIELDS (...)])", header_bytes)]),
                imaplib.IMAP4.abort("dropped mid-body"),
            ],
            "dropped mid-body",
        ),
    ]

    for label, side_effects, expected_text in scenarios:
        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1",)
        mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
        mock_mail.select.return_value = ("OK", [b"2"])
        mock_mail.uid.side_effect = side_effects

        with (
            patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail),
            pytest.raises(RuntimeError, match=f"IMAP backfill failed: {expected_text}"),
        ):
            backfill_newsletter_emails(db_session, nl.id)
        assert mock_mail.logout.call_count == 1, f"{label} did not close IMAP"

        mock_mail.logout.reset_mock()
        mock_mail.uid.side_effect = side_effects
        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            resp = client.post(
                f"/newsletters/{nl.id}/backfill",
                headers={"Origin": "http://localhost:5173"},
            )
        assert resp.status_code == 502, label
        assert expected_text in resp.json()["detail"], label
        assert (
            resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
        )
        for header, value in SECURITY_HEADERS.items():
            assert resp.headers[header] == value
        assert mock_mail.logout.call_count == 1, f"{label} endpoint did not close IMAP"


def test_process_emails_failed_move_rolls_back_seen_and_records_sync_error(
    db_session: Session,
):
    r"""A non-OK UID MOVE rolls back \Seen, records a sync error, and never copies/expunges."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Move Fail NL", sender_emails=["mf@example.com"]),
        )
        msg_bytes = (
            b"From: mf@example.com\r\n"
            b"Subject: Fail Move\r\n"
            b"Message-ID: <move-fail-1>\r\n\r\n"
            b"<p>Body</p>"
        )
        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1", "MOVE")
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = _make_uid_mock(
            fetch_payload=msg_bytes,
            search_uids=b"50",
            move_status=("NO", [b"Cannot move"]),
        )

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert call("STORE", "50", "+FLAGS", "\\Seen") in mock_mail.uid.call_args_list
        assert call("MOVE", "50", '"Archive"') in mock_mail.uid.call_args_list
        assert call("STORE", "50", "-FLAGS", "\\Seen") in mock_mail.uid.call_args_list
        assert not any(c.args[0] == "COPY" for c in mock_mail.uid.call_args_list)
        mock_mail.expunge.assert_not_called()
        status = get_sync_status()
        assert status.last_status == "error"
        assert "Failed to move email uid=50" in (status.last_error or "")
    finally:
        reset_sync_status()


def test_process_emails_failed_copy_rolls_back_seen_and_records_sync_error(
    db_session: Session,
):
    r"""A non-OK UID COPY rolls back \Seen, records a sync error, and never flags \Deleted."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Copy Fail NL", sender_emails=["cf@example.com"]),
        )
        msg_bytes = (
            b"From: cf@example.com\r\n"
            b"Subject: Fail Copy\r\n"
            b"Message-ID: <copy-fail-1>\r\n\r\n"
            b"<p>Body</p>"
        )
        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1",)
        mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = _make_uid_mock(
            fetch_payload=msg_bytes,
            search_uids=b"51",
            copy_status=("NO", [b"[TRYCREATE] No such mailbox"]),
        )

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert call("STORE", "51", "+FLAGS", "\\Seen") in mock_mail.uid.call_args_list
        assert call("COPY", "51", '"Archive"') in mock_mail.uid.call_args_list
        assert call("STORE", "51", "-FLAGS", "\\Seen") in mock_mail.uid.call_args_list
        assert (
            call("STORE", "51", "+FLAGS", "\\Deleted")
            not in mock_mail.uid.call_args_list
        )
        mock_mail.expunge.assert_not_called()
        status = get_sync_status()
        assert status.last_status == "error"
        assert "Failed to copy email uid=51" in (status.last_error or "")
    finally:
        reset_sync_status()


def test_process_emails_failed_delete_flag_rolls_back_seen_and_records_sync_error(
    db_session: Session,
):
    r"""A non-OK STORE +FLAGS \Deleted after COPY rolls back \Seen and skips EXPUNGE."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Del Fail NL", sender_emails=["df@example.com"]),
        )
        msg_bytes = (
            b"From: df@example.com\r\n"
            b"Subject: Fail Del\r\n"
            b"Message-ID: <del-fail-1>\r\n\r\n"
            b"<p>Body</p>"
        )

        def fake_uid(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"52"])
            if command == "FETCH":
                return ("OK", [(b"1 (UID 52 BODY[])", msg_bytes)])
            if command == "COPY":
                return ("OK", [b"[COPYUID 1 52 10]"])
            if command == "STORE" and args == ("52", "+FLAGS", "\\Deleted"):
                return ("NO", [b"Read-only or permission denied"])
            if command == "STORE":
                return ("OK", [b""])
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1",)
        mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = fake_uid

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert call("COPY", "52", '"Archive"') in mock_mail.uid.call_args_list
        assert (
            call("STORE", "52", "+FLAGS", "\\Deleted") in mock_mail.uid.call_args_list
        )
        assert call("STORE", "52", "-FLAGS", "\\Seen") in mock_mail.uid.call_args_list
        mock_mail.expunge.assert_not_called()
        status = get_sync_status()
        assert status.last_status == "error"
        assert "Failed to flag email uid=52" in (status.last_error or "")
    finally:
        reset_sync_status()


def test_process_emails_uses_uidplus_expunge_and_falls_back_on_error(
    db_session: Session,
):
    """UIDPLUS triggers per-message UID EXPUNGE without folder expunge; failure falls back."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="UIDPLUS NL", sender_emails=["up@example.com"]),
        )
        msg_1 = (
            b"From: up@example.com\r\n"
            b"Subject: One\r\n"
            b"Message-ID: <up-1>\r\n\r\n"
            b"<p>One</p>"
        )

        def fake_uid_ok(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"60"])
            if command == "FETCH":
                return ("OK", [(b"1 (UID 60 BODY[])", msg_1)])
            if command in ("COPY", "STORE", "EXPUNGE"):
                return ("OK", [b""])
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1", "UIDPLUS")
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = fake_uid_ok

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert imaplib.Commands["EXPUNGE"] == ("SELECTED",)
        assert call("EXPUNGE", "60") in mock_mail.uid.call_args_list
        mock_mail.expunge.assert_not_called()
        assert get_sync_status().last_status == "success"

        # Now test UID EXPUNGE returning NO -> falls back to folder-level expunge().
        msg_2 = (
            b"From: up@example.com\r\n"
            b"Subject: Two\r\n"
            b"Message-ID: <up-2>\r\n\r\n"
            b"<p>Two</p>"
        )

        def fake_uid_fail_expunge(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"61"])
            if command == "FETCH":
                return ("OK", [(b"1 (UID 61 BODY[])", msg_2)])
            if command == "EXPUNGE":
                return ("NO", [b"UID EXPUNGE failed"])
            if command in ("COPY", "STORE"):
                return ("OK", [b""])
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        mock_mail.uid.reset_mock()
        mock_mail.expunge.reset_mock()
        mock_mail.expunge.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = fake_uid_fail_expunge

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert call("EXPUNGE", "61") in mock_mail.uid.call_args_list
        mock_mail.expunge.assert_called_once()
        assert get_sync_status().last_status == "success"

        # Now test UID EXPUNGE raising IMAP4.error -> falls back to folder-level expunge().
        msg_3 = (
            b"From: up@example.com\r\n"
            b"Subject: Three\r\n"
            b"Message-ID: <up-3>\r\n\r\n"
            b"<p>Three</p>"
        )

        def fake_uid_error_expunge(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"62"])
            if command == "FETCH":
                return ("OK", [(b"1 (UID 62 BODY[])", msg_3)])
            if command == "EXPUNGE":
                raise imaplib.IMAP4.error("unsupported")
            if command in ("COPY", "STORE"):
                return ("OK", [b""])
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        mock_mail.uid.reset_mock()
        mock_mail.expunge.reset_mock()
        mock_mail.expunge.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = fake_uid_error_expunge

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert call("EXPUNGE", "62") in mock_mail.uid.call_args_list
        mock_mail.expunge.assert_called_once()
        assert get_sync_status().last_status == "success"
    finally:
        reset_sync_status()


def test_process_emails_expunges_in_finally_and_handles_non_ok_expunge(
    db_session: Session,
):
    r"""Folder EXPUNGE runs in finally after a mid-batch error and rolls back \Seen on non-OK."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Expunge NL", sender_emails=["exp@example.com"]),
        )
        msg_1 = (
            b"From: exp@example.com\r\n"
            b"Subject: First\r\n"
            b"Message-ID: <exp-1>\r\n\r\n"
            b"<p>First</p>"
        )

        # Scenario A: first email queued, second raises a non-connection error -> expunge still runs.
        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1",)
        mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
        mock_mail.select.return_value = ("OK", [b"2"])
        mock_mail.expunge.return_value = ("OK", [b"1"])

        def fake_uid_batch(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"70 71"])
            if command == "FETCH":
                if args[0] == "70,71":
                    return ("OK", [(b"1 (UID 70 BODY[])", msg_1)])
                return ("OK", [(b"1 (UID 70 BODY[])", msg_1)])
            if command in ("COPY", "STORE"):
                return ("OK", [b""])
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        mock_mail.uid.side_effect = fake_uid_batch

        from app.services.email_processor import (
            _process_single_email_detailed as real_process,
        )

        call_idx = {"n": 0}

        def flaky_process(*args, **kwargs):
            call_idx["n"] += 1
            if call_idx["n"] == 2:
                raise RuntimeError("unexpected boom on second email")
            return real_process(*args, **kwargs)

        with (
            patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail),
            patch(
                "app.services.email_processor._process_single_email_detailed",
                side_effect=flaky_process,
            ),
        ):
            process_emails(db_session)

        mock_mail.expunge.assert_called_once()
        status = get_sync_status()
        assert status.last_status == "error"
        assert "unexpected boom" in (status.last_error or "")

        # Scenario B: mail.expunge() returns NO -> records sync error and rolls back \Seen.
        msg_2 = (
            b"From: exp@example.com\r\n"
            b"Subject: Second\r\n"
            b"Message-ID: <exp-2>\r\n\r\n"
            b"<p>Second</p>"
        )
        mock_mail.uid.reset_mock()
        mock_mail.expunge.reset_mock()
        mock_mail.expunge.return_value = ("NO", [b"Expunge refused"])
        mock_mail.uid.side_effect = _make_uid_mock(
            fetch_payload=msg_2, search_uids=b"72"
        )

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        mock_mail.expunge.assert_called_once()
        assert call("STORE", "72", "-FLAGS", "\\Seen") in mock_mail.uid.call_args_list
        status = get_sync_status()
        assert status.last_status == "error"
        assert "Failed to expunge deleted emails" in (status.last_error or "")
    finally:
        reset_sync_status()


def test_process_emails_recovers_seen_after_interrupted_archive(db_session: Session):
    r"""After IMAP4.abort post-\Seen, recovery clears \Seen only if the UID is still in folder."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Abort NL", sender_emails=["ab@example.com"]),
        )
        msg_still_there = (
            b"From: ab@example.com\r\n"
            b"Subject: Still There\r\n"
            b"Message-ID: <ab-1>\r\n\r\n"
            b"<p>Body</p>"
        )

        # Case 1: UID 80 is still present in INBOX after abort -> rollback \Seen.
        dropping_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        dropping_mail.capabilities = ("IMAP4REV1", "MOVE")

        def dropping_uid(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"80"])
            if command == "FETCH":
                return ("OK", [(b"1 (UID 80 BODY[])", msg_still_there)])
            if command == "STORE":
                return ("OK", [b""])
            if command == "MOVE":
                raise imaplib.IMAP4.abort("connection lost during MOVE")
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        dropping_mail.uid.side_effect = dropping_uid

        recovery_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        recovery_mail.uid.side_effect = lambda cmd, *a: (
            ("OK", [b"80"]) if cmd == "SEARCH" else ("OK", [b""])
        )

        with patch(
            "app.services.email_processor._connect_to_imap_detailed",
            side_effect=[(dropping_mail, None), (recovery_mail, None)],
        ):
            process_emails(db_session)

        assert call("SEARCH", "UID 80") in recovery_mail.uid.call_args_list
        assert (
            call("STORE", "80", "-FLAGS", "\\Seen") in recovery_mail.uid.call_args_list
        )
        assert get_sync_status().last_status == "error"

        # Case 2: UID 81 is already gone from INBOX after abort -> do not rollback \Seen.
        msg_gone = (
            b"From: ab@example.com\r\n"
            b"Subject: Gone\r\n"
            b"Message-ID: <ab-2>\r\n\r\n"
            b"<p>Body</p>"
        )

        def dropping_uid_2(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"81"])
            if command == "FETCH":
                return ("OK", [(b"1 (UID 81 BODY[])", msg_gone)])
            if command == "STORE":
                return ("OK", [b""])
            if command == "MOVE":
                raise imaplib.IMAP4.abort("connection lost after server moved")
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        dropping_mail_2 = MagicMock(spec=imaplib.IMAP4_SSL)
        dropping_mail_2.capabilities = ("IMAP4REV1", "MOVE")
        dropping_mail_2.uid.side_effect = dropping_uid_2

        recovery_mail_2 = MagicMock(spec=imaplib.IMAP4_SSL)
        recovery_mail_2.uid.side_effect = lambda cmd, *a: (
            ("OK", [b""]) if cmd == "SEARCH" else ("OK", [b""])
        )

        with patch(
            "app.services.email_processor._connect_to_imap_detailed",
            side_effect=[(dropping_mail_2, None), (recovery_mail_2, None)],
        ):
            process_emails(db_session)

        assert call("SEARCH", "UID 81") in recovery_mail_2.uid.call_args_list
        assert not any(c.args[0] == "STORE" for c in recovery_mail_2.uid.call_args_list)
    finally:
        reset_sync_status()


def test_process_emails_skips_same_folder_archive(db_session: Session):
    """Archiving is skipped when destination matches source folder (case-insensitive)."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                search_folder="INBOX",
                move_to_folder="inbox",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Same Folder NL", sender_emails=["sf@example.com"]),
        )
        msg_bytes = (
            b"From: sf@example.com\r\n"
            b"Subject: Keep Safe\r\n"
            b"Message-ID: <sf-1>\r\n\r\n"
            b"<p>Body</p>"
        )
        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1", "MOVE")
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = _make_uid_mock(
            fetch_payload=msg_bytes, search_uids=b"90"
        )

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert not any(
            c.args[0] in ("MOVE", "COPY") for c in mock_mail.uid.call_args_list
        )
        assert (
            call("STORE", "90", "+FLAGS", "\\Deleted")
            not in mock_mail.uid.call_args_list
        )
        mock_mail.expunge.assert_not_called()
        assert get_sync_status().last_status == "success"

        # Also skips when the destination is quoted (e.g. '"INBOX"' vs 'INBOX').
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                search_folder="INBOX",
                move_to_folder='"INBOX"',
                mark_as_read=True,
            ),
        )
        mock_mail.uid.reset_mock()
        mock_mail.expunge.reset_mock()
        mock_mail.uid.side_effect = _make_uid_mock(
            fetch_payload=msg_bytes, search_uids=b"91"
        )
        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert not any(
            c.args[0] in ("MOVE", "COPY") for c in mock_mail.uid.call_args_list
        )
        assert (
            call("STORE", "91", "+FLAGS", "\\Deleted")
            not in mock_mail.uid.call_args_list
        )
        mock_mail.expunge.assert_not_called()
        assert get_sync_status().last_status == "success"
    finally:
        reset_sync_status()


def test_find_archive_folder_skips_noselect_and_recognizes_all_attribute():
    r"""_find_archive_folder skips \Noselect and treats \All as lower priority than \Archive."""
    from app.services.imap_client import _find_archive_folder

    # Skips \Noselect "Archive" and selects localized \All folder.
    mail_all = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_all.list.return_value = (
        "OK",
        [
            b'(\\Noselect \\Archive) "/" "Archive"',
            b'(\\HasNoChildren \\All) "/" "[Gmail]/Todos"',
        ],
    )
    assert _find_archive_folder(mail_all) == "[Gmail]/Todos"

    # Prefers "Archives" over localized \All folder.
    mail_prefers_archives = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_prefers_archives.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren \\All) "/" "[Gmail]/Todos"',
            b'(\\HasNoChildren) "/" "Archives"',
        ],
    )
    assert _find_archive_folder(mail_prefers_archives) == "Archives"

    # Prefers \Archive immediately over \All and "Archives".
    mail_prefers_special = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_prefers_special.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren \\All) "/" "[Gmail]/Todos"',
            b'(\\HasNoChildren) "/" "Archives"',
            b'(\\HasNoChildren \\Archive) "/" "My Vault"',
        ],
    )
    assert _find_archive_folder(mail_prefers_special) == "My Vault"

    # Ignores \Archive substring inside mailbox name when attribute is absent.
    mail_name_trap = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_name_trap.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren) "/" "Notes\\Archive"',
            b'(\\HasNoChildren) "/" "Archives"',
        ],
    )
    assert _find_archive_folder(mail_name_trap) == "Archives"

    # Skips \NonExistent folders as well.
    mail_nonexistent = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_nonexistent.list.return_value = (
        "OK",
        [
            b'(\\NonExistent \\Archive) "/" "Archive"',
            b'(\\HasNoChildren) "/" "Archives"',
        ],
    )
    assert _find_archive_folder(mail_nonexistent) == "Archives"


def test_process_emails_non_abort_archive_error_rolls_back_seen_and_records_sync_error(
    db_session: Session,
):
    r"""A non-abort IMAP4.error during UID MOVE rolls back \Seen and records a sync error."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Err Move NL", sender_emails=["em@example.com"]),
        )
        msg_bytes = (
            b"From: em@example.com\r\n"
            b"Subject: Move Error\r\n"
            b"Message-ID: <em-1>\r\n\r\n"
            b"<p>Body</p>"
        )

        def erroring_uid(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"95"])
            if command == "FETCH":
                return ("OK", [(b"1 (UID 95 BODY[])", msg_bytes)])
            if command == "STORE":
                return ("OK", [b""])
            if command == "MOVE":
                raise imaplib.IMAP4.error("server rejected MOVE")
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1", "MOVE")
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = erroring_uid

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert call("STORE", "95", "+FLAGS", "\\Seen") in mock_mail.uid.call_args_list
        assert call("MOVE", "95", '"Archive"') in mock_mail.uid.call_args_list
        assert call("STORE", "95", "-FLAGS", "\\Seen") in mock_mail.uid.call_args_list
        status = get_sync_status()
        assert status.last_status == "error"
        assert "Failed to archive email uid=95" in (status.last_error or "")
        assert "server rejected MOVE" in (status.last_error or "")
    finally:
        reset_sync_status()


def test_process_emails_batches_interrupted_archive_recovery_into_one_connection(
    db_session: Session,
):
    r"""Multiple pending archive UIDs share one recovery connection and SEARCH command."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Batch Rec NL", sender_emails=["br@example.com"]),
        )
        msg_1 = (
            b"From: br@example.com\r\n"
            b"Subject: First\r\n"
            b"Message-ID: <br-1>\r\n\r\n"
            b"<p>First</p>"
        )
        msg_2 = (
            b"From: br@example.com\r\n"
            b"Subject: Second\r\n"
            b"Message-ID: <br-2>\r\n\r\n"
            b"<p>Second</p>"
        )

        dropping_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        dropping_mail.capabilities = ("IMAP4REV1",)
        dropping_mail.capability.return_value = ("OK", [b"IMAP4REV1"])

        def dropping_uid(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"82 83"])
            if command == "FETCH":
                if args[0] == "82,83":
                    return (
                        "OK",
                        [
                            (b"1 (UID 82 BODY[])", msg_1),
                            (b"2 (UID 83 BODY[])", msg_2),
                        ],
                    )
                payload = msg_1 if args[0] == "82" else msg_2
                return ("OK", [(f"1 (UID {args[0]} BODY[])".encode(), payload)])
            if command in ("COPY", "STORE"):
                return ("OK", [b""])
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        dropping_mail.uid.side_effect = dropping_uid
        dropping_mail.expunge.side_effect = imaplib.IMAP4.abort("dropped on expunge")

        recovery_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        recovery_mail.uid.side_effect = lambda cmd, *a: (
            ("OK", [b"82"]) if cmd == "SEARCH" else ("OK", [b""])
        )

        with patch(
            "app.services.email_processor._connect_to_imap_detailed",
            side_effect=[(dropping_mail, None), (recovery_mail, None)],
        ) as mock_connect:
            process_emails(db_session)

        assert mock_connect.call_count == 2
        assert call("SEARCH", "UID 82,83") in recovery_mail.uid.call_args_list
        assert (
            call("STORE", "82", "-FLAGS", "\\Seen") in recovery_mail.uid.call_args_list
        )
        assert (
            call("STORE", "83", "-FLAGS", "\\Seen")
            not in recovery_mail.uid.call_args_list
        )
        recovery_mail.logout.assert_called_once()
        assert get_sync_status().last_status == "error"
    finally:
        reset_sync_status()


def test_process_emails_whitespace_move_folder_falls_back(db_session: Session):
    """Whitespace-only newsletter/global move_to_folder falls through to the next destination."""
    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        # Whitespace-only per-newsletter move_to_folder falls back to global move_to_folder.
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                search_folder="INBOX",
                move_to_folder="GlobalArchive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(
                name="Blank Move NL",
                sender_emails=["bm@example.com"],
                move_to_folder="   ",
            ),
        )
        msg_1 = (
            b"From: bm@example.com\r\n"
            b"Subject: Fallback Global\r\n"
            b"Message-ID: <bm-1>\r\n\r\n"
            b"<p>Body</p>"
        )
        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1", "MOVE")
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = _make_uid_mock(
            fetch_payload=msg_1, search_uids=b"96"
        )

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert call("MOVE", "96", '"GlobalArchive"') in mock_mail.uid.call_args_list
        assert get_sync_status().last_status == "success"

        # Whitespace-only global move_to_folder triggers auto-detect and uses detected Archive.
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                search_folder="INBOX",
                move_to_folder="   ",
                mark_as_read=True,
            ),
        )
        msg_2 = (
            b"From: bm@example.com\r\n"
            b"Subject: Fallback Auto\r\n"
            b"Message-ID: <bm-2>\r\n\r\n"
            b"<p>Body</p>"
        )
        mock_mail.uid.reset_mock()
        mock_mail.list.return_value = (
            "OK",
            [b'(\\HasNoChildren \\Archive) "/" "AutoArchive"'],
        )
        mock_mail.uid.side_effect = _make_uid_mock(
            fetch_payload=msg_2, search_uids=b"97"
        )

        with patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail):
            process_emails(db_session)

        assert call("MOVE", "97", '"AutoArchive"') in mock_mail.uid.call_args_list
        assert get_sync_status().last_status == "success"
    finally:
        reset_sync_status()


def test_recover_interrupted_archives_does_not_log_cleared_when_rollback_fails(caplog):
    r"""_recover_interrupted_archives omits 'Cleared \Seen' INFO log if rollback returns NO."""
    import logging

    from app.services.email_processor import _recover_interrupted_archives

    settings = Settings(
        id=1,
        imap_server="imap.test.com",
        imap_username="test",
        imap_password="password",
    )
    recovery_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    recovery_mail.uid.side_effect = lambda cmd, *a: (
        ("OK", [b"88"]) if cmd == "SEARCH" else ("NO", [b"Cannot update flags"])
    )

    with (
        caplog.at_level(logging.INFO, logger="app.services.email_processor"),
        patch(
            "app.services.email_processor._connect_to_imap_detailed",
            return_value=(recovery_mail, None),
        ),
    ):
        _recover_interrupted_archives(settings, "INBOX", ["88"])

    assert call("STORE", "88", "-FLAGS", "\\Seen") in recovery_mail.uid.call_args_list
    assert not any("Cleared \\Seen" in rec.message for rec in caplog.records)
    assert any(
        "Failed to roll back \\Seen flag" in rec.message for rec in caplog.records
    )


def test_process_emails_archives_even_when_mark_seen_raises_non_abort_error(
    db_session: Session,
    caplog,
):
    r"""A non-abort IMAP4.error on STORE +FLAGS \Seen logs a warning and still archives."""
    import logging

    from app.core.sync_status import get_sync_status, reset_sync_status

    reset_sync_status()
    try:
        create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.test.com",
                imap_username="test",
                imap_password="password",
                move_to_folder="Archive",
                mark_as_read=True,
            ),
        )
        create_newsletter(
            db_session,
            NewsletterCreate(name="Seen Err NL", sender_emails=["se@example.com"]),
        )
        msg_bytes = (
            b"From: se@example.com\r\n"
            b"Subject: Seen Error\r\n"
            b"Message-ID: <se-1>\r\n\r\n"
            b"<p>Body</p>"
        )

        def seen_error_uid(command: str, *args: str):
            if command == "SEARCH":
                return ("OK", [b"98"])
            if command == "FETCH":
                return ("OK", [(b"1 (UID 98 BODY[])", msg_bytes)])
            if command == "STORE":
                raise imaplib.IMAP4.error("cannot set flag")
            if command == "MOVE":
                return ("OK", [b"[COPYUID 1 98 10]"])
            raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

        mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
        mock_mail.capabilities = ("IMAP4REV1", "MOVE")
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.uid.side_effect = seen_error_uid

        with (
            caplog.at_level(logging.WARNING, logger="app.services.email_processor"),
            patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail),
        ):
            process_emails(db_session)

        assert call("MOVE", "98", '"Archive"') in mock_mail.uid.call_args_list
        assert any(
            "Failed to mark email uid=98 as read" in rec.message
            for rec in caplog.records
        )
        assert get_sync_status().last_status == "success"
    finally:
        reset_sync_status()


def test_recover_interrupted_archives_chunks_search_queries():
    """_recover_interrupted_archives chunks UID SEARCH calls over a single connection."""
    from app.services.email_processor import (
        _HEADER_FETCH_BATCH_SIZE,
        _recover_interrupted_archives,
    )

    settings = Settings(
        id=1,
        imap_server="imap.test.com",
        imap_username="test",
        imap_password="password",
    )
    uids = [str(i) for i in range(1, _HEADER_FETCH_BATCH_SIZE + 3)]
    first_chunk = uids[:_HEADER_FETCH_BATCH_SIZE]
    second_chunk = uids[_HEADER_FETCH_BATCH_SIZE:]

    recovery_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    recovery_mail.uid.side_effect = lambda cmd, arg, *rest: (
        ("OK", [b"1"])
        if cmd == "SEARCH" and arg == f"UID {','.join(first_chunk)}"
        else ("OK", [uids[-1].encode("ascii")])
        if cmd == "SEARCH"
        else ("OK", [b""])
    )

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(recovery_mail, None),
    ) as mock_connect:
        _recover_interrupted_archives(settings, "INBOX", uids)

    assert mock_connect.call_count == 1
    assert (
        call("SEARCH", f"UID {','.join(first_chunk)}")
        in recovery_mail.uid.call_args_list
    )
    assert (
        call("SEARCH", f"UID {','.join(second_chunk)}")
        in recovery_mail.uid.call_args_list
    )
    assert call("STORE", "1", "-FLAGS", "\\Seen") in recovery_mail.uid.call_args_list
    assert (
        call("STORE", uids[-1], "-FLAGS", "\\Seen") in recovery_mail.uid.call_args_list
    )
    recovery_mail.logout.assert_called_once()
