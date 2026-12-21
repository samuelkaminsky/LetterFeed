import imaplib
from datetime import datetime
from unittest.mock import ANY, MagicMock, call, patch

import pytest
from sqlalchemy.orm import Session

from app.core.imap import (
    _test_imap_connection,
    get_folders,
    quote_mailbox,
    send_client_id,
)
from app.crud.newsletters import create_newsletter
from app.crud.settings import create_or_update_settings
from app.schemas.newsletters import NewsletterCreate
from app.schemas.settings import SettingsCreate
from app.services.email_processor import process_emails


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_test_imap_connection_success(mock_imap):
    """Test IMAP connection success."""
    mock_imap.return_value.login.return_value = (None, None)
    mock_imap.return_value.logout.return_value = (None, None)
    success, message = _test_imap_connection("imap.test.com", "user", "pass")
    assert success
    assert message == "Connection successful"


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_test_imap_connection_failure(mock_imap):
    """Test IMAP connection failure."""
    mock_imap.return_value.login.side_effect = Exception("Auth failed")
    success, message = _test_imap_connection("imap.test.com", "user", "pass")
    assert not success
    assert message == "Auth failed"


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_get_folders(mock_imap):
    """Test fetching IMAP folders."""
    mock_imap.return_value.login.return_value = (None, None)
    mock_imap.return_value.logout.return_value = (None, None)
    mock_imap.return_value.list.return_value = (
        "OK",
        [b'(NOCONNECT NOSELECT) "/" "INBOX"', b'(NOCONNECT NOSELECT) "/" "Processed"'],
    )
    folders = get_folders("imap.test.com", "user", "pass")
    assert folders == ["INBOX", "Processed"]


def test_send_client_id_registers_and_sends_imap_id_command():
    """Test sending IMAP client identity for providers that require it."""
    mock_mail = MagicMock()
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail._simple_command.return_value = ("OK", [b"ID completed"])

    send_client_id(mock_mail)

    mock_mail._simple_command.assert_called_once_with(
        "ID", '("name" "LetterFeed" "version" "0.4.0" "vendor" "LetterFeed")'
    )


def test_send_client_id_uses_capabilities_advertised_after_login():
    """Servers that only advertise ID once authenticated still get the ID command."""
    mock_mail = MagicMock()
    mock_mail.capabilities = ("IMAP4REV1", "AUTH=PLAIN")
    mock_mail.capability.return_value = ("OK", [b"IMAP4rev1 IDLE ID"])
    mock_mail._simple_command.return_value = ("OK", [b"ID completed"])

    send_client_id(mock_mail)

    mock_mail._simple_command.assert_called_once_with(
        "ID", '("name" "LetterFeed" "version" "0.4.0" "vendor" "LetterFeed")'
    )


def test_send_client_id_skips_servers_without_id_support():
    """Servers that never advertise ID (e.g. Purelymail) are not sent the command."""
    mock_mail = MagicMock()
    mock_mail.capabilities = ("IMAP4REV1", "AUTH=PLAIN")
    mock_mail.capability.return_value = ("OK", [b"IMAP4rev1 IDLE"])

    send_client_id(mock_mail)

    mock_mail._simple_command.assert_not_called()


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_process_emails(mock_imap, db_session: Session):
    """Test processing emails."""
    # Setup settings
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
        search_folder="INBOX",
        move_to_folder="Processed",
        mark_as_read=True,
    )
    create_or_update_settings(db_session, settings_data)

    # Setup newsletter
    newsletter_data = NewsletterCreate(
        name="Test Newsletter", sender_emails=["newsletter@example.com"]
    )
    create_newsletter(db_session, newsletter_data)

    # Mock IMAP connection and email fetching
    mock_mail = MagicMock()
    mock_imap.return_value = mock_mail
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
    mock_mail.login.return_value = ("OK", [b"Login successful"])
    mock_mail.select.return_value = ("OK", [b"1"])

    # Mock email content
    mock_msg_bytes = (
        b"From: newsletter@example.com\n"
        b"Subject: Test Subject\n"
        b"Message-ID: <test@test.com>\n"
        b"Content-Type: text/html; charset=utf-8\n\n"
        b"<p>Test Body</p>"
    )

    def fake_uid(command, *args):
        if command == "SEARCH":
            return ("OK", [b"1"])
        if command == "FETCH":
            return ("OK", [(None, mock_msg_bytes)])
        if command == "COPY":
            return ("OK", [b"[COPYUID ...]"])
        if command == "STORE":
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

    mock_mail.uid.side_effect = fake_uid

    process_emails(db_session)

    # Assertions
    mock_mail.login.assert_called_once_with("test@test.com", "password")
    mock_mail._simple_command.assert_called_once_with(
        "ID", '("name" "LetterFeed" "version" "0.4.0" "vendor" "LetterFeed")'
    )
    mock_mail.select.assert_called_once_with('"INBOX"', readonly=False)
    assert mock_mail.uid.call_args_list == [
        call("SEARCH", "(UNSEEN)"),
        call(
            "FETCH",
            "1",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        ),
        call("FETCH", "1", "(BODY.PEEK[])"),
        call("STORE", "1", "+FLAGS", "\\Seen"),
        call("COPY", "1", '"Processed"'),
        call("STORE", "1", "+FLAGS", "\\Deleted"),
    ]
    mock_mail.expunge.assert_called_once()
    mock_mail.logout.assert_called_once()

    # Verify entry in DB
    from app.crud.entries import get_entries_by_newsletter
    from app.crud.newsletters import get_newsletters

    newsletters = get_newsletters(db_session)
    assert len(newsletters) == 1
    entries = get_entries_by_newsletter(db_session, newsletters[0].id)
    assert len(entries) == 1
    assert entries[0].subject == "Test Subject"
    assert entries[0].body == "<p>Test Body</p>"


@patch("app.core.scheduler.job")
@patch("app.core.scheduler.SessionLocal")
@patch("app.core.scheduler.scheduler")
@patch("app.core.scheduler.datetime")
def test_start_scheduler_with_interval(
    mock_datetime, mock_scheduler, mock_session_local, mock_job, db_session: Session
):
    """Test starting the scheduler with an interval."""
    fixed_now = datetime(2025, 10, 20, 12, 0, 0)
    mock_datetime.now.return_value = fixed_now

    mock_session_local.return_value = db_session
    mock_scheduler.running = False
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
        email_check_interval=30,
    )
    create_or_update_settings(db_session, settings_data)

    from datetime import timedelta

    from app.core.scheduler import (
        INITIAL_CHECK_DELAY_SECONDS,
        start_scheduler_with_interval,
    )

    start_scheduler_with_interval()

    mock_scheduler.add_job.assert_called_with(
        ANY,
        "date",
        run_date=fixed_now + timedelta(seconds=INITIAL_CHECK_DELAY_SECONDS),
        id="initial_email_check",
        replace_existing=True,
        misfire_grace_time=60,
    )
    mock_scheduler.start.assert_called_once()


@patch("app.core.scheduler.SessionLocal")
@patch("app.core.scheduler.process_emails")
def test_scheduler_job(mock_process_emails, mock_session_local, db_session: Session):
    """Test the scheduler job."""
    mock_session_local.return_value = db_session
    from app.core.scheduler import job

    job()
    mock_process_emails.assert_called_once_with(db_session)


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_process_emails_auto_add_sender(mock_imap, db_session: Session):
    """Test processing emails with auto add sender enabled."""
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
        auto_add_new_senders=True,
    )
    create_or_update_settings(db_session, settings_data)

    mock_mail = MagicMock()
    mock_imap.return_value = mock_mail
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    mock_mail.login.return_value = ("OK", [b"Login successful"])
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_msg_bytes = b"From: New Sender <new@example.com>\nSubject: New Email\nMessage-ID: <new@new.com>\n\nHello"
    mock_mail.uid.side_effect = [
        ("OK", [b"1"]),
        ("OK", [(None, mock_msg_bytes)]),
        ("OK", [(None, mock_msg_bytes)]),
    ]

    process_emails(db_session)

    from app.crud.newsletters import get_newsletters

    newsletters = get_newsletters(db_session)
    assert len(newsletters) == 1
    assert len(newsletters[0].senders) == 1
    assert newsletters[0].senders[0].email == "new@example.com"
    assert newsletters[0].name == "New Sender"


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_process_emails_no_settings(mock_imap, db_session: Session):
    """Test processing emails with no settings configured."""
    # This test ensures that email processing is skipped if settings are not configured.
    # In the new flow, initial settings are created at startup, so we call it here.
    from app.crud.settings import create_initial_settings

    create_initial_settings(db_session)
    process_emails(db_session)
    mock_imap.assert_not_called()


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_process_emails_no_move_or_read(mock_imap, db_session: Session):
    """Test processing emails with no move or read."""
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
        mark_as_read=False,
        move_to_folder=None,
    )
    create_or_update_settings(db_session, settings_data)
    create_newsletter(
        db_session,
        NewsletterCreate(name="Test", sender_emails=["newsletter@example.com"]),
    )

    mock_mail = MagicMock()
    mock_imap.return_value = mock_mail
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    mock_mail.login.return_value = ("OK", [b"Login successful"])
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_msg_bytes = b"From: newsletter@example.com\nSubject: Test Subject\nMessage-ID: <test@test.com>\n\nTest Body"
    mock_mail.uid.side_effect = [
        ("OK", [b"1"]),
        ("OK", [(None, mock_msg_bytes)]),
        ("OK", [(None, mock_msg_bytes)]),
    ]

    process_emails(db_session)

    mutating_calls = [
        c
        for c in mock_mail.uid.call_args_list
        if c.args[0] in ("STORE", "COPY", "MOVE")
    ]
    assert mutating_calls == []


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_process_emails_avoids_duplicates(mock_imap, db_session: Session):
    """Test that process_emails avoids processing duplicate emails."""
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
    )
    create_or_update_settings(db_session, settings_data)
    newsletter_data = NewsletterCreate(
        name="Test Newsletter", sender_emails=["newsletter@example.com"]
    )
    newsletter = create_newsletter(db_session, newsletter_data)

    # Create an entry that already exists
    from app.crud.entries import create_entry
    from app.schemas.entries import EntryCreate

    create_entry(
        db_session,
        EntryCreate(
            subject="Existing Subject",
            body="Existing Body",
            message_id="<existing@message.com>",
        ),
        newsletter.id,
    )

    mock_mail = MagicMock()
    mock_imap.return_value = mock_mail
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    mock_mail.login.return_value = ("OK", [b"Login successful"])
    mock_mail.select.return_value = ("OK", [b"1"])
    # This email has the same Message-ID as the one we just created
    mock_msg_bytes = b"From: newsletter@example.com\nSubject: Test Subject\nMessage-ID: <existing@message.com>\n\nTest Body"
    mock_mail.uid.side_effect = [
        ("OK", [b"1"]),
        ("OK", [(None, mock_msg_bytes)]),
    ]

    process_emails(db_session)

    # Verify that no new entry was created and only headers were fetched
    assert mock_mail.uid.call_args_list == [
        call("SEARCH", "(UNSEEN)"),
        call(
            "FETCH",
            "1",
            "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])",
        ),
    ]
    from app.crud.entries import get_entries_by_newsletter

    entries = get_entries_by_newsletter(db_session, newsletter.id)
    assert len(entries) == 1
    assert entries[0].subject == "Existing Subject"


def test_quote_mailbox():
    """Mailbox names are quoted and escaped for the IMAP wire format."""
    assert quote_mailbox("INBOX") == '"INBOX"'
    assert quote_mailbox("Newsletter Archive") == '"Newsletter Archive"'
    # Already-quoted input is not double-quoted
    assert quote_mailbox('"Newsletter Archive"') == '"Newsletter Archive"'
    # Embedded quotes and backslashes are escaped per RFC 3501
    assert quote_mailbox('Say "hi"\\now') == '"Say \\"hi\\"\\\\now"'


@pytest.mark.skipif(
    not hasattr(imaplib.IMAP4, "_astring"),
    reason="this Python's imaplib does not quote mailbox arguments itself",
)
@pytest.mark.parametrize(
    "name", ["INBOX", "Newsletters/Self-Host Weekly", 'Say "hi"', "back\\slash"]
)
def test_quote_mailbox_is_not_double_quoted_by_imaplib(name: str):
    """Newer imaplib releases pass our already-quoted mailbox names through unchanged."""
    mail = imaplib.IMAP4.__new__(imaplib.IMAP4)
    mail._encoding = "ascii"
    quoted = quote_mailbox(name)
    assert mail._astring(quoted) == quoted.encode("ascii")


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_process_emails_quotes_folder_names_with_spaces(mock_imap, db_session: Session):
    """Regression: SELECT/COPY must quote folder names containing spaces."""
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
        search_folder="Newsletters In",
        move_to_folder="Newsletter Archive",
    )
    create_or_update_settings(db_session, settings_data)
    create_newsletter(
        db_session,
        NewsletterCreate(name="NL", sender_emails=["newsletter@example.com"]),
    )

    mock_mail = MagicMock()
    mock_imap.return_value = mock_mail
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    mock_mail.login.return_value = ("OK", [b"Login successful"])
    mock_mail.select.return_value = ("OK", [b"1"])
    msg_bytes = b"From: newsletter@example.com\nSubject: Hi\nMessage-ID: <a@b>\n\nBody"
    mock_mail.uid.side_effect = [
        ("OK", [b"1"]),
        ("OK", [(None, msg_bytes)]),
        ("OK", [(None, msg_bytes)]),
        ("OK", [b"[COPYUID ...]"]),
        ("OK", [b""]),
    ]

    process_emails(db_session)

    mock_mail.select.assert_called_once_with('"Newsletters In"', readonly=False)
    assert call("COPY", "1", '"Newsletter Archive"') in mock_mail.uid.call_args_list


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_process_emails_matches_sender_case_insensitively(
    mock_imap, db_session: Session
):
    """Regression: a registered sender must match regardless of address case."""
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
        auto_add_new_senders=True,
    )
    create_or_update_settings(db_session, settings_data)
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="NL", sender_emails=["News@Example.com"]),
    )

    mock_mail = MagicMock()
    mock_imap.return_value = mock_mail
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    mock_mail.login.return_value = ("OK", [b"Login successful"])
    mock_mail.select.return_value = ("OK", [b"1"])
    msg_bytes = b"From: NEWS@example.COM\nSubject: Hi\nMessage-ID: <c@d>\n\nBody"
    mock_mail.uid.side_effect = [
        ("OK", [b"1"]),
        ("OK", [(None, msg_bytes)]),
        ("OK", [(None, msg_bytes)]),
    ]

    process_emails(db_session)

    from app.crud.entries import get_entries_by_newsletter
    from app.crud.newsletters import get_newsletters

    # Matched the existing newsletter instead of auto-adding a duplicate
    assert len(get_newsletters(db_session)) == 1
    assert len(get_entries_by_newsletter(db_session, newsletter.id)) == 1


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_auto_add_does_not_duplicate_sender_differing_only_by_case(
    mock_imap, db_session: Session
):
    """Auto-add must look up existing senders case-insensitively too."""
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
        auto_add_new_senders=True,
    )
    create_or_update_settings(db_session, settings_data)
    create_newsletter(
        db_session,
        NewsletterCreate(name="Other", sender_emails=["Other@Example.com"]),
    )

    mock_mail = MagicMock()
    mock_imap.return_value = mock_mail
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    mock_mail.login.return_value = ("OK", [b"Login successful"])
    mock_mail.select.return_value = ("OK", [b"1"])
    msg_bytes = b"From: other@example.com\nSubject: Hi\nMessage-ID: <e@f>\n\nBody"
    mock_mail.uid.side_effect = [
        ("OK", [b"1"]),
        ("OK", [(None, msg_bytes)]),
        ("OK", [(None, msg_bytes)]),
    ]

    with patch(
        "app.services.email_processor.get_all_newsletters_for_processing",
        return_value=[],
    ):
        # Simulate the sender_map missing this sender so the auto-add path runs.
        process_emails(db_session)

    from app.crud.newsletters import get_newsletters

    assert len(get_newsletters(db_session)) == 1
