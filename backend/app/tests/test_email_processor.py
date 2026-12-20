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
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])
    mock_mail.copy.return_value = ("OK", [b"[COPYUID ...]"])

    return mock_mail, newsletter, settings


def test_process_single_email_with_newsletter_move_folder(db_session: Session):
    """Test that the per-newsletter move_to_folder is used, overriding the global setting."""
    # 1. ARRANGE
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

    # 2. ACT
    _process_single_email("1", mock_mail, db_session, sender_map, settings)

    # 3. ASSERT
    mock_mail.copy.assert_called_once_with("1", '"NewsletterArchive"')
    mock_mail.store.assert_any_call("1", "+FLAGS", "\\Deleted")


def test_process_single_email_with_global_move_folder(db_session: Session):
    """Test that the global move_to_folder is used when the per-newsletter one is not set."""
    # 1. ARRANGE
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

    # 2. ACT
    _process_single_email("1", mock_mail, db_session, sender_map, settings)

    # 3. ASSERT
    mock_mail.copy.assert_called_once_with("1", '"GlobalArchive"')
    mock_mail.store.assert_any_call("1", "+FLAGS", "\\Deleted")


def test_process_single_email_not_deleted_when_copy_fails(db_session: Session):
    """A failed COPY must not flag the email for deletion (avoids data loss)."""
    # 1. ARRANGE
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
    # Simulate the destination folder not existing / copy being rejected.
    mock_mail.copy.return_value = ("NO", [b"[TRYCREATE] Mailbox does not exist"])
    sender_map = {newsletter.senders[0].email: newsletter}

    # 2. ACT
    _process_single_email("1", mock_mail, db_session, sender_map, settings)

    # 3. ASSERT
    mock_mail.copy.assert_called_once_with("1", '"GlobalArchive"')
    # The email must NOT be flagged for deletion when the copy did not succeed.
    delete_calls = [
        c
        for c in mock_mail.store.call_args_list
        if c.args[1:] == ("+FLAGS", "\\Deleted")
    ]
    assert delete_calls == []


@patch("app.services.email_processor._connect_to_imap")
def test_process_emails_uses_newsletter_search_folder(
    mock_connect_to_imap,
    db_session: Session,
):
    """Test that the per-newsletter search_folder is used, overriding the global setting."""
    # 1. ARRANGE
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

    # Mock the return of _connect_to_imap to avoid a real IMAP connection
    mock_connect_to_imap.return_value = None

    # 2. ACT
    process_emails(db_session)

    # 3. ASSERT
    # Check that _connect_to_imap was called with the newsletter's specific folder
    mock_connect_to_imap.assert_called_once()
    call_args = mock_connect_to_imap.call_args[0]
    assert call_args[1] == "NewsletterInbox"


@patch("app.services.email_processor._connect_to_imap")
def test_process_emails_uses_global_search_folder(
    mock_connect_to_imap,
    db_session: Session,
):
    """Test that the global search_folder is used when the per-newsletter one is not set."""
    # 1. ARRANGE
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
        search_folder=None,  # Explicitly not set
    )
    create_newsletter(db_session, newsletter_data)

    mock_connect_to_imap.return_value = None

    # 2. ACT
    process_emails(db_session)

    # 3. ASSERT
    mock_connect_to_imap.assert_called_once()
    call_args = mock_connect_to_imap.call_args[0]
    assert call_args[1] == "GlobalInbox"


@patch("app.services.email_processor._extract_and_clean_html")
def test_process_single_email_with_content_extraction(
    mock_extract_clean,
    db_session: Session,
):
    """Test that the cleaning function is called when extract_content is True."""
    # 1. ARRANGE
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

    # 2. ACT
    with patch("app.services.email_processor.create_entry") as mock_create_entry:
        _process_single_email("1", mock_mail, db_session, sender_map, settings)

    # 3. ASSERT
    mock_extract_clean.assert_called_once()
    # Check that create_entry was called with the extracted body
    mock_create_entry.assert_called_once()
    entry_create_arg = mock_create_entry.call_args[0][1]
    assert entry_create_arg.body == "Extracted Body"
    # Subject should still come from the email, not the extracted title
    assert entry_create_arg.subject == "Test Email"


def test_process_single_email_sanitizes_body_without_extraction(db_session: Session):
    """Raw email HTML must be sanitized even when extract_content is disabled."""
    # 1. ARRANGE
    settings_data = SettingsCreate(
        imap_server="test.com", imap_username="test", imap_password="password"
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        extract_content=False,  # default: no readability extraction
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
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

    sender_map = {newsletter.senders[0].email: newsletter}

    # 2. ACT
    with patch("app.services.email_processor.create_entry") as mock_create_entry:
        _process_single_email("1", mock_mail, db_session, sender_map, settings)

    # 3. ASSERT
    mock_create_entry.assert_called_once()
    stored_body = mock_create_entry.call_args[0][1].body
    assert "<script>" not in stored_body
    assert "onerror" not in stored_body
    assert "javascript:" not in stored_body
    assert "Hello" in stored_body


def test_process_single_email_with_encoded_from_header(db_session: Session):
    """Test that an encoded From header is correctly decoded for the newsletter name."""
    # 1. ARRANGE
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auto_add_new_senders=True,
    )
    settings = create_or_update_settings(db_session, settings_data)

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    msg = Message()
    # "Кирилл" in Cyrillic, base64 encoded for UTF-8
    from_header = "=?utf-8?B?0JrQuNGA0LjQu9C7?= <test@example.com>"
    msg["From"] = from_header
    msg["Subject"] = "Test Email"
    msg["Message-ID"] = "<test-message-id-encoded-from>"
    msg.set_payload("<html><body><p>Body</p></body></html>", "utf-8")
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

    sender_map = {}  # empty, to trigger auto-add

    # 2. ACT
    _process_single_email("1", mock_mail, db_session, sender_map, settings)

    # 3. ASSERT
    from app.crud.newsletters import get_newsletters

    newsletters = get_newsletters(db_session)
    assert len(newsletters) == 1
    assert newsletters[0].name == "Кирилл"
    assert newsletters[0].senders[0].email == "test@example.com"


def test_process_single_email_with_null_bytes_in_body(db_session: Session):
    """Test that an email with NULL bytes in its body is handled gracefully.

    - The NULL bytes should be stripped.
    - Content extraction should still be attempted.
    - If it fails, an error is logged and the raw body is used.
    """
    # 1. ARRANGE
    settings_data = SettingsCreate(
        imap_server="test.com", imap_username="test", imap_password="password"
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        extract_content=True,  # Important: we want to test the extraction path
    )
    settings = create_or_update_settings(db_session, settings_data)
    newsletter = create_newsletter(db_session, newsletter_data)

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    msg = Message()
    msg["From"] = "test@example.com"
    msg["Subject"] = "Test Email with NULLs"
    msg["Message-ID"] = "<test-message-id-nulls>"
    # The body contains NULL bytes that would cause readability-lxml to crash
    body_with_nulls = "<html><body><p>Hello\x00 World</p></body></html>"
    msg.set_payload(body_with_nulls, "utf-8")
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

    sender_map = {newsletter.senders[0].email: newsletter}

    # 2. ACT & ASSERT
    with (
        patch("app.services.email_processor.logger") as mock_logger,
        patch("app.services.email_processor.create_entry") as mock_create_entry,
    ):
        # We mock readability.Document to simulate a failure *after* our sanitization
        # to ensure the try/except block is also working.
        with patch("app.services.email_processor.Document") as mock_document:
            mock_document.side_effect = ValueError("Simulated lxml failure")
            _process_single_email("1", mock_mail, db_session, sender_map, settings)

            # Assert that the warning was logged
            any_warning_call = any(
                "Failed to extract content" in call_args[0][0]
                for call_args in mock_logger.warning.call_args_list
            )
            assert any_warning_call, (
                "Expected a warning log containing 'Failed to extract content'"
            )

        # Check that an entry was still created
        mock_create_entry.assert_called_once()
        entry_create_arg = mock_create_entry.call_args[0][1]

        # Extraction failed, so we fall back to the SANITIZED raw body: the NULL
        # byte and unsafe wrapper tags are stripped, but the text survives.
        assert "\x00" not in entry_create_arg.body
        assert "Hello World" in entry_create_arg.body


def test_process_single_email_already_processed_still_archived(db_session: Session):
    """Test that a previously processed email is still marked as read and archived."""
    # 1. ARRANGE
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

    # Pre-create entry in DB to simulate "already processed"
    from app.crud.entries import create_entry
    from app.schemas.entries import EntryCreate

    entry_schema = EntryCreate(
        subject="Test Email",
        body="Already Processed Body",
        message_id="<test-message-id>",  # matches mock msg in _setup_test_email_processing
    )
    create_entry(db_session, entry_schema, newsletter.id)

    # 2. ACT
    with patch("app.services.email_processor.create_entry") as mock_create_entry:
        _process_single_email("1", mock_mail, db_session, sender_map, settings)

    # 3. ASSERT
    # Should fetch headers only and skip DB entry creation
    mock_mail.fetch.assert_called_once_with(
        "1", "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
    )
    mock_create_entry.assert_not_called()
    # But should still mark as read and archive/move
    mock_mail.store.assert_any_call("1", "+FLAGS", "\\Seen")
    mock_mail.copy.assert_called_once_with("1", '"GlobalArchive"')
    mock_mail.store.assert_any_call("1", "+FLAGS", "\\Deleted")


def test_find_archive_folder():
    """Test that _find_archive_folder correctly auto-detects Archive folders."""
    from app.services.email_processor import _find_archive_folder

    # Scenario A: Special-use \Archive attribute is present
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

    # Scenario B: Name fallback to "Archive" (case-insensitive exact match)
    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren) "/" "Archive"',
        ],
    )
    assert _find_archive_folder(mock_mail) == "Archive"

    # Scenario C: Name fallback to "archived" (case-insensitive candidate)
    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren) "/" "archived"',
        ],
    )
    assert _find_archive_folder(mock_mail) == "archived"

    # Scenario D: Prioritize "archived" candidate over "All Mail"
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
    # 1. ARRANGE
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        move_to_folder=None,  # No global archive
    )
    newsletter_data = NewsletterCreate(
        name="Test Newsletter",
        sender_emails=["test@example.com"],
        move_to_folder=None,  # No newsletter archive
    )
    mock_mail, newsletter, settings = _setup_test_email_processing(
        db_session, newsletter_data, settings_data
    )
    sender_map = {newsletter.senders[0].email: newsletter}

    # 2. ACT
    _process_single_email(
        "1",
        mock_mail,
        db_session,
        sender_map,
        settings,
        detected_archive="DetectedArchive",
    )

    # 3. ASSERT
    # Should use the detected_archive fallback
    mock_mail.copy.assert_called_once_with("1", '"DetectedArchive"')
    mock_mail.store.assert_any_call("1", "+FLAGS", "\\Deleted")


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
    # Intentionally omit msg["Subject"]
    msg.set_payload("<html><body><p>Body</p></body></html>", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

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
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.search.return_value = ("OK", [b"1"])
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

    with patch(
        "app.services.email_processor.imaplib.IMAP4_SSL", return_value=mock_mail
    ):
        process_emails(db_session)

    mock_mail.fetch.assert_called_once()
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
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.list.return_value = (
        "OK",
        [b'(\\HasNoChildren \\Archive) "/" "Archive"'],
    )
    mock_mail.search.return_value = ("OK", [b"1"])
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])
    mock_mail.copy.return_value = ("OK", [b"[COPYUID 1 1 1]"])

    with patch(
        "app.services.email_processor.imaplib.IMAP4_SSL", return_value=mock_mail
    ):
        process_emails(db_session)

    mock_mail.list.assert_called_once()
    mock_mail.copy.assert_called_once_with("1", '"Archive"')
    mock_mail.store.assert_any_call("1", "+FLAGS", "\\Deleted")
    mock_mail.expunge.assert_called_once()

    # Second run with no unseen emails does not call expunge
    mock_mail.expunge.reset_mock()
    mock_mail.search.return_value = ("OK", [b""])
    with patch(
        "app.services.email_processor.imaplib.IMAP4_SSL", return_value=mock_mail
    ):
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

        # Empty guard: neither smtp_username nor imap_username set
        _send_notification_email("Test NL", "news@example.com", "http://feed/1")
        mock_smtp_cls.assert_not_called()

        # Fallback to passed imap_username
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
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

    deleted = _process_single_email(
        "1",
        mock_mail,
        db_session,
        {"sub@example.com": [newsletter]},
        settings,
    )

    assert deleted is False
    mock_mail.fetch.assert_called_once_with(
        "1", "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
    )
    mock_mail.store.assert_not_called()
    mock_mail.copy.assert_not_called()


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
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

    # First poll ingests using synthetic Message-ID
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

    # Second poll matches synthetic Message-ID and skips full body fetch / duplicate insert
    mock_mail.fetch.reset_mock()
    _process_single_email(
        "1",
        mock_mail,
        db_session,
        {"sub@example.com": [newsletter]},
        settings,
    )
    mock_mail.fetch.assert_called_once_with(
        "1", "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
    )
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
    mock_mail.fetch.side_effect = [
        ("OK", [(b"1 (BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT)])", header_bytes)]),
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
    assert mock_mail.fetch.call_args_list == [
        call("1", "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"),
        call("1", "(BODY.PEEK[])"),
    ]
    assert get_entries_by_newsletter(db_session, newsletter.id) == []
    mock_mail.store.assert_not_called()
    mock_mail.copy.assert_not_called()


def test_process_emails_batches_header_fetch_and_only_downloads_matching_new_bodies(
    db_session: Session,
):
    """process_emails batches headers and downloads bodies only for new matching mail."""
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
    mock_mail.select.return_value = ("OK", [b"3"])
    mock_mail.search.return_value = ("OK", [b"1 2 3"])
    mock_mail.copy.return_value = ("OK", [b"[COPYUID 1 1 1]"])

    def fake_fetch(seq_set, spec):
        if seq_set == "1,2,3" and "HEADER.FIELDS" in spec:
            return (
                "OK",
                [
                    (
                        b"1 (BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)] {75}",
                        header_1,
                    ),
                    b")",
                    (
                        b"2 (BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)] {75}",
                        header_2,
                    ),
                    b")",
                    (
                        b"3 (BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)] {75}",
                        header_3,
                    ),
                    b")",
                ],
            )
        if seq_set == "3" and spec == "(BODY.PEEK[])":
            return ("OK", [(b"3 (BODY[] {100}", full_body_3)])
        raise AssertionError(f"Unexpected fetch call: {seq_set!r}, {spec!r}")

    mock_mail.fetch.side_effect = fake_fetch

    with patch(
        "app.services.email_processor.imaplib.IMAP4_SSL", return_value=mock_mail
    ):
        process_emails(db_session)

    assert mock_mail.fetch.call_args_list == [
        call(
            "1,2,3", "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
        ),
        call("3", "(BODY.PEEK[])"),
    ]
    entries = get_entries_by_newsletter(db_session, newsletter.id)
    assert {e.message_id for e in entries} == {"<dup-msg-2>", "<new-msg-3>"}
    assert mock_mail.copy.call_args_list == [
        call("2", '"Archive"'),
        call("3", '"Archive"'),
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
    mock_mail.select.return_value = ("OK", [b"5"])
    mock_mail.search.return_value = ("OK", [b"1 2 3 4 5"])

    def fake_fetch(seq_set, spec):
        assert "HEADER.FIELDS" in spec
        return (
            "OK",
            [
                (
                    seq.encode("ascii")
                    + b" (BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)]",
                    make_header(seq.encode("ascii")),
                )
                for seq in seq_set.split(",")
            ],
        )

    mock_mail.fetch.side_effect = fake_fetch

    with (
        patch("app.services.email_processor._HEADER_FETCH_BATCH_SIZE", 2),
        patch("app.services.email_processor.imaplib.IMAP4_SSL", return_value=mock_mail),
    ):
        process_emails(db_session)

    header_spec = "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
    assert mock_mail.fetch.call_args_list == [
        call("1,2", header_spec),
        call("3,4", header_spec),
        call("5", header_spec),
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
    mock_mail.select.return_value = ("OK", [b"2"])
    mock_mail.search.return_value = ("OK", [b"1 2"])
    mock_mail.copy.return_value = ("OK", [b"[COPYUID 1 1 1]"])
    mock_mail.fetch.side_effect = [
        ("NO", [b"Batch error"]),
        (
            "OK",
            [
                (
                    b"1 (BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
                    msg_1_bytes,
                )
            ],
        ),
        ("OK", [(b"1 (BODY[] {100})", msg_1_bytes)]),
        (
            "OK",
            [
                (
                    b"2 (BODY[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
                    header_2_bytes,
                )
            ],
        ),
    ]

    with patch(
        "app.services.email_processor.imaplib.IMAP4_SSL", return_value=mock_mail
    ):
        process_emails(db_session)

    assert mock_mail.fetch.call_args_list == [
        call("1,2", header_spec),
        call("1", header_spec),
        call("1", "(BODY.PEEK[])"),
        call("2", header_spec),
    ]
    entries = get_entries_by_newsletter(db_session, newsletter.id)
    assert len(entries) == 1
    assert entries[0].message_id == "<recovered-1>"
    assert entries[0].subject == "Recovered"
    mock_mail.copy.assert_called_once_with("1", '"Archive"')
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
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.search.return_value = ("OK", [b"1"])
    mock_mail.fetch.return_value = ("NO", [b"Fetch error"])

    with patch(
        "app.services.email_processor.imaplib.IMAP4_SSL", return_value=mock_mail
    ):
        process_emails(db_session)

    mock_mail.fetch.assert_called_once_with(
        "1", "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
    )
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
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

    deleted = _process_single_email(
        "1",
        mock_mail,
        db_session,
        {},
        settings,
    )

    assert deleted is False
    mock_mail.fetch.assert_called_once_with(
        "1", "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
    )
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

    # Matching email: encoded Subject + List-Id should ingest into nl_exact (once) and nl_wild_1.
    msg = Message()
    msg["From"] = "digest@example.com"
    msg["Subject"] = "=?utf-8?Q?Weekly_Roundup_#42?="
    msg["List-Id"] = "Example Digest <news.example.com>"
    msg["Message-ID"] = "<multi-1>"
    msg.set_type("text/html")
    msg.set_payload("<p>Hello Multi</p>", "utf-8")

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

    _process_single_email("1", mock_mail, db_session, sender_map, settings)

    assert len(get_entries_by_newsletter(db_session, nl_exact.id)) == 1
    assert len(get_entries_by_newsletter(db_session, nl_wild_1.id)) == 1
    assert len(get_entries_by_newsletter(db_session, nl_wild_2.id)) == 0
    assert len(get_newsletters(db_session)) == 3

    # Non-matching headers skip body fetch and must NOT trigger auto_add_new_senders.
    filtered_msg = Message()
    filtered_msg["From"] = "digest@example.com"
    filtered_msg["Subject"] = "Account Receipt"
    filtered_msg["List-Id"] = "<billing.example.com>"
    filtered_msg["Message-ID"] = "<filtered-1>"
    mock_mail.fetch.reset_mock()
    mock_mail.fetch.return_value = ("OK", [(b"2 (RFC822)", filtered_msg.as_bytes())])

    _process_single_email("2", mock_mail, db_session, sender_map, settings)
    mock_mail.fetch.assert_called_once_with(
        "2", "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
    )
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
    mock_mail.fetch.return_value = ("OK", [(b"1 (RFC822)", msg.as_bytes())])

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

        # Lock held -> ProcessingInProgressError does NOT flip last_status to error.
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

        # Successful run records running -> success with ingested count.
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
        mock_mail.select.return_value = ("OK", [b"1"])
        mock_mail.search.return_value = ("OK", [b"1"])
        mock_mail.fetch.return_value = ("OK", [(b"1 (BODY[] {50})", msg_bytes)])

        with patch(
            "app.services.email_processor.imaplib.IMAP4_SSL", return_value=mock_mail
        ):
            process_emails(db_session)

        status = get_sync_status()
        assert status.is_running is False
        assert status.last_status == "success"
        assert status.last_emails_processed == 1
        assert status.last_success_at is not None

        # Unexpected error records error and re-raises.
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

        # Thread start failure records error and releases _processing_lock.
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

        # Immediately after start_background_email_processing returns (even before the thread runs),
        # status is already running so immediate GET /imap/status polls never see stale state.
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

        # Background run opens its own SessionLocal, completes, closes DB, and releases lock.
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
            # Wait briefly for thread finally block to close session and release lock.
            assert _processing_lock.acquire(timeout=5)
            _processing_lock.release()
        fake_session.close.assert_called_once()
    finally:
        reset_sync_status()
