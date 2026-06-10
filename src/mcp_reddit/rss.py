"""
Reddit Atom/RSS feed client - no API keys required.

Reddit shut down unauthenticated .json access in May 2026; the .rss
(Atom) feeds remain public. They expose titles, authors, timestamps,
selftext, and image previews - but NOT scores, upvote ratios, comment
counts, NSFW flags, or comment threading, so the schema only carries
what the feed provides.
"""

import asyncio
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

import aiohttp

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
BASE_URLS = [
    "https://old.reddit.com",
    "https://www.reddit.com",
]

ATOM = "{http://www.w3.org/2005/Atom}"
MEDIA = "{http://search.yahoo.com/mrss/}"

# Reddit wraps user-written markdown (selftext, comment bodies) in these markers
_SELFTEXT_RE = re.compile(r"<!-- SC_OFF -->(.*?)<!-- SC_ON -->", re.DOTALL)
_REDDIT_HOST_RE = re.compile(r"https?://(?:[a-z]+\.)?reddit\.com(/.*)")

_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")


class _ContentParser(HTMLParser):
    """Collects text, anchors, and image sources from entry HTML."""

    def __init__(self):
        super().__init__()
        self.text_parts = []
        self.anchors = []  # (href, anchor text)
        self.images = []
        self._href = None
        self._anchor_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self._href = attrs.get("href")
            self._anchor_text = []
        elif tag == "img" and attrs.get("src"):
            self.images.append(attrs["src"])

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.anchors.append((self._href, "".join(self._anchor_text).strip()))
            self._href = None
        elif tag in ("p", "br", "li", "div"):
            self.text_parts.append("\n")

    def handle_data(self, data):
        self.text_parts.append(data)
        if self._href is not None:
            self._anchor_text.append(data)


def parse_content(html: str) -> _ContentParser:
    parser = _ContentParser()
    parser.feed(html or "")
    return parser


def html_to_text(html: str) -> str:
    """Convert entry HTML to plain text, preserving paragraph breaks."""
    raw = "".join(parse_content(html).text_parts)
    lines = [" ".join(line.split()) for line in raw.split("\n")]
    return "\n".join(line for line in lines if line).strip()


async def fetch_feed(session, path: str, retries: int = 3) -> list[dict] | None:
    """Fetch an Atom feed path (e.g. /r/python/new.rss?limit=100).

    Tries each base URL with retries; returns parsed entries or None.
    """
    for base in BASE_URLS:
        for attempt in range(retries):
            try:
                async with session.get(
                    f"{base}{path}", timeout=aiohttp.ClientTimeout(total=15)
                ) as response:
                    if response.status == 200:
                        return parse_entries(await response.text())
                    if response.status == 429:
                        await asyncio.sleep(5 * (attempt + 1))
                    else:
                        break  # 403/404 etc: try next base URL
            except ET.ParseError:
                break
            except Exception:
                if attempt < retries - 1:
                    await asyncio.sleep(2)
    return None


def parse_entries(xml_text: str) -> list[dict]:
    """Parse Atom XML into a list of entry dicts."""
    root = ET.fromstring(xml_text)
    entries = []
    for e in root.iter(f"{ATOM}entry"):
        author = e.find(f"{ATOM}author/{ATOM}name")
        link = e.find(f"{ATOM}link")
        published = e.find(f"{ATOM}published")
        updated = e.find(f"{ATOM}updated")
        thumbnail = e.find(f"{MEDIA}thumbnail")
        title = e.find(f"{ATOM}title")
        content = e.find(f"{ATOM}content")
        entry_id = e.find(f"{ATOM}id")

        when = published if published is not None else updated
        entries.append(
            {
                "id": entry_id.text if entry_id is not None else "",
                "title": title.text if title is not None else "",
                "author": (author.text or "").removeprefix("/u/") if author is not None else None,
                "link": link.attrib.get("href", "") if link is not None else "",
                "published": when.text if when is not None else None,
                "content": content.text or "" if content is not None else "",
                "thumbnail": thumbnail.attrib.get("url") if thumbnail is not None else None,
            }
        )
    return entries


def to_permalink(url: str) -> str:
    """Strip scheme and host from a reddit.com URL."""
    match = _REDDIT_HOST_RE.match(url or "")
    return match.group(1) if match else (url or "")


def _classify_post(url: str, permalink: str) -> str:
    if not url or to_permalink(url) == permalink:
        return "text"
    lowered = url.lower()
    if "reddit.com/gallery/" in lowered:
        return "gallery"
    if "v.redd.it" in lowered:
        return "video"
    if "i.redd.it" in lowered or any(ext in lowered for ext in _IMAGE_EXTS):
        return "image"
    return "link"


# CSV schemas produced by entry_to_post / entry_to_comment; used to detect
# data files written by pre-RSS versions (which had wider schemas)
POST_COLUMNS = [
    "id", "title", "author", "created_utc",
    "permalink", "url", "selftext", "post_type",
]
COMMENT_COLUMNS = ["post_permalink", "comment_id", "author", "body", "created_utc"]


def entry_to_post(entry: dict) -> tuple[dict, list[str]]:
    """Convert a t3_* Atom entry to the post schema.

    Returns (post, preview_image_urls).
    """
    parsed = parse_content(entry["content"])
    permalink = to_permalink(entry["link"])

    # "[link]" anchor points at the post's destination URL
    url = next(
        (href for href, text in parsed.anchors if text == "[link]"), entry["link"]
    )

    selftext_match = _SELFTEXT_RE.search(entry["content"])
    selftext = html_to_text(selftext_match.group(1)) if selftext_match else ""

    post_type = _classify_post(url, permalink)

    images = list(dict.fromkeys(parsed.images))
    if entry["thumbnail"]:
        images = list(dict.fromkeys([entry["thumbnail"]] + images))

    post = {
        "id": entry["id"].removeprefix("t3_"),
        "title": entry["title"],
        "author": entry["author"],
        "created_utc": entry["published"],
        "permalink": permalink,
        "url": url,
        "selftext": selftext,
        "post_type": post_type,
    }
    return post, images


def entry_to_comment(entry: dict, post_permalink: str) -> dict:
    """Convert a t1_* Atom entry to the comment schema (flat, no scores)."""
    body_match = _SELFTEXT_RE.search(entry["content"])
    body = html_to_text(body_match.group(1) if body_match else entry["content"])
    return {
        "post_permalink": post_permalink,
        "comment_id": entry["id"].removeprefix("t1_"),
        "author": entry["author"],
        "body": body,
        "created_utc": entry["published"],
    }
