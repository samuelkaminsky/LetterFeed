import uuid
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock, patch

from fastapi import Request
from sqlalchemy.orm import Session

from app.crud.entries import create_entry
from app.crud.newsletters import create_newsletter
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate
from app.services.feed_generator import generate_feed, generate_master_feed


def test_generate_master_feed(db_session: Session):
    """Test the master feed generation for all newsletters."""
    # Create newsletters and entries
    nl1 = create_newsletter(
        db_session,
        NewsletterCreate(name="Newsletter A", sender_emails=["a@example.com"]),
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Entry A1", body="<p>Body A1</p>", message_id=f"<{uuid.uuid4()}>"
        ),
        nl1.id,
    )

    nl2 = create_newsletter(
        db_session,
        NewsletterCreate(name="Newsletter B", sender_emails=["b@example.com"]),
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Entry B1", body="<p>Body B1</p>", message_id=f"<{uuid.uuid4()}>"
        ),
        nl2.id,
    )

    # Generate the master feed
    feed_xml = generate_master_feed(db_session)
    assert feed_xml is not None

    # Parse and verify
    root = ET.fromstring(feed_xml)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    assert root.find("atom:title", ns).text == "LetterFeed: All Newsletters"
    assert root.find("atom:id", ns).text == "urn:letterfeed:master"

    entry_titles = {
        entry.find("atom:title", ns).text for entry in root.findall("atom:entry", ns)
    }
    assert "[Newsletter A] Entry A1" in entry_titles
    assert "[Newsletter B] Entry B1" in entry_titles


def test_generate_feed(db_session: Session):
    """Test the feed generation for a newsletter with entries."""
    # Create a newsletter
    newsletter_data = NewsletterCreate(
        name="Feed Test Newsletter", sender_emails=["feed@example.com"]
    )
    newsletter = create_newsletter(db_session, newsletter_data)

    # Create entries for the newsletter
    entry1_data = EntryCreate(
        subject="First Entry",
        body="<p>This is the first entry.</p>",
        message_id=f"<{uuid.uuid4()}@test.com>",
    )
    create_entry(db_session, entry1_data, newsletter.id)

    entry2_data = EntryCreate(
        subject="Second Entry",
        body="<p>This is the second entry.</p>",
        message_id=f"<{uuid.uuid4()}@test.com>",
    )
    create_entry(db_session, entry2_data, newsletter.id)

    # Generate the feed
    feed_xml = generate_feed(db_session, newsletter.id)
    assert feed_xml is not None

    # Parse the feed XML to verify content
    root = ET.fromstring(feed_xml)
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    # Check for top-level elements
    assert root.find("atom:title", ns).text == newsletter.name
    assert root.find("atom:id", ns).text == f"urn:letterfeed:newsletter:{newsletter.id}"
    assert root.find("atom:logo", ns).text.endswith("/logo.png")
    assert root.find("atom:icon", ns).text.endswith("/favicon.ico")

    # Check for the alternate link
    links = root.findall("atom:link", ns)
    assert any(link.get("rel") == "alternate" and link.get("href") for link in links)

    # Check for entries
    entry_titles = [
        entry.find("atom:title", ns).text for entry in root.findall("atom:entry", ns)
    ]
    assert "First Entry" in entry_titles
    assert "Second Entry" in entry_titles

    # Check content of one entry
    first_entry_element = root.find(".//atom:title[.='First Entry']/..", ns)
    assert (
        first_entry_element.find("atom:content", ns).text
        == "<p>This is the first entry.</p>"
    )


def test_generate_feed_nonexistent_newsletter(db_session: Session):
    """Test feed generation for a non-existent newsletter."""
    feed_xml = generate_feed(db_session, "nonexistent-id")
    assert feed_xml is None


def test_generate_feed_with_proxy_request(db_session: Session):
    """Test that feed generation dynamically uses reverse proxy headers for self-links."""
    # Create a newsletter
    newsletter_data = NewsletterCreate(
        name="Proxy Test", sender_emails=["proxy@example.com"]
    )
    newsletter = create_newsletter(db_session, newsletter_data)

    # Create a mock Request
    mock_request = MagicMock(spec=Request)
    mock_request.headers = {
        "x-forwarded-host": "letterfeed.example.com",
        "x-forwarded-proto": "https",
    }

    # The forwarded host is only reflected when it is a configured/trusted host.
    with patch(
        "app.services.feed_generator._trusted_hosts",
        return_value={"letterfeed.example.com"},
    ):
        feed_xml = generate_feed(db_session, newsletter.id, request=mock_request)
    assert feed_xml is not None

    # Parse the feed XML to verify content
    root = ET.fromstring(feed_xml)
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    # Check for the self link
    links = root.findall("atom:link", ns)
    self_link = next(link for link in links if link.get("rel") == "self")
    assert (
        self_link.get("href")
        == f"https://letterfeed.example.com/api/feeds/{newsletter.id}"
    )

    # Check alternate link, logo, and icon
    alternate_link = next(link for link in links if link.get("rel") == "alternate")
    assert alternate_link.get("href") == "https://letterfeed.example.com/"
    assert root.find("atom:logo", ns).text == "https://letterfeed.example.com/logo.png"
    assert (
        root.find("atom:icon", ns).text == "https://letterfeed.example.com/favicon.ico"
    )


def test_generate_master_feed_with_proxy_request(db_session: Session):
    """Test that master feed generation dynamically uses reverse proxy headers for self-links."""
    # Create a mock Request
    mock_request = MagicMock(spec=Request)
    mock_request.headers = {
        "x-forwarded-host": "letterfeed.example.com",
        "x-forwarded-proto": "https",
    }

    # The forwarded host is only reflected when it is a configured/trusted host.
    with patch(
        "app.services.feed_generator._trusted_hosts",
        return_value={"letterfeed.example.com"},
    ):
        feed_xml = generate_master_feed(db_session, request=mock_request)
    assert feed_xml is not None

    # Parse the feed XML to verify content
    root = ET.fromstring(feed_xml)
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    # Check for the self link
    links = root.findall("atom:link", ns)
    self_link = next(link for link in links if link.get("rel") == "self")
    assert self_link.get("href") == "https://letterfeed.example.com/api/feeds/all"


def test_generate_feed_ignores_untrusted_forwarded_host(db_session: Session):
    """An attacker-supplied X-Forwarded-Host must not be reflected into feed links."""
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(name="Poison Test", sender_emails=["poison@example.com"]),
    )

    mock_request = MagicMock(spec=Request)
    mock_request.url.scheme = "http"
    mock_request.headers = {
        "x-forwarded-host": "evil.example.net",
        "x-forwarded-proto": "https",
        "host": "evil.example.net",
    }

    # No trusted hosts configured -> the spoofed header is ignored and generation
    # falls back to the configured app_base_url instead of the attacker's host.
    with patch("app.services.feed_generator._trusted_hosts", return_value=set()):
        feed_xml = generate_feed(db_session, newsletter.id, request=mock_request)
    assert feed_xml is not None
    assert b"evil.example.net" not in feed_xml


def test_generate_rss_feed_and_master_feed(db_session: Session):
    """Test RSS 2.0 XML generation for newsletter and master feeds."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="RSS Newsletter", sender_emails=["rss@example.com"]),
    )
    entry = create_entry(
        db_session,
        EntryCreate(
            subject="RSS Entry",
            body="<p>RSS body</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
        ),
        nl.id,
    )

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {
        "x-forwarded-host": "letterfeed.example.com",
        "x-forwarded-proto": "https",
    }
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    with patch(
        "app.services.feed_generator._trusted_hosts",
        return_value={"letterfeed.example.com"},
    ):
        nl_rss = generate_feed(
            db_session, nl.id, request=mock_request, feed_format="rss"
        )
        master_rss = generate_master_feed(
            db_session, request=mock_request, feed_format="rss"
        )

    assert nl_rss is not None
    nl_root = ET.fromstring(nl_rss)
    assert nl_root.tag == "rss"
    assert nl_root.get("version") == "2.0"
    nl_channel = nl_root.find("channel")
    assert nl_channel is not None
    assert nl_channel.findtext("title") == "RSS Newsletter"
    assert (
        nl_channel.findtext("description")
        == "A feed of newsletters from rss@example.com"
    )
    assert nl_channel.findtext("link") == "https://letterfeed.example.com/"
    self_link = nl_channel.find("atom:link", ns)
    assert self_link is not None
    assert self_link.get("rel") == "self"
    assert self_link.get("href") == (
        f"https://letterfeed.example.com/api/feeds/{nl.id}?format=rss"
    )
    nl_item = nl_channel.find("item")
    assert nl_item is not None
    assert nl_item.findtext("title") == "RSS Entry"
    assert nl_item.findtext("description") == "RSS body"
    assert (
        nl_item.findtext(
            "content:encoded",
            namespaces={"content": "http://purl.org/rss/1.0/modules/content/"},
        )
        == "<p>RSS body</p>"
    )
    guid = nl_item.find("guid")
    assert guid is not None
    assert guid.get("isPermaLink") == "false"
    assert guid.text == f"urn:letterfeed:entry:{entry.id}"
    assert nl_item.findtext("pubDate") is not None

    master_root = ET.fromstring(master_rss)
    assert master_root.tag == "rss"
    master_channel = master_root.find("channel")
    assert master_channel is not None
    master_self = master_channel.find("atom:link", ns)
    assert master_self is not None
    assert master_self.get("href") == (
        "https://letterfeed.example.com/api/feeds/all?format=rss"
    )
    master_titles = {item.findtext("title") for item in master_channel.findall("item")}
    assert "[RSS Newsletter] RSS Entry" in master_titles


def test_generate_json_feed_and_master_feed(db_session: Session):
    """Test JSON Feed 1.1 generation for newsletter and master feeds."""
    import json
    from datetime import datetime

    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="JSON Newsletter", sender_emails=["json@example.com"]),
    )
    entry = create_entry(
        db_session,
        EntryCreate(
            subject="JSON Entry",
            body="<p>JSON body</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
        ),
        nl.id,
    )

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {
        "x-forwarded-host": "letterfeed.example.com",
        "x-forwarded-proto": "https",
    }

    with patch(
        "app.services.feed_generator._trusted_hosts",
        return_value={"letterfeed.example.com"},
    ):
        nl_bytes = generate_feed(
            db_session, nl.id, request=mock_request, feed_format="json"
        )
        master_bytes = generate_master_feed(
            db_session, request=mock_request, feed_format="json"
        )

    assert nl_bytes is not None
    nl_data = json.loads(nl_bytes.decode("utf-8"))
    assert nl_data["version"] == "https://jsonfeed.org/version/1.1"
    assert nl_data["title"] == "JSON Newsletter"
    assert nl_data["home_page_url"] == "https://letterfeed.example.com/"
    assert (
        nl_data["feed_url"]
        == f"https://letterfeed.example.com/api/feeds/{nl.id}?format=json"
    )
    assert nl_data["description"] == "A feed of newsletters from json@example.com"
    assert nl_data["icon"] == "https://letterfeed.example.com/logo.png"
    assert nl_data["favicon"] == "https://letterfeed.example.com/favicon.ico"
    assert len(nl_data["items"]) == 1
    item = nl_data["items"][0]
    assert item["id"] == f"urn:letterfeed:entry:{entry.id}"
    assert item["title"] == "JSON Entry"
    assert item["content_html"] == "<p>JSON body</p>"
    assert item["authors"] == [{"name": "JSON Newsletter"}]
    assert datetime.fromisoformat(item["date_published"]).tzinfo is not None
    assert datetime.fromisoformat(item["date_modified"]).tzinfo is not None

    master_data = json.loads(master_bytes.decode("utf-8"))
    assert master_data["version"] == "https://jsonfeed.org/version/1.1"
    assert master_data["feed_url"] == (
        "https://letterfeed.example.com/api/feeds/all?format=json"
    )
    master_titles = {it["title"] for it in master_data["items"]}
    assert "[JSON Newsletter] JSON Entry" in master_titles


def test_with_format_query_preserves_existing_params():
    """Appending format must preserve existing query parameters such as token."""
    from app.services.feed_generator import _with_format_query

    assert (
        _with_format_query("https://example.com/api/feeds/all", "atom")
        == "https://example.com/api/feeds/all"
    )
    assert (
        _with_format_query("https://example.com/api/feeds/all", "rss")
        == "https://example.com/api/feeds/all?format=rss"
    )
    assert (
        _with_format_query("https://example.com/api/feeds/all?token=abc", "json")
        == "https://example.com/api/feeds/all?token=abc&format=json"
    )
    assert (
        _with_format_query(
            "https://example.com/api/feeds/all?token=abc&format=rss", "json"
        )
        == "https://example.com/api/feeds/all?token=abc&format=json"
    )


def test_feed_endpoints_formats_cache_etag_head_and_gzip(client, db_session: Session):
    """Test /feeds/all and /feeds/{id} with rss/json formats, validation, and caching."""
    import json

    from app.models.feed_cache import FeedCache

    unique_email = f"formats_{uuid.uuid4()}@example.com"
    newsletter_id = client.post(
        "/newsletters",
        json={"name": "Formats NL", "sender_emails": [unique_email]},
    ).json()["id"]
    client.post(
        f"/newsletters/{newsletter_id}/entries",
        json={
            "subject": "Formats Entry",
            "body": "<p>" + "Z" * 1500 + "</p>",
            "message_id": f"<formats_{uuid.uuid4()}@test.com>",
        },
    )

    # Default stays Atom
    atom_res = client.get(f"/feeds/{newsletter_id}")
    assert atom_res.status_code == 200
    assert atom_res.headers["content-type"].startswith("application/atom+xml")

    # Master RSS and JSON
    master_rss = client.get("/feeds/all?format=rss")
    assert master_rss.status_code == 200
    assert master_rss.headers["content-type"].startswith("application/rss+xml")
    assert ET.fromstring(master_rss.text).tag == "rss"

    master_json = client.get("/feeds/all?format=json")
    assert master_json.status_code == 200
    assert master_json.headers["content-type"].startswith("application/feed+json")
    assert json.loads(master_json.text)["version"] == "https://jsonfeed.org/version/1.1"

    # Individual newsletter RSS and JSON
    nl_rss = client.get(f"/feeds/{newsletter_id}?format=rss")
    assert nl_rss.status_code == 200
    assert nl_rss.headers["content-type"].startswith("application/rss+xml")
    assert ET.fromstring(nl_rss.text).tag == "rss"

    nl_json = client.get(f"/feeds/{newsletter_id}?format=json")
    assert nl_json.status_code == 200
    assert nl_json.headers["content-type"].startswith("application/feed+json")
    assert json.loads(nl_json.text)["title"] == "Formats NL"

    # Distinct ETags and separate FeedCache keys per format
    assert (
        len({atom_res.headers["ETag"], nl_rss.headers["ETag"], nl_json.headers["ETag"]})
        == 3
    )
    for expected_key in (
        "master:rss",
        "master:json",
        newsletter_id,
        f"{newsletter_id}:rss",
        f"{newsletter_id}:json",
    ):
        assert (
            db_session.query(FeedCache)
            .filter(FeedCache.feed_id == expected_key)
            .first()
            is not None
        )

    # Invalid format returns 422
    assert client.get("/feeds/all?format=xml").status_code == 422
    assert client.get(f"/feeds/{newsletter_id}?format=yaml").status_code == 422

    # 304 ETag handling for non-atom formats
    rss_304 = client.get(
        f"/feeds/{newsletter_id}?format=rss",
        headers={"If-None-Match": nl_rss.headers["ETag"]},
    )
    assert rss_304.status_code == 304
    json_304 = client.get(
        "/feeds/all?format=json",
        headers={"If-None-Match": master_json.headers["ETag"]},
    )
    assert json_304.status_code == 304

    # HEAD responses preserve format media type with empty body
    head_rss = client.head(f"/feeds/{newsletter_id}?format=rss")
    assert head_rss.status_code == 200
    assert head_rss.content == b""
    assert head_rss.headers["content-type"].startswith("application/rss+xml")
    assert int(head_rss.headers["content-length"]) > 0

    head_json = client.head("/feeds/all?format=json")
    assert head_json.status_code == 200
    assert head_json.content == b""
    assert head_json.headers["content-type"].startswith("application/feed+json")

    # Gzip compression preserves format media type
    gz_rss = client.get(
        f"/feeds/{newsletter_id}?format=rss", headers={"Accept-Encoding": "gzip"}
    )
    assert gz_rss.status_code == 200
    assert gz_rss.headers.get("content-encoding") == "gzip"
    assert gz_rss.headers["content-type"].startswith("application/rss+xml")
    assert ET.fromstring(gz_rss.text).tag == "rss"

    gz_json = client.get(
        f"/feeds/{newsletter_id}?format=json", headers={"Accept-Encoding": "gzip"}
    )
    assert gz_json.status_code == 200
    assert gz_json.headers.get("content-encoding") == "gzip"
    assert gz_json.headers["content-type"].startswith("application/feed+json")
    assert json.loads(gz_json.text)["title"] == "Formats NL"
