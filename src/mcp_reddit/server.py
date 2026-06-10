"""
Reddit MCP Server - Scrape Reddit without API keys

Backed by Reddit's public Atom/RSS feeds since Reddit shut down
unauthenticated .json access in May 2026. RSS exposes titles, authors,
timestamps, selftext, and image previews - but not scores, upvote
ratios, comment counts, or comment threading, so the data model only
carries what the feeds provide.

Originally based on reddit-universal-scraper by @ksanjeev284
https://github.com/ksanjeev284/reddit-universal-scraper
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any
from datetime import datetime

import pandas as pd
from mcp.server import Server
from mcp.types import Tool, TextContent, ToolAnnotations

from .scraper import fetch_post_async, scrape_async, target_dir

# Data directory - defaults to ~/.mcp-reddit/data
DATA_DIR = os.environ.get(
    "MCP_REDDIT_DATA_DIR", os.path.expanduser("~/.mcp-reddit/data")
)

# Initialize MCP server
app = Server("mcp-reddit")

# Reddit shut down unauthenticated .json access in May 2026; the RSS
# feeds this server uses don't expose vote/score data.
NO_SCORES_NOTE = "Note: Reddit's RSS feeds don't expose scores or vote counts."

# Tools removed from the API; calls get a machine-readable tombstone
REMOVED_TOOLS = {
    "get_top_posts": {
        "success": False,
        "error": (
            "get_top_posts was removed in v0.4.0: Reddit shut down "
            "unauthenticated .json access in May 2026, and the RSS feeds "
            "this server now uses expose no scores to rank by."
        ),
        "removed_in": "0.4.0",
        "alternatives": ["get_posts", "search_reddit"],
    },
}


def df_records(df) -> list[dict]:
    """Convert a DataFrame to records with NaN replaced by None (JSON-safe)."""
    return df.astype(object).where(pd.notna(df), None).to_dict("records")


@app.list_tools()
async def list_tools() -> list[Tool]:
    """List available Reddit scraping tools."""
    return [
        Tool(
            name="scrape_subreddit",
            description=f"Scrape posts from a subreddit via Reddit's public RSS feeds. Returns titles, authors, timestamps, selftext, comments, and media preview URLs. {NO_SCORES_NOTE}",
            inputSchema={
                "type": "object",
                "properties": {
                    "subreddit": {
                        "type": "string",
                        "description": "Name of the subreddit to scrape (without r/)",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of posts to scrape (default: 100)",
                        "default": 100,
                    },
                    "download_media": {
                        "type": "boolean",
                        "description": "Whether to download preview images (default: false; videos unavailable via RSS)",
                        "default": False,
                    },
                    "scrape_comments": {
                        "type": "boolean",
                        "description": "Whether to scrape comments (default: true; flat, up to 100 per post)",
                        "default": True,
                    },
                },
                "required": ["subreddit"],
            },
            annotations=ToolAnnotations(
                title="Scrape Subreddit",
                readOnlyHint=False,
                destructiveHint=False,
            ),
        ),
        Tool(
            name="scrape_user",
            description=f"Scrape posts from a Reddit user's profile via public RSS feeds. Returns their post history with metadata. {NO_SCORES_NOTE}",
            inputSchema={
                "type": "object",
                "properties": {
                    "username": {
                        "type": "string",
                        "description": "Reddit username to scrape (without u/)",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of posts to scrape (default: 50)",
                        "default": 50,
                    },
                    "download_media": {
                        "type": "boolean",
                        "description": "Whether to download preview images (default: false; videos unavailable via RSS)",
                        "default": False,
                    },
                    "scrape_comments": {
                        "type": "boolean",
                        "description": "Whether to scrape comments (default: false)",
                        "default": False,
                    },
                },
                "required": ["username"],
            },
            annotations=ToolAnnotations(
                title="Scrape User",
                readOnlyHint=False,
                destructiveHint=False,
            ),
        ),
        Tool(
            name="get_posts",
            description="Retrieve scraped posts from local database with optional filters. Use this to access previously scraped data.",
            inputSchema={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Subreddit or username to get posts from",
                    },
                    "is_user": {
                        "type": "boolean",
                        "description": "Whether target is a username (default: false)",
                        "default": False,
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of posts to return (default: 50)",
                        "default": 50,
                    },
                    "post_type": {
                        "type": "string",
                        "description": "Filter by post type: text, image, video, gallery, link",
                        "enum": ["text", "image", "video", "gallery", "link"],
                    },
                    "search_query": {
                        "type": "string",
                        "description": "Search for posts containing this text in title or body",
                    },
                },
                "required": ["target"],
            },
            annotations=ToolAnnotations(
                title="Get Posts",
                readOnlyHint=True,
                destructiveHint=False,
            ),
        ),
        Tool(
            name="get_comments",
            description=f"Retrieve comments from scraped posts. {NO_SCORES_NOTE}",
            inputSchema={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Subreddit or username to get comments from",
                    },
                    "is_user": {
                        "type": "boolean",
                        "description": "Whether target is a username (default: false)",
                        "default": False,
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of comments to return (default: 100)",
                        "default": 100,
                    },
                    "search_query": {
                        "type": "string",
                        "description": "Search for comments containing this text",
                    },
                },
                "required": ["target"],
            },
            annotations=ToolAnnotations(
                title="Get Comments",
                readOnlyHint=True,
                destructiveHint=False,
            ),
        ),
        Tool(
            name="search_reddit",
            description="Search across all scraped Reddit data for posts or comments matching a query. Useful for finding specific topics or trends.",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query to find in posts and comments",
                    },
                    "search_in": {
                        "type": "string",
                        "description": "What to search: posts, comments, or both (default: both)",
                        "enum": ["posts", "comments", "both"],
                        "default": "both",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of results (default: 50)",
                        "default": 50,
                    },
                },
                "required": ["query"],
            },
            annotations=ToolAnnotations(
                title="Search Reddit",
                readOnlyHint=True,
                destructiveHint=False,
            ),
        ),
        Tool(
            name="list_scraped_sources",
            description="List all subreddits and users that have been scraped. Shows available data sources.",
            inputSchema={"type": "object", "properties": {}},
            annotations=ToolAnnotations(
                title="List Scraped Sources",
                readOnlyHint=True,
                destructiveHint=False,
            ),
        ),
        Tool(
            name="scrape_post",
            description="Fetch a specific Reddit post by URL. Returns the post data and up to 100 comments (flat, no scores).",
            inputSchema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Reddit post URL (e.g., https://reddit.com/r/sub/comments/id/title)",
                    },
                    "scrape_comments": {
                        "type": "boolean",
                        "description": "Whether to fetch comments (default: true)",
                        "default": True,
                    },
                    "download_media": {
                        "type": "boolean",
                        "description": "Whether to download preview images (default: false; videos unavailable via RSS)",
                        "default": False,
                    },
                },
                "required": ["url"],
            },
            annotations=ToolAnnotations(
                title="Scrape Post",
                readOnlyHint=False,
                destructiveHint=False,
            ),
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: Any) -> list[TextContent]:
    """Handle tool execution."""
    try:
        if name in REMOVED_TOOLS:
            result = REMOVED_TOOLS[name]

        elif name == "scrape_subreddit":
            result = await scrape_target(
                arguments["subreddit"],
                False,
                arguments.get("limit", 100),
                arguments.get("download_media", False),
                arguments.get("scrape_comments", True),
            )

        elif name == "scrape_user":
            result = await scrape_target(
                arguments["username"],
                True,
                arguments.get("limit", 50),
                arguments.get("download_media", False),
                arguments.get("scrape_comments", False),
            )

        elif name == "get_posts":
            result = await get_posts(
                arguments["target"],
                arguments.get("is_user", False),
                arguments.get("limit", 50),
                arguments.get("post_type"),
                arguments.get("search_query"),
            )

        elif name == "get_comments":
            result = await get_comments(
                arguments["target"],
                arguments.get("is_user", False),
                arguments.get("limit", 100),
                arguments.get("search_query"),
            )

        elif name == "search_reddit":
            result = await search_reddit(
                arguments["query"],
                arguments.get("search_in", "both"),
                arguments.get("limit", 50),
            )

        elif name == "list_scraped_sources":
            result = await list_scraped_sources()

        elif name == "scrape_post":
            result = await scrape_post(
                arguments["url"],
                arguments.get("scrape_comments", True),
                arguments.get("download_media", False),
            )

        else:
            return [TextContent(type="text", text=f"Unknown tool: {name}")]

        return [TextContent(type="text", text=json.dumps(result, indent=2))]

    except Exception as e:
        return [TextContent(type="text", text=f"Error: {str(e)}")]


# Tool implementation functions


async def scrape_target(
    target: str, is_user: bool, limit: int, download_media: bool, scrape_comments: bool
) -> dict:
    """Scrape a subreddit or user and summarize the result."""
    try:
        result = await scrape_async(
            target, limit, is_user, download_media, scrape_comments, DATA_DIR
        )
        return {
            "success": True,
            ("username" if is_user else "subreddit"): target,
            "posts_scraped": result["posts"],
            "comments_scraped": result["comments"],
            "duration_seconds": result["duration"],
            "recent_posts": result["scraped_posts"][:10],
            "total_posts_in_db": result["total_in_db"],
            "data_location": result["data_location"],
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


async def get_posts(
    target: str,
    is_user: bool,
    limit: int,
    post_type: str | None,
    search_query: str | None,
) -> dict:
    """Get posts from local database."""
    try:
        prefix = "u" if is_user else "r"
        posts_file = f"{target_dir(DATA_DIR, target, is_user)}/posts.csv"

        if not os.path.exists(posts_file):
            return {
                "success": False,
                "error": f"No data found for {prefix}/{target}. Run scrape_subreddit or scrape_user first.",
            }

        df = pd.read_csv(posts_file)

        if post_type:
            df = df[df["post_type"] == post_type]

        if search_query:
            mask = df["title"].str.contains(search_query, case=False, na=False) | df[
                "selftext"
            ].fillna("").str.contains(search_query, case=False, na=False)
            df = df[mask]

        # Newest first - appends put the latest scrape at the end of the file
        df = df.sort_values("created_utc", ascending=False, na_position="last")
        results = df_records(df.head(limit))

        return {
            "success": True,
            "target": f"{prefix}/{target}",
            "total_matching": len(df),
            "returned": len(results),
            "posts": results,
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


async def get_comments(
    target: str, is_user: bool, limit: int, search_query: str | None
) -> dict:
    """Get comments from local database."""
    try:
        prefix = "u" if is_user else "r"
        comments_file = f"{target_dir(DATA_DIR, target, is_user)}/comments.csv"

        if not os.path.exists(comments_file):
            return {
                "success": False,
                "error": f"No comments found for {prefix}/{target}. Make sure scrape_comments was enabled.",
            }

        df = pd.read_csv(comments_file)

        if search_query:
            df = df[df["body"].str.contains(search_query, case=False, na=False)]

        # Newest first - appends put the latest scrape at the end of the file
        df = df.sort_values("created_utc", ascending=False, na_position="last")
        results = df_records(df.head(limit))

        return {
            "success": True,
            "target": f"{prefix}/{target}",
            "total_matching": len(df),
            "returned": len(results),
            "comments": results,
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


async def search_reddit(query: str, search_in: str, limit: int) -> dict:
    """Search across all scraped data."""
    try:
        results: dict[str, list[Any]] = {"posts": [], "comments": []}
        data_dir = Path(DATA_DIR)

        if not data_dir.exists():
            return {
                "success": False,
                "error": "No scraped data found. Run scrape_subreddit or scrape_user first.",
            }

        if search_in in ["posts", "both"]:
            for posts_file in data_dir.glob("*/posts.csv"):
                try:
                    df = pd.read_csv(posts_file)
                    mask = df["title"].str.contains(query, case=False, na=False) | df[
                        "selftext"
                    ].fillna("").str.contains(query, case=False, na=False)
                    matches = df_records(df[mask])

                    source = posts_file.parent.name
                    for match in matches:
                        match["source"] = source
                        results["posts"].append(match)
                except Exception:
                    continue

        if search_in in ["comments", "both"]:
            for comments_file in data_dir.glob("*/comments.csv"):
                try:
                    df = pd.read_csv(comments_file)
                    mask = df["body"].str.contains(query, case=False, na=False)
                    matches = df_records(df[mask])

                    source = comments_file.parent.name
                    for match in matches:
                        match["source"] = source
                        results["comments"].append(match)
                except Exception:
                    continue

        # Newest first - RSS data has no scores to rank by
        for key in ("posts", "comments"):
            if results[key]:
                results[key] = sorted(
                    results[key],
                    key=lambda x: x.get("created_utc") or "",
                    reverse=True,
                )[:limit]

        return {
            "success": True,
            "query": query,
            "posts_found": len(results["posts"]),
            "comments_found": len(results["comments"]),
            "results": results,
        }

    except Exception as e:
        return {"success": False, "error": str(e)}



async def list_scraped_sources() -> dict:
    """List all scraped sources."""
    try:
        data_dir = Path(DATA_DIR)

        if not data_dir.exists():
            return {
                "success": True,
                "subreddits": [],
                "users": [],
                "message": "No data scraped yet",
            }

        sources = {"r_": [], "u_": []}

        for dir in sorted(data_dir.iterdir()):
            prefix = dir.name[:2]
            posts_file = dir / "posts.csv"
            if not dir.is_dir() or prefix not in sources or not posts_file.exists():
                continue
            df = pd.read_csv(posts_file)
            sources[prefix].append(
                {
                    "name": dir.name[2:],
                    "posts": len(df),
                    "last_updated": datetime.fromtimestamp(
                        posts_file.stat().st_mtime
                    ).isoformat(),
                }
            )

        return {
            "success": True,
            "subreddits": sources["r_"],
            "users": sources["u_"],
            "total_sources": len(sources["r_"]) + len(sources["u_"]),
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


async def scrape_post(url: str, scrape_comments: bool, download_media: bool) -> dict:
    """Fetch a specific post by URL."""
    try:
        return await fetch_post_async(url, scrape_comments, download_media, DATA_DIR)
    except Exception as e:
        return {"success": False, "error": str(e)}


async def run_stdio_server():
    """Run the MCP server with stdio transport."""
    import mcp.server.stdio

    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


def run_http_server(host: str, port: int):
    """Run the MCP server with HTTP/SSE transport."""
    from mcp.server.sse import SseServerTransport
    from starlette.applications import Starlette
    from starlette.routing import Route, Mount
    from starlette.responses import JSONResponse
    import uvicorn

    sse = SseServerTransport("/messages/")

    async def handle_sse(request):
        async with sse.connect_sse(
            request.scope, request.receive, request._send
        ) as streams:
            await app.run(
                streams[0], streams[1], app.create_initialization_options()
            )

    async def health(request):
        return JSONResponse({"status": "ok", "server": "mcp-reddit"})

    starlette_app = Starlette(
        debug=False,
        routes=[
            Route("/health", health),
            Route("/sse", handle_sse),
            Mount("/messages/", app=sse.handle_post_message),
        ],
    )

    uvicorn.run(starlette_app, host=host, port=port)


def main():
    """Entry point."""
    parser = argparse.ArgumentParser(description="MCP Reddit Server")
    parser.add_argument(
        "--http",
        action="store_true",
        help="Run in HTTP/SSE mode instead of stdio",
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="Host to bind to (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Port to listen on (default: 8000, or PORT env var)",
    )
    args = parser.parse_args()

    if args.http:
        port = args.port or int(os.environ.get("PORT", 8000))
        print(f"Starting MCP Reddit server in HTTP mode on {args.host}:{port}")
        run_http_server(args.host, port)
    else:
        asyncio.run(run_stdio_server())


if __name__ == "__main__":
    main()
