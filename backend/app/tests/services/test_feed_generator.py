import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from feedgen.feed import FeedGenerator

from app.services.feed_generator import (
    _parse_newsletter_tags,
    _render_feed,
    generate_master_feed,
)


@pytest.fixture
def mock_db_session():
    """Fixture for a mock database session."""
    return MagicMock()


@patch("app.services.feed_generator.settings")
def test_generate_master_feed_respects_limit(mock_settings, mock_db_session):
    """Test that the master feed generation respects the MASTER_FEED_LIMIT."""
    # Arrange
    limit = 5
    mock_settings.master_feed_limit = limit

    # Create more mock entries than the limit
    mock_entries = [MagicMock() for _ in range(limit + 5)]

    with (
        patch(
            "app.services.feed_generator.get_all_entries", return_value=mock_entries
        ) as mock_get_all_entries,
        patch(
            "app.services.feed_generator._create_feed_generator"
        ) as mock_create_feed_generator,
        patch(
            "app.services.feed_generator._add_entries_to_feed"
        ) as mock_add_entries_to_feed,
    ):
        mock_fg = MagicMock(spec=FeedGenerator)
        mock_create_feed_generator.return_value = mock_fg
        mock_fg.atom_str.return_value = "fake_atom_string"

        # Act
        result = generate_master_feed(mock_db_session)

        # Assert
        mock_get_all_entries.assert_called_once_with(mock_db_session, limit=limit)
        mock_create_feed_generator.assert_called_once()
        mock_add_entries_to_feed.assert_called_once_with(
            mock_fg, mock_entries, is_master_feed=True
        )
        assert result == "fake_atom_string"


@patch("app.services.feed_generator.settings")
def test_generate_master_feed_rss_dispatches_to_rss_str(mock_settings, mock_db_session):
    """Test that feed_format='rss' renders via FeedGenerator.rss_str."""
    mock_settings.master_feed_limit = 5
    mock_settings.app_base_url = "https://feeds.example.com"

    with (
        patch("app.services.feed_generator.get_all_entries", return_value=[]),
        patch(
            "app.services.feed_generator._create_feed_generator"
        ) as mock_create_feed_generator,
        patch("app.services.feed_generator._add_entries_to_feed"),
    ):
        mock_fg = MagicMock(spec=FeedGenerator)
        mock_create_feed_generator.return_value = mock_fg
        mock_fg.rss_str.return_value = b"<rss/>"

        result = generate_master_feed(mock_db_session, feed_format="rss")

        mock_fg.rss_str.assert_called_once_with(pretty=False)
        assert result == b"<rss/>"
        assert (
            mock_create_feed_generator.call_args.kwargs["feed_url"]
            == "https://feeds.example.com/api/feeds/all?format=rss"
        )


def test_parse_newsletter_tags_strips_and_deduplicates_case_insensitively():
    assert _parse_newsletter_tags(None) == []
    assert _parse_newsletter_tags(" ,  , ") == []
    assert _parse_newsletter_tags("Tech, ai , tech,  AI , Science,  ") == [
        "Tech",
        "ai",
        "Science",
    ]


def test_render_feed_atom_rss_json_parity():
    received = datetime(2026, 12, 1, 12, 30, tzinfo=UTC)
    newsletter = SimpleNamespace(name="Weekly Digest", tags="Tech, AI, tech, Systems")
    entry = SimpleNamespace(
        id="entry-1",
        subject="Issue #42",
        body="<p>Hello <strong>subscribers</strong>.</p><p>Second paragraph.</p>",
        received_at=received,
        url="https://digest.example.com/issues/42",
        newsletter=newsletter,
    )

    atom_xml = _render_feed(
        feed_format="atom",
        feed_id="urn:letterfeed:master",
        title="Master",
        feed_url="https://feeds.example.com/api/feeds/all",
        description="All newsletters",
        base_url="https://feeds.example.com",
        entries=[entry],
        is_master_feed=True,
    )
    atom_root = ET.fromstring(atom_xml)
    atom_ns = {"atom": "http://www.w3.org/2005/Atom"}
    atom_entry = atom_root.find("atom:entry", atom_ns)
    assert atom_entry is not None
    assert atom_entry.findtext("atom:title", namespaces=atom_ns) == (
        "[Weekly Digest] Issue #42"
    )
    assert atom_entry.findtext("atom:author/atom:name", namespaces=atom_ns) == (
        "Weekly Digest"
    )
    assert [
        cat.get("term") for cat in atom_entry.findall("atom:category", atom_ns)
    ] == ["Tech", "AI", "Systems"]
    atom_link = atom_entry.find("atom:link", atom_ns)
    assert atom_link is not None
    assert atom_link.get("href") == "https://digest.example.com/issues/42"
    atom_content = atom_entry.find("atom:content", atom_ns)
    assert atom_content is not None
    assert atom_content.get("type") == "html"
    assert atom_content.text == entry.body

    rss_xml = _render_feed(
        feed_format="rss",
        feed_id="urn:letterfeed:master",
        title="Master",
        feed_url="https://feeds.example.com/api/feeds/all?format=rss",
        description="All newsletters",
        base_url="https://feeds.example.com",
        entries=[entry],
        is_master_feed=True,
    )
    rss_root = ET.fromstring(rss_xml)
    rss_ns = {
        "dc": "http://purl.org/dc/elements/1.1/",
        "content": "http://purl.org/rss/1.0/modules/content/",
    }
    rss_item = rss_root.find("channel/item")
    assert rss_item is not None
    assert rss_item.findtext("dc:creator", namespaces=rss_ns) == "Weekly Digest"
    assert [cat.text for cat in rss_item.findall("category")] == [
        "Tech",
        "AI",
        "Systems",
    ]
    assert rss_item.findtext("link") == "https://digest.example.com/issues/42"
    assert rss_item.findtext("description") == "Hello subscribers . Second paragraph."
    assert rss_item.findtext("content:encoded", namespaces=rss_ns) == entry.body

    json_bytes = _render_feed(
        feed_format="json",
        feed_id="urn:letterfeed:master",
        title="Master",
        feed_url="https://feeds.example.com/api/feeds/all?format=json",
        description="All newsletters",
        base_url="https://feeds.example.com",
        entries=[entry],
        is_master_feed=True,
    )
    json_data = json.loads(json_bytes.decode("utf-8"))
    json_item = json_data["items"][0]
    assert json_item["authors"] == [{"name": "Weekly Digest"}]
    assert json_item["url"] == "https://digest.example.com/issues/42"
    assert json_item["tags"] == ["Tech", "AI", "Systems"]
    assert json_item["content_html"] == entry.body


def test_render_feed_handles_missing_metadata_and_invalid_url():
    received = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    entry = SimpleNamespace(
        id="entry-2",
        subject="Empty Body Subject",
        body="",
        received_at=received,
        url="javascript:alert(1)",
        newsletter=None,
    )

    rss_xml = _render_feed(
        feed_format="rss",
        feed_id="urn:letterfeed:nl:1",
        title="Single",
        feed_url="https://feeds.example.com/api/feeds/1?format=rss",
        description="One newsletter",
        base_url="https://feeds.example.com",
        entries=[entry],
        is_master_feed=False,
    )
    rss_root = ET.fromstring(rss_xml)
    rss_ns = {"dc": "http://purl.org/dc/elements/1.1/"}
    rss_item = rss_root.find("channel/item")
    assert rss_item is not None
    assert rss_item.findtext("description") == "Empty Body Subject"
    assert rss_item.find("link") is None
    assert rss_item.find("dc:creator", namespaces=rss_ns) is None
    assert rss_item.findall("category") == []

    json_bytes = _render_feed(
        feed_format="json",
        feed_id="urn:letterfeed:nl:1",
        title="Single",
        feed_url="https://feeds.example.com/api/feeds/1?format=json",
        description="One newsletter",
        base_url="https://feeds.example.com",
        entries=[entry],
        is_master_feed=False,
    )
    json_item = json.loads(json_bytes.decode("utf-8"))["items"][0]
    assert "url" not in json_item
    assert "tags" not in json_item
    assert "authors" not in json_item

    master_atom = _render_feed(
        feed_format="atom",
        feed_id="urn:letterfeed:master",
        title="Master",
        feed_url="https://feeds.example.com/api/feeds/all",
        description="All newsletters",
        base_url="https://feeds.example.com",
        entries=[entry],
        is_master_feed=True,
    )
    atom_root = ET.fromstring(master_atom)
    atom_ns = {"atom": "http://www.w3.org/2005/Atom"}
    assert (
        atom_root.findtext("atom:entry/atom:title", namespaces=atom_ns)
        == "Empty Body Subject"
    )
    master_json = _render_feed(
        feed_format="json",
        feed_id="urn:letterfeed:master",
        title="Master",
        feed_url="https://feeds.example.com/api/feeds/all?format=json",
        description="All newsletters",
        base_url="https://feeds.example.com",
        entries=[entry],
        is_master_feed=True,
    )
    assert (
        json.loads(master_json.decode("utf-8"))["items"][0]["title"]
        == "Empty Body Subject"
    )
