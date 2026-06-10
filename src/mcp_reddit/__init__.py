"""
MCP Reddit - Scrape Reddit without API keys, via public RSS/Atom feeds
Based on reddit-universal-scraper by @ksanjeev284
https://github.com/ksanjeev284/reddit-universal-scraper
"""

from .server import main
from .scraper import scrape_async, fetch_post_async

__version__ = "0.4.0"
__all__ = ["main", "scrape_async", "fetch_post_async"]
