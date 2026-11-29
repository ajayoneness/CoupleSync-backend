"""Audio proxy: streams YouTube audio through the server using yt-dlp.

Requires a YouTube cookies file at /var/www/CoupleSync/cookies.txt
(exported from a logged-in browser using a "Get cookies.txt" extension).
Without cookies, YouTube blocks all stream downloads with 403.
"""
import logging
import os
import re

import yt_dlp
from django.http import JsonResponse, StreamingHttpResponse

logger = logging.getLogger(__name__)

_VIDEO_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{11}$")

# Path to YouTube cookies (Netscape format).
_COOKIES_PATH = os.environ.get(
    "YT_COOKIES_PATH",
    "/var/www/CoupleSync/cookies.txt",
)


def _make_opts() -> dict:
    opts = {
        "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/18",
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
    }
    if os.path.isfile(_COOKIES_PATH):
        opts["cookiefile"] = _COOKIES_PATH
        logger.info("Using cookies from %s", _COOKIES_PATH)
    else:
        logger.warning("No cookies file at %s — YouTube will likely 403", _COOKIES_PATH)
    return opts


def audio_stream_view(request, video_id: str):
    """GET /api/audio/<video_id>/  → streams the audio bytes."""
    if not _VIDEO_ID_RE.match(video_id):
        return JsonResponse({"error": "Invalid video ID."}, status=400)

    try:
        info = _resolve(video_id)
    except Exception as exc:
        logger.exception("yt-dlp resolve failed for %s", video_id)
        return JsonResponse(
            {"error": f"Could not resolve audio: {exc}"},
            status=502,
        )

    audio_url = info.get("url")
    if not audio_url:
        return JsonResponse({"error": "No audio URL found."}, status=502)

    headers = info.get("http_headers") or {}
    if "User-Agent" not in headers:
        headers["User-Agent"] = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )

    import requests as http_requests

    try:
        upstream = http_requests.get(
            audio_url,
            stream=True,
            timeout=30,
            headers=headers,
        )
        upstream.raise_for_status()
    except Exception as exc:
        logger.exception("Upstream fetch failed for %s", video_id)
        return JsonResponse(
            {"error": f"Upstream fetch failed: {exc}"},
            status=502,
        )

    content_type = upstream.headers.get("Content-Type", "audio/mp4")

    response = StreamingHttpResponse(
        upstream.iter_content(chunk_size=65536),
        content_type=content_type,
    )
    cl = upstream.headers.get("Content-Length")
    if cl:
        response["Content-Length"] = cl
    response["Accept-Ranges"] = "bytes"
    return response


def _resolve(video_id: str) -> dict:
    url = f"https://www.youtube.com/watch?v={video_id}"
    opts = _make_opts()
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)
