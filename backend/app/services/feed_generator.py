import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from fastapi import Request
from feedgen.feed import FeedGenerator
from sqlalchemy.orm import Session

from app.core.auth import is_auth_enabled
from app.core.config import settings
from app.core.sanitization import extract_lead_image_url, html_to_plain_summary
from app.crud.entries import (
    get_all_entries,
    get_entries_by_newsletter,
    get_entries_by_newsletters,
)
from app.crud.newsletters import get_newsletter_by_identifier, get_newsletters_by_tag
from app.models.entries import Entry

FeedFormat = Literal["atom", "rss", "json"]

FEED_MEDIA_TYPES: dict[FeedFormat, str] = {
    "atom": "application/atom+xml",
    "rss": "application/rss+xml",
    "json": "application/feed+json",
}

_ATOM_NS = "http://www.w3.org/2005/Atom"
_DC_NS = "http://purl.org/dc/elements/1.1/"
ET.register_namespace("", _ATOM_NS)
ET.register_namespace("dc", _DC_NS)


def _trusted_hosts() -> set[str]:
    """Hostnames we are willing to reflect into generated feed URLs.

    Derived from the operator-configured APP_BASE_URL and CORS origins. Any
    Host / X-Forwarded-Host outside this set is attacker-controllable and must
    NOT be trusted: it would otherwise be baked into the cached feed's self /
    alternate / logo links and served to every subscriber (cache poisoning).
    """
    hosts: set[str] = set()
    for origin in (settings.app_base_url, *settings.cors_origins_list):
        netloc = urlsplit(origin if "://" in origin else f"//{origin}").netloc.lower()
        if netloc and "backend:8000" not in netloc:
            hosts.add(netloc)
    return hosts


def _get_base_url(
    request: Request | None = None, base_url_param: str | None = None
) -> str:
    """Determine the application base URL dynamically from request headers or config."""
    if request is not None:
        trusted = _trusted_hosts()
        forwarded_host = request.headers.get("x-forwarded-host")
        forwarded_proto = request.headers.get("x-forwarded-proto", "http")
        # Only reflect a forwarded/Host header if it matches a configured host,
        # so an arbitrary attacker-supplied header can't poison the feed.
        if forwarded_host and forwarded_host.lower() in trusted:
            return f"{forwarded_proto}://{forwarded_host}".rstrip("/")

        # If base_url_param is provided, use it if it's not the internal backend host
        if base_url_param and "backend:8000" not in base_url_param:
            return base_url_param.rstrip("/")

        # Fallback to standard Host header if it is a configured host
        host = request.headers.get("host")
        if host and host.lower() in trusted:
            return f"{request.url.scheme}://{host}".rstrip("/")

    if base_url_param and "backend:8000" not in base_url_param:
        return base_url_param.rstrip("/")

    # Fallback to settings.app_base_url
    url = settings.app_base_url.rstrip("/")
    if url.endswith("/api"):
        url = url[:-4]
    return url


def _with_format_query(url: str, feed_format: FeedFormat) -> str:
    """Append the format query parameter for non-Atom feed URLs."""
    if feed_format == "atom":
        return url
    parts = urlsplit(url)
    params = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != "format"
    ]
    params.append(("format", feed_format))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment)
    )


def _normalize_received_at(received_at: datetime | None) -> datetime:
    """Return a timezone-aware datetime, treating naive timestamps as UTC."""
    if received_at is None:
        return datetime.now(UTC)
    if received_at.tzinfo is None:
        return received_at.replace(tzinfo=UTC)
    return received_at


def _entry_newsletter_name(entry: Entry) -> str | None:
    """Return the entry's newsletter name when present and non-empty."""
    newsletter: object = getattr(entry, "newsletter", None)
    name: object = getattr(newsletter, "name", None) if newsletter is not None else None
    if isinstance(name, str) and name.strip():
        return name
    return None


def _entry_title(entry: Entry, is_master_feed: bool) -> str:
    """Format the feed entry title, prefixing the newsletter name on master feeds."""
    name = _entry_newsletter_name(entry)
    return f"[{name}] {entry.subject}" if is_master_feed and name else entry.subject


def _parse_newsletter_tags(raw_tags: str | None) -> list[str]:
    """Split, strip, and case-insensitively deduplicate comma-separated tags."""
    if not raw_tags:
        return []
    seen: set[str] = set()
    tags: list[str] = []
    for part in raw_tags.split(","):
        tag = part.strip()
        lowered = tag.lower()
        if tag and lowered not in seen:
            seen.add(lowered)
            tags.append(tag)
    return tags


def _entry_url(entry: Entry) -> str | None:
    """Return the entry's canonical HTTP(S) URL when present and valid."""
    raw_url: object = getattr(entry, "url", None)
    if isinstance(raw_url, str) and raw_url.startswith(("http://", "https://")):
        return raw_url
    return None


def _entry_tags(entry: Entry) -> list[str]:
    """Return deduplicated tags from the entry's associated newsletter."""
    newsletter: object = getattr(entry, "newsletter", None)
    raw_tags: object = (
        getattr(newsletter, "tags", None) if newsletter is not None else None
    )
    return _parse_newsletter_tags(raw_tags if isinstance(raw_tags, str) else None)


def _validate_http_url(raw_url: object) -> str | None:
    """Return a trimmed HTTP(S) URL with a valid host, or None."""
    if not isinstance(raw_url, str):
        return None
    candidate = raw_url.strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        return None
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    if (
        parts.scheme.lower() not in {"http", "https"}
        or not parts.netloc
        or not parts.hostname
    ):
        return None
    return candidate


def _infer_image_mime_type(image_url: str) -> str:
    """Infer an image MIME type from a URL path extension, defaulting to JPEG."""
    path = urlsplit(image_url).path.lower()
    if path.endswith(".png"):
        return "image/png"
    if path.endswith(".gif"):
        return "image/gif"
    if path.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def _restore_atom_entry_link_attrs(atom_bytes: bytes, fg: FeedGenerator) -> bytes:
    """Restore rel/type/length attributes on Atom entry links dropped by feedgen 1.0."""
    if not isinstance(atom_bytes, bytes):
        return atom_bytes

    fg_entries: object = fg.entry()
    if not isinstance(fg_entries, list) or not fg_entries:
        return atom_bytes

    links_by_entry_id: dict[str, list[dict[str, str]]] = {}
    for fe in fg_entries:
        entry_id: object = fe.id()
        raw_links: object = fe.link()
        if not isinstance(entry_id, str) or not isinstance(raw_links, list):
            continue
        link_dicts: list[dict[str, str]] = [
            {k: v for k, v in item.items() if isinstance(k, str) and isinstance(v, str)}
            for item in raw_links
            if isinstance(item, dict)
        ]
        if link_dicts:
            links_by_entry_id[entry_id] = link_dicts

    if not links_by_entry_id:
        return atom_bytes

    root = ET.fromstring(atom_bytes)
    entry_tag = f"{{{_ATOM_NS}}}entry"
    id_tag = f"{{{_ATOM_NS}}}id"
    link_tag = f"{{{_ATOM_NS}}}link"
    modified = False

    for entry_elem in root.findall(entry_tag):
        id_elem = entry_elem.find(id_tag)
        if id_elem is None or id_elem.text is None:
            continue
        entry_link_dicts = links_by_entry_id.get(id_elem.text)
        if not entry_link_dicts:
            continue
        link_elems = entry_elem.findall(link_tag)
        for link_elem, link_meta in zip(link_elems, entry_link_dicts, strict=False):
            if link_elem.get("href") != link_meta.get("href"):
                continue
            for attr in ("rel", "type", "hreflang", "title", "length"):
                val = link_meta.get(attr)
                if val and attr not in link_elem.attrib:
                    link_elem.set(attr, val)
                    modified = True

    if not modified:
        return atom_bytes
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _create_feed_generator(
    feed_id: str,
    title: str,
    feed_url: str,
    description: str,
    base_url: str | None = None,
    icon_url: str | None = None,
) -> FeedGenerator:
    """Initialize and configure a FeedGenerator instance."""
    url = (base_url or settings.app_base_url).rstrip("/")
    custom_icon = _validate_http_url(icon_url)
    logo_url = custom_icon or f"{url}/logo.png"
    favicon_url = custom_icon or f"{url}/favicon.ico"

    fg = FeedGenerator()
    fg.load_extension("dc")
    fg.id(feed_id)
    fg.title(title)
    fg.logo(logo_url)
    fg.icon(favicon_url)
    fg.link(href=feed_url, rel="self")
    fg.link(href=f"{url}/", rel="alternate")
    fg.description(description)
    return fg


def _entry_summary_and_lead_image(entry: Entry) -> tuple[str, str | None]:
    """Return (plain_summary, lead_image_url), reusing precomputed columns when present."""
    body = entry.body or ""
    stored_summary: object = getattr(entry, "summary", None)
    stored_image: object = getattr(entry, "lead_image_url", None)
    lead_image = stored_image if isinstance(stored_image, str) else None
    if isinstance(stored_summary, str):
        return stored_summary, lead_image
    if not body:
        return "", lead_image
    return html_to_plain_summary(body), (
        lead_image if lead_image is not None else extract_lead_image_url(body)
    )


def _add_entries_to_feed(
    fg: FeedGenerator, entries: list[Entry], is_master_feed: bool = False
) -> None:
    """Add a list of entries to a FeedGenerator instance."""
    for entry in entries:
        fe = fg.add_entry()
        entry_id = f"urn:letterfeed:entry:{entry.id}"
        fe.id(entry_id)
        fe.guid(entry_id, permalink=False)
        fe.title(_entry_title(entry, is_master_feed))

        newsletter_name = _entry_newsletter_name(entry)
        if newsletter_name is not None:
            fe.author({"name": newsletter_name})
            fe.dc.dc_creator(newsletter_name)

        for tag in _entry_tags(entry):
            fe.category(term=tag)

        entry_url = _entry_url(entry)
        if entry_url is not None:
            fe.link(href=entry_url, rel="alternate")

        body = entry.body or ""
        summary, lead_image_url = _entry_summary_and_lead_image(entry)
        fe.description(summary or entry.subject)
        fe.content(body, type="html")

        if lead_image_url is not None:
            fe.enclosure(lead_image_url, "0", _infer_image_mime_type(lead_image_url))

        timestamp = _normalize_received_at(entry.received_at)
        fe.published(timestamp)
        fe.updated(timestamp)


def _build_json_feed(
    title: str,
    feed_url: str,
    description: str,
    base_url: str,
    entries: list[Entry],
    is_master_feed: bool = False,
    icon_url: str | None = None,
) -> bytes:
    """Serialize newsletter entries into a JSON Feed 1.1 document."""
    url = base_url.rstrip("/")
    custom_icon = _validate_http_url(icon_url)
    items: list[dict[str, object]] = []
    for entry in entries:
        timestamp = _normalize_received_at(entry.received_at).isoformat()
        body = entry.body or ""
        summary, lead_image_url = _entry_summary_and_lead_image(entry)
        item: dict[str, object] = {
            "id": f"urn:letterfeed:entry:{entry.id}",
            "title": _entry_title(entry, is_master_feed),
            "summary": summary or entry.subject,
            "content_html": body,
            "date_published": timestamp,
            "date_modified": timestamp,
        }
        if lead_image_url is not None:
            item["image"] = lead_image_url
        newsletter_name = _entry_newsletter_name(entry)
        if newsletter_name is not None:
            item["authors"] = [{"name": newsletter_name}]
        entry_url = _entry_url(entry)
        if entry_url is not None:
            item["url"] = entry_url
        tags = _entry_tags(entry)
        if tags:
            item["tags"] = tags
        items.append(item)

    payload: dict[str, object] = {
        "version": "https://jsonfeed.org/version/1.1",
        "title": title,
        "home_page_url": f"{url}/",
        "feed_url": feed_url,
        "description": description,
        "icon": custom_icon or f"{url}/logo.png",
        "favicon": custom_icon or f"{url}/favicon.ico",
        "items": items,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def _render_feed(
    feed_format: FeedFormat,
    feed_id: str,
    title: str,
    feed_url: str,
    description: str,
    base_url: str,
    entries: list[Entry],
    is_master_feed: bool = False,
    icon_url: str | None = None,
) -> bytes:
    """Render feed metadata and entries in the requested format."""
    if feed_format == "json":
        return _build_json_feed(
            title=title,
            feed_url=feed_url,
            description=description,
            base_url=base_url,
            entries=entries,
            is_master_feed=is_master_feed,
            icon_url=icon_url,
        )

    fg = _create_feed_generator(
        feed_id=feed_id,
        title=title,
        feed_url=feed_url,
        description=description,
        base_url=base_url,
        icon_url=icon_url,
    )
    _add_entries_to_feed(fg, entries, is_master_feed=is_master_feed)

    if feed_format == "rss":
        return fg.rss_str(pretty=False)
    return _restore_atom_entry_link_attrs(fg.atom_str(pretty=False), fg)


def generate_feed(
    db: Session,
    feed_identifier: str,
    base_url: str | None = None,
    request: Request | None = None,
    limit: int | None = None,
    feed_format: FeedFormat = "atom",
) -> bytes | None:
    """Generate a feed for a given newsletter in the requested format."""
    newsletter = get_newsletter_by_identifier(db, feed_identifier)
    if not newsletter:
        return None

    entries = get_entries_by_newsletter(db, newsletter.id, limit=limit)

    url = _get_base_url(request, base_url)
    feed_path_id = (
        newsletter.id if is_auth_enabled(db) else (newsletter.slug or newsletter.id)
    )
    feed_url = _with_format_query(f"{url}/api/feeds/{feed_path_id}", feed_format)
    sender_emails = ", ".join([s.email for s in newsletter.senders])
    description = f"A feed of newsletters from {sender_emails}"
    icon_url = _validate_http_url(getattr(newsletter, "icon_url", None))

    return _render_feed(
        feed_format=feed_format,
        feed_id=f"urn:letterfeed:newsletter:{newsletter.id}",
        title=newsletter.name,
        feed_url=feed_url,
        description=description,
        base_url=url,
        entries=entries,
        is_master_feed=False,
        icon_url=icon_url,
    )


def generate_master_feed(
    db: Session,
    base_url: str | None = None,
    request: Request | None = None,
    feed_format: FeedFormat = "atom",
) -> bytes:
    """Generate a master feed for all newsletters in the requested format."""
    entries = get_all_entries(db, limit=settings.master_feed_limit)

    url = _get_base_url(request, base_url)
    feed_url = _with_format_query(f"{url}/api/feeds/all", feed_format)

    return _render_feed(
        feed_format=feed_format,
        feed_id="urn:letterfeed:master",
        title="LetterFeed: All Newsletters",
        feed_url=feed_url,
        description="A master feed of all your newsletters.",
        base_url=url,
        entries=entries,
        is_master_feed=True,
    )


def generate_tag_feed(
    db: Session,
    tag: str,
    base_url: str | None = None,
    request: Request | None = None,
    limit: int | None = None,
    feed_format: FeedFormat = "atom",
    newsletter_ids: Sequence[str] | None = None,
) -> bytes | None:
    """Generate a combined feed for all newsletters matching the given tag."""
    normalized_tag = tag.strip().lower()
    if not normalized_tag:
        return None
    if newsletter_ids is None:
        newsletters = get_newsletters_by_tag(db, normalized_tag)
        resolved_ids: Sequence[str] = [nl.id for nl in newsletters]
    else:
        resolved_ids = newsletter_ids
    if not resolved_ids:
        return None

    effective_limit = settings.master_feed_limit if limit is None else limit
    entries = get_entries_by_newsletters(db, resolved_ids, limit=effective_limit)

    url = _get_base_url(request, base_url)
    encoded_tag = quote(normalized_tag, safe="")
    feed_url = _with_format_query(f"{url}/api/feeds/tag/{encoded_tag}", feed_format)

    return _render_feed(
        feed_format=feed_format,
        feed_id=f"urn:letterfeed:tag:{normalized_tag}",
        title=f"LetterFeed: #{normalized_tag}",
        feed_url=feed_url,
        description=f"A combined feed of newsletters tagged #{normalized_tag}.",
        base_url=url,
        entries=entries,
        is_master_feed=True,
    )
