"""Audio proxy: streams YouTube audio through the server using yt-dlp.

The Flutter client can't fetch YouTube audio directly — the CDN blocks
requests from mobile IPs. This endpoint resolves the best audio stream
with yt-dlp and proxies it, so the client only talks to our server.
"""
import logging
import re

import yt_dlp
from django.http import JsonResponse, StreamingHttpResponse

logger = logging.getLogger(__name__)

# Matches a standard YouTube video ID: 11 URL-safe characters.
_VIDEO_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{11}$")

# Shared yt-dlp options.
_YDL_OPTS = {
    "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio",
    "quiet": True,
    "no_warnings": True,
    "no_check_certificates": True,
    # Don't download — just extract info.
    "skip_download": True,
    # Avoid geo-restrictions by not sending cookies.
    "nocheckcertificate": True,
}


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

    # Stream from YouTube CDN → client, using requests (yt-dlp already
    # validated the URL, and the server IP is not blocked).
    import requests as http_requests

    try:
        upstream = http_requests.get(
            audio_url,
            stream=True,
            timeout=30,
            headers={
                "User-Agent": info.get("http_headers", {}).get(
                    "User-Agent",
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36",
                ),
            },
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

    # Forward content-length so the player knows the total size.
    cl = upstream.headers.get("Content-Length")
    if cl:
        response["Content-Length"] = cl

    # Allow range requests for seeking.
    response["Accept-Ranges"] = "bytes"

    return response


def _resolve(video_id: str) -> dict:
    """Use yt-dlp to extract the best audio stream info."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    with yt_dlp.YoutubeDL(_YDL_OPTS) as ydl:
        return ydl.extract_info(url, download=False)
