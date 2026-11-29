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


def _make_ydl_opts(client: str = "default") -> dict:
    """Build yt-dlp options for a given client strategy."""
    base = {
        "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio",
        "quiet": True,
        "no_warnings": True,
        "no_check_certificates": True,
        "skip_download": True,
    }

    if client == "android":
        # The Android Music client usually works without cookies.
        base["extractor_args"] = {
            "youtube": {
                "player_client": ["android_music"],
            }
        }
    elif client == "ios":
        base["extractor_args"] = {
            "youtube": {
                "player_client": ["ios"],
            }
        }
    elif client == "tv":
        base["extractor_args"] = {
            "youtube": {
                "player_client": ["tv"],
            }
        }
    elif client == "android_vr":
        base["extractor_args"] = {
            "youtube": {
                "player_client": ["android_vr"],
            }
        }
    elif client == "mweb":
        base["extractor_args"] = {
            "youtube": {
                "player_client": ["mweb"],
            }
        }
    elif client == "mediaconnect":
        base["extractor_args"] = {
            "youtube": {
                "player_client": ["mediaconnect"],
            }
        }
    # "default" uses yt-dlp's default client selection.
    return base


# Clients to try in priority order.
_CLIENT_CHAIN = [
    "android",
    "ios",
    "tv",
    "mweb",
    "mediaconnect",
    "android_vr",
    "default",
]


def audio_stream_view(request, video_id: str):
    """GET /api/audio/<video_id>/  → streams the audio bytes."""
    if not _VIDEO_ID_RE.match(video_id):
        return JsonResponse({"error": "Invalid video ID."}, status=400)

    # Try multiple client strategies — YouTube blocks different clients at
    # different times. Stop as soon as one works.
    info = None
    last_error = None
    for client in _CLIENT_CHAIN:
        try:
            logger.info("Trying yt-dlp client=%s for %s", client, video_id)
            info = _resolve(video_id, client)
            if info and info.get("url"):
                logger.info(
                    "Resolved via client=%s for %s", client, video_id
                )
                break
            info = None
        except Exception as exc:
            logger.warning(
                "yt-dlp client=%s failed for %s: %s", client, video_id, exc
            )
            last_error = exc

    if info is None or not info.get("url"):
        msg = f"Could not resolve audio: {last_error}" if last_error else (
            "No audio URL found."
        )
        return JsonResponse({"error": msg}, status=502)

    audio_url = info["url"]

    # Collect all HTTP headers yt-dlp says we should use.
    headers = info.get("http_headers") or {}
    if "User-Agent" not in headers:
        headers["User-Agent"] = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )

    # Stream from YouTube CDN → client.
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

    # Forward content-length so the player knows the total size.
    cl = upstream.headers.get("Content-Length")
    if cl:
        response["Content-Length"] = cl

    # Allow range requests for seeking.
    response["Accept-Ranges"] = "bytes"

    return response


def _resolve(video_id: str, client: str = "default") -> dict:
    """Use yt-dlp to extract the best audio stream info."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    opts = _make_ydl_opts(client)
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)
