"""
Optional self-hosted FastAPI endpoint for URL DOWNLOADER BOT.
Run with: uvicorn api:app --host 0.0.0.0 --port 8080
"""
from contextlib import asynccontextmanager
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from config import API_SECRET_KEY, BOT_NAME, DEFAULT_MAX_FILESIZE_MB
from downloader import (
    DownloadError,
    DurationLimitError,
    FileTooLargeError,
    UnsupportedOrPrivateError,
    cleanup_job_dir,
    detect_platform,
    download_video,
    is_regular_youtube_url,
)
from storage import close_db, init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    yield
    await close_db()


app = FastAPI(title=f"{BOT_NAME} API", lifespan=lifespan)


class ExtractRequest(BaseModel):
    url: str
    max_mb: int = DEFAULT_MAX_FILESIZE_MB


@app.get("/health")
async def health():
    return {"status": "ok", "service": BOT_NAME}


@app.post("/download")
async def api_download(
    payload: ExtractRequest,
    background_tasks: BackgroundTasks,
    x_api_key: str = Header(default=""),
):
    if API_SECRET_KEY and x_api_key != API_SECRET_KEY:
        raise HTTPException(status_code=401, detail="Invalid API key")

    if is_regular_youtube_url(payload.url):
        raise HTTPException(status_code=400, detail="Only YouTube Shorts are supported.")

    platform = detect_platform(payload.url)
    if not platform:
        raise HTTPException(status_code=400, detail="Unsupported platform URL.")

    try:
        result = await download_video(payload.url, platform, max_mb=min(payload.max_mb, 45))
    except (FileTooLargeError, DurationLimitError) as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except (UnsupportedOrPrivateError, DownloadError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    background_tasks.add_task(cleanup_job_dir, result.job_dir)
    return FileResponse(
        path=str(result.file_path),
        media_type="video/mp4",
        filename=f"{platform}_video.mp4",
    )
