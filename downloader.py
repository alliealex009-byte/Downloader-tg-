import asyncio
import itertools
import json
import re
import shutil
import time
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
import yt_dlp

from config import (
    DOWNLOAD_DIR,
    FACEBOOK_MAX_SECONDS,
    PROXY_LIST,
    YOUTUBE_SHORTS_MAX_SECONDS,
)

PLATFORM_PATTERNS = {
    "instagram": re.compile(
        r"https?://(?:www\.|m\.)?instagram\.com/(?:reel|reels|p|tv)/[A-Za-z0-9_-]+",
        re.IGNORECASE,
    ),
    # YouTube SHORTS ONLY (explicitly blocks watch?v= and regular long videos)
    "youtube": re.compile(
        r"https?://(?:www\.|m\.)?youtube\.com/shorts/[A-Za-z0-9_-]{6,}",
        re.IGNORECASE,
    ),
    "facebook": re.compile(
        r"https?://(?:(?:www\.|m\.|web\.)?facebook\.com/(?:reel|reels|watch|share/[rv]|[^/\s]+/videos)/[^\s]+|fb\.watch/[A-Za-z0-9_-]+)",
        re.IGNORECASE,
    ),
    "pinterest": re.compile(
        r"https?://(?:(?:www\.|[a-z]{2}\.)?pinterest\.[a-z.]+/pin/[A-Za-z0-9_-]+|pin\.it/[A-Za-z0-9]+)",
        re.IGNORECASE,
    ),
    "snapchat": re.compile(
        r"https?://(?:www\.|t\.)?snapchat\.com/(?:spotlight|o|p|t)/[A-Za-z0-9_/-]+",
        re.IGNORECASE,
    ),
}

REGULAR_YOUTUBE_RE = re.compile(
    r"https?://(?:(?:www\.|m\.)?youtube\.com/(?:watch|live|playlist)|youtu\.be/)",
    re.IGNORECASE,
)

ANY_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

_proxy_cycle = itertools.cycle(PROXY_LIST) if PROXY_LIST else None

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)


class DownloadError(Exception):
    """Generic download failure."""


class FileTooLargeError(DownloadError):
    """Raised when the video exceeds the configured MB cap (max 45 MB)."""


class DurationLimitError(DownloadError):
    """Raised when a video exceeds platform duration rules."""


class UnsupportedOrPrivateError(DownloadError):
    """Raised when the post is private, photo-only, or unsupported."""


@dataclass
class DownloadResult:
    file_path: Path
    job_dir: Path
    title: str
    duration: Optional[int]
    width: Optional[int]
    height: Optional[int]
    filesize: int
    platform: str


def extract_url(text: str) -> Optional[str]:
    match = ANY_URL_RE.search(text or "")
    return match.group(0).rstrip(").,!?") if match else None


def is_regular_youtube_url(url: str) -> bool:
    return bool(REGULAR_YOUTUBE_RE.search(url)) and not bool(PLATFORM_PATTERNS["youtube"].search(url))


def detect_platform(url: str) -> Optional[str]:
    for platform, pattern in PLATFORM_PATTERNS.items():
        if pattern.search(url):
            return platform
    return None


def validate_platform_url(url: str, expected_platform: str) -> bool:
    pattern = PLATFORM_PATTERNS.get(expected_platform)
    return bool(pattern and pattern.search(url))


def _next_proxy() -> Optional[str]:
    if _proxy_cycle is None:
        return None
    return next(_proxy_cycle)


def _try_instagram_embed_mp4(url: str, job_dir: Path, max_bytes: int, proxy: Optional[str]) -> Optional[DownloadResult]:
    """Cookie-free Instagram embed fallback when yt-dlp hits rate walls."""
    m = re.search(r"instagram\.com/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", url, re.IGNORECASE)
    if not m:
        return None
    shortcode = m.group(1)
    embed_url = f"https://www.instagram.com/p/{shortcode}/embed/captioned/"

    handlers = []
    if proxy and proxy.startswith(("http://", "https://")):
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(embed_url, headers={"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"})

    try:
        with opener.open(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return None

    vid_match = re.search(r'"video_url"\s*:\s*"([^"]+)"', html)
    if not vid_match:
        return None

    try:
        video_url = json.loads(f'"{vid_match.group(1)}"')
    except Exception:
        video_url = vid_match.group(1).replace("\\u0026", "&").replace("\\/", "/")

    out_path = job_dir / "video.mp4"
    dl_req = urllib.request.Request(video_url, headers={"User-Agent": DEFAULT_UA})
    total = 0
    try:
        with urllib.request.urlopen(dl_req, timeout=30) as r, out_path.open("wb") as f:
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    out_path.unlink(missing_ok=True)
                    raise FileTooLargeError(f"Video exceeds the {max_bytes // (1024 * 1024)} MB limit.")
                f.write(chunk)
    except FileTooLargeError:
        raise
    except Exception:
        out_path.unlink(missing_ok=True)
        return None

    if total < 1024:
        out_path.unlink(missing_ok=True)
        return None

    return DownloadResult(
        file_path=out_path,
        job_dir=job_dir,
        title="Instagram video",
        duration=None,
        width=None,
        height=None,
        filesize=total,
        platform="instagram",
    )


def _build_ydl_opts(job_dir: Path, max_mb: int, proxy: Optional[str]) -> dict:
    max_bytes = max_mb * 1024 * 1024
    fmt = (
        f"bv*[vcodec^=avc1][filesize<={max_mb}M]+ba[acodec^=mp4a]/"
        f"bv*[filesize<={max_mb}M]+ba/"
        f"b[filesize<={max_mb}M]/"
        f"bv*[filesize_approx<={max_mb}M]+ba/"
        f"b[ext=mp4]/bv*+ba/b"
    )
    opts = {
        "format": fmt,
        "outtmpl": str(job_dir / "video.%(ext)s"),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "cachedir": False,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": max_bytes,
        "socket_timeout": 20,
        "retries": 2,
        "fragment_retries": 2,
        "concurrent_fragment_downloads": 3,
        "geo_bypass": True,
        "http_headers": {"User-Agent": DEFAULT_UA},
    }
    if proxy:
        opts["proxy"] = proxy
    return opts


def _sync_download(url: str, platform: str, max_mb: int) -> DownloadResult:
    max_mb = min(max_mb, 45)
    max_bytes = max_mb * 1024 * 1024

    if platform == "youtube" and not PLATFORM_PATTERNS["youtube"].search(url):
        raise UnsupportedOrPrivateError("Only YouTube Shorts (/shorts/) links are supported—long videos are disabled.")

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    job_dir = DOWNLOAD_DIR / f"job_{uuid.uuid4().hex[:12]}"
    job_dir.mkdir(parents=True, exist_ok=True)

    proxy = _next_proxy()
    ydl_opts = _build_ydl_opts(job_dir, max_mb, proxy)

    try:
        if platform in ("youtube", "facebook"):
            with yt_dlp.YoutubeDL({**ydl_opts, "skip_download": True}) as probe_ydl:
                meta = probe_ydl.extract_info(url, download=False)
                if not meta:
                    raise UnsupportedOrPrivateError("Could not read video info. Make sure the post is public.")
                if "entries" in meta and meta["entries"]:
                    meta = meta["entries"][0]

                if meta.get("is_live"):
                    raise DurationLimitError("Live streams are not supported.")

                duration = meta.get("duration")
                if platform == "youtube" and duration and duration > YOUTUBE_SHORTS_MAX_SECONDS:
                    raise DurationLimitError(
                        f"Only YouTube Shorts (≤ {YOUTUBE_SHORTS_MAX_SECONDS // 60} min) are supported."
                    )
                if platform == "facebook" and duration and duration > FACEBOOK_MAX_SECONDS:
                    mins = int(duration // 60)
                    secs = int(duration % 60)
                    raise DurationLimitError(
                        f"Facebook video is {mins}m {secs}s — only videos up to 5 minutes are allowed."
                    )

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if not info:
                    raise UnsupportedOrPrivateError("Could not extract video from this link.")
                if "entries" in info and info["entries"]:
                    info = info["entries"][0]
        except yt_dlp.utils.DownloadError:
            if platform == "instagram":
                fallback = _try_instagram_embed_mp4(url, job_dir, max_bytes, proxy)
                if fallback is not None:
                    return fallback
            raise

        candidates = sorted(
            (p for p in job_dir.iterdir() if p.is_file() and not p.name.endswith(".part")),
            key=lambda p: p.stat().st_size,
            reverse=True,
        )
        if not candidates:
            raise UnsupportedOrPrivateError("No downloadable video found (post may be photo-only or private).")

        video_path = candidates[0]
        size = video_path.stat().st_size
        if size > max_bytes:
            raise FileTooLargeError(
                f"Video is {size / (1024 * 1024):.1f} MB, which exceeds the {max_mb} MB limit."
            )

        title = (info.get("title") or f"{platform.title()} video").strip()
        if len(title) > 120:
            title = title[:117] + "..."

        return DownloadResult(
            file_path=video_path,
            job_dir=job_dir,
            title=title,
            duration=int(info["duration"]) if info.get("duration") else None,
            width=int(info["width"]) if info.get("width") else None,
            height=int(info["height"]) if info.get("height") else None,
            filesize=size,
            platform=platform,
        )

    except yt_dlp.utils.DownloadError as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        msg = str(exc).lower()
        if "larger than max-filesize" in msg or "file is larger" in msg:
            raise FileTooLargeError(f"This video exceeds the {max_mb} MB size limit.") from exc
        if any(k in msg for k in ("login", "private", "403", "404", "not available", "unsupported", "rate-limit")):
            raise UnsupportedOrPrivateError(
                "Only public video posts work, or the platform temporarily rate-limited this request."
            ) from exc
        raise DownloadError("Failed to download this video. Please check the link and try again.") from exc
    except DownloadError:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise DownloadError(f"Unexpected download error: {exc}") from exc


async def download_video(url: str, platform: str, max_mb: int = 45) -> DownloadResult:
    return await asyncio.to_thread(_sync_download, url, platform, max_mb)


def cleanup_job_dir(job_dir: Path) -> None:
    shutil.rmtree(job_dir, ignore_errors=True)


def sweep_orphaned_files(max_age_seconds: int = 600) -> int:
    if not DOWNLOAD_DIR.exists():
        return 0
    now = time.time()
    removed = 0
    for item in DOWNLOAD_DIR.iterdir():
        try:
            if max_age_seconds == 0 or (now - item.stat().st_mtime) > max_age_seconds:
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed
