"""
Async Reddit scraper backed by public Atom/RSS feeds - no API keys.

Reddit shut down unauthenticated .json access in May 2026, so this
module fetches the still-public .rss feeds instead (see rss.py for
what data is and isn't available). Media download is best-effort:
only preview images exposed in the feed; videos can't be resolved
without the JSON API.
"""

import asyncio
import os
import re
import time
from urllib.parse import urlparse

import aiofiles
import aiohttp
import pandas as pd

from .rss import (
    COMMENT_COLUMNS,
    POST_COLUMNS,
    USER_AGENT,
    entry_to_comment,
    entry_to_post,
    fetch_feed,
)

MAX_CONCURRENT = 10
PAGE_DELAY_SECONDS = 2  # unauthenticated feeds are rate-limited per IP


def target_dir(data_dir, target, is_user):
    """Directory where a subreddit's or user's scraped data lives."""
    prefix = "u" if is_user else "r"
    return f"{data_dir}/{prefix}_{target}"


async def _download_image(session, url, save_path, semaphore):
    if os.path.exists(save_path):
        return True
    async with semaphore:
        try:
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=60)
            ) as response:
                if response.status == 200:
                    async with aiofiles.open(save_path, "wb") as f:
                        async for chunk in response.content.iter_chunked(8192):
                            await f.write(chunk)
                    return True
        except Exception:
            pass
    return False


async def _fetch_comments(session, permalink, semaphore):
    async with semaphore:
        entries = await fetch_feed(session, f"{permalink}.rss?limit=100")
    if not entries:
        return []
    return [
        entry_to_comment(e, permalink)
        for e in entries
        if e["id"].startswith("t1_")
    ]


def _image_download_tasks(session, images, post_id, images_dir, semaphore):
    """Start downloads for up to 5 images; returns (tasks, save_paths)."""
    tasks, paths = [], []
    for i, img_url in enumerate(images[:5]):
        ext = os.path.splitext(urlparse(img_url).path)[1] or ".jpg"
        save_path = f"{images_dir}/{post_id}_{i}{ext}"
        tasks.append(
            asyncio.ensure_future(
                _download_image(session, img_url, save_path, semaphore)
            )
        )
        paths.append(save_path)
    return tasks, paths


def _migrate_csv_schema(path, expected_columns):
    """Convert CSVs written by pre-RSS versions to the current schema.

    Old files carried extra columns (score, flair, ...) that RSS can't
    populate and that would misalign appended rows. Keep the shared
    columns so existing data stays queryable, and preserve the original
    as .pre-rss.bak. Unreadable files are just moved aside.
    """
    if not os.path.exists(path):
        return
    try:
        header = list(pd.read_csv(path, nrows=0).columns)
        if header == expected_columns:
            return
        df = pd.read_csv(path)
        os.replace(path, f"{path}.pre-rss.bak")
        df.reindex(columns=expected_columns).to_csv(path, index=False)
    except Exception:
        if os.path.exists(path):
            os.replace(path, f"{path}.pre-rss.bak")


def _load_seen_permalinks(posts_file):
    if not os.path.exists(posts_file):
        return set()
    try:
        df = pd.read_csv(posts_file)
        return set(df["permalink"].astype(str).tolist())
    except Exception:
        return set()


def _append_csv(rows, path):
    if not rows:
        return
    df = pd.DataFrame(rows)
    if os.path.exists(path):
        df.to_csv(path, mode="a", header=False, index=False)
    else:
        df.to_csv(path, index=False)


async def scrape_async(
    target,
    limit=100,
    is_user=False,
    download_media=True,
    scrape_comments=True,
    data_dir="data",
):
    """
    Scrape a subreddit or user via RSS feeds.

    Args:
        target: Subreddit or username
        limit: Max posts to scrape
        is_user: True if scraping a user
        download_media: Download preview images (videos unavailable via RSS)
        scrape_comments: Scrape comments (flat, no scores)
        data_dir: Directory to store data
    """
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    base_dir = target_dir(data_dir, target, is_user)
    images_dir = f"{base_dir}/media/images"
    os.makedirs(images_dir, exist_ok=True)

    listing_path = f"/user/{target}/submitted" if is_user else f"/r/{target}/new"
    posts_file = f"{base_dir}/posts.csv"
    comments_file = f"{base_dir}/comments.csv"
    _migrate_csv_schema(posts_file, POST_COLUMNS)
    _migrate_csv_schema(comments_file, COMMENT_COLUMNS)
    seen_permalinks = _load_seen_permalinks(posts_file)

    start_time = time.time()
    all_posts = []
    all_comments = []
    media_tasks = []

    async with aiohttp.ClientSession(headers={"User-Agent": USER_AGENT}) as session:
        after = None
        while len(all_posts) < limit:
            query = f"?limit={min(100, limit - len(all_posts))}"
            if after:
                query += f"&after={after}"
            entries = await fetch_feed(session, f"{listing_path}.rss{query}")
            if not entries:
                break

            comment_tasks = []
            for entry in entries:
                if not entry["id"].startswith("t3_"):
                    continue
                post, images = entry_to_post(entry)

                if post["permalink"] in seen_permalinks:
                    continue
                seen_permalinks.add(post["permalink"])
                all_posts.append(post)

                if download_media and images:
                    tasks, _ = _image_download_tasks(
                        session, images, post["id"], images_dir, semaphore
                    )
                    media_tasks.extend(tasks)
                if scrape_comments:
                    comment_tasks.append(
                        _fetch_comments(session, post["permalink"], semaphore)
                    )

            if comment_tasks:
                results = await asyncio.gather(*comment_tasks, return_exceptions=True)
                for result in results:
                    if isinstance(result, list):
                        all_comments.extend(result)

            # Reddit serves the same page again when it ignores or exhausts
            # the `after` cursor; a repeated cursor means no forward progress,
            # so stop rather than refetch forever. Pages that are merely
            # already-scraped still advance the cursor (backfill).
            next_after = entries[-1]["id"]
            if next_after == after:
                break
            after = next_after
            await asyncio.sleep(PAGE_DELAY_SECONDS)

        if media_tasks:
            await asyncio.gather(*media_tasks, return_exceptions=True)

    _append_csv(all_posts, posts_file)
    _append_csv(all_comments, comments_file)

    return {
        "posts": len(all_posts),
        "comments": len(all_comments),
        "duration": time.time() - start_time,
        "scraped_posts": all_posts,
        "total_in_db": len(seen_permalinks),
        "data_location": base_dir,
    }


def parse_reddit_url(url: str) -> str | None:
    """Extract permalink from Reddit URL."""
    patterns = [
        r"reddit\.com(/r/[^/]+/comments/[^/]+)",  # Full URL
        r"^(/r/[^/]+/comments/[^/]+)",  # Permalink
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return "/".join(match.group(1).split("/")[:5])  # /r/sub/comments/id
    return None


async def fetch_post_async(
    url: str,
    scrape_comments: bool = True,
    download_media: bool = False,
    data_dir: str = "data",
) -> dict:
    """
    Fetch a specific post by URL via its RSS feed.

    Returns dict with post data and flat comments (no scores/threading).
    """
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    permalink = parse_reddit_url(url)
    if not permalink:
        return {"success": False, "error": "Invalid Reddit URL"}

    async with aiohttp.ClientSession(headers={"User-Agent": USER_AGENT}) as session:
        entries = await fetch_feed(session, f"{permalink}.rss?limit=100")
        if not entries:
            return {"success": False, "error": "Failed to fetch post"}

        post_entry = next((e for e in entries if e["id"].startswith("t3_")), None)
        if not post_entry:
            return {"success": False, "error": "Post not found in feed"}

        post, images = entry_to_post(post_entry)

        media_paths = []
        if download_media and images:
            subreddit = permalink.split("/")[2]
            images_dir = f"{target_dir(data_dir, subreddit, False)}/media/images"
            os.makedirs(images_dir, exist_ok=True)
            tasks, media_paths = _image_download_tasks(
                session, images, post["id"], images_dir, semaphore
            )
            await asyncio.gather(*tasks, return_exceptions=True)

        comments = []
        if scrape_comments:
            comments = [
                entry_to_comment(e, permalink)
                for e in entries
                if e["id"].startswith("t1_")
            ]

        result = {
            "success": True,
            "post": post,
            "comments": comments,
            "comment_count": len(comments),
        }
        if download_media and media_paths:
            result["media_paths"] = media_paths

        return result
