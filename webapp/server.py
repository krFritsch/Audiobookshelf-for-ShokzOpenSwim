"""HTTP API and page. Run with: uvicorn webapp.server:app --host 0.0.0.0 --port 8000"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path
from typing import Optional

from fastapi import Body, Cookie, Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from abs_shokz.absclient import AbsClient, AbsError
from abs_shokz.ffmpeg_tools import find_ffmpeg
from abs_shokz.loudness import TARGET_CHOICES
from abs_shokz.planning import build_plan, format_duration, format_size

from .jobs import manager
from .settings import Settings

STATIC = Path(__file__).resolve().parent / "static"
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
_SECRET = secrets.token_bytes(32)

app = FastAPI(title="Audiobookshelf for Shokz OpenSwim")


# ------------------------------------------------------------------ auth

def _token() -> str:
    return hmac.new(_SECRET, APP_PASSWORD.encode(), hashlib.sha256).hexdigest()


def require_auth(session: Optional[str] = Cookie(default=None)) -> None:
    """A shared password, when one is set. No password set means no gate,
    which is only safe behind a VPN - the README says so plainly."""
    if not APP_PASSWORD:
        return
    if not session or not hmac.compare_digest(session, _token()):
        raise HTTPException(status_code=401, detail="Sign in first.")


@app.post("/api/login")
def login(response: Response, password: str = Body(..., embed=True)) -> dict:
    if not APP_PASSWORD:
        return {"ok": True, "required": False}
    if not hmac.compare_digest(password, APP_PASSWORD):
        raise HTTPException(status_code=401, detail="Wrong password.")
    response.set_cookie(
        "session", _token(), httponly=True, samesite="lax", max_age=30 * 24 * 3600
    )
    return {"ok": True, "required": True}


# --------------------------------------------------------------- helpers

def _client(settings: Settings) -> AbsClient:
    if not settings.server_url:
        raise HTTPException(status_code=400, detail="No Audiobookshelf server configured.")

    def remember(token: str, refresh: str) -> None:
        settings.token, settings.refresh_token = token, refresh
        settings.save()

    return AbsClient(
        settings.server_url,
        token=settings.token,
        refresh_token=settings.refresh_token,
        api_key=settings.api_key,
        ca_bundle=settings.ca_bundle,
        on_tokens=remember,
    )


def _ffmpeg() -> Path:
    found = find_ffmpeg()
    if not found:
        raise HTTPException(status_code=500, detail="ffmpeg is not installed in this container.")
    return found[0]


def _book_entry(book: dict) -> dict:
    media = book.get("media") or {}
    meta = media.get("metadata") or {}
    progress = book.get("userMediaProgress") or {}
    percent = progress.get("progress")
    return {
        "id": book.get("id"),
        "title": meta.get("title") or "Unknown",
        "author": meta.get("authorName") or meta.get("author") or "",
        "percent": round(percent * 100) if isinstance(percent, (int, float)) else None,
    }


def _plan_payload(plan) -> dict:
    return {
        "title": plan.title,
        "author": plan.author,
        "start_chapter_index": plan.start_chapter_index,
        "start_is_manual": plan.start_is_manual,
        "total_chapters": plan.total_chapters,
        "current_time": plan.current_time,
        "current_time_text": format_duration(plan.current_time),
        "duration": plan.duration,
        "duration_text": format_duration(plan.duration),
        "download_bytes": plan.download_bytes,
        "download_text": format_size(plan.download_bytes),
        "chapters": [
            {
                "number": c.number,
                "index": c.chapter.index,
                "title": c.chapter.title,
                "duration_text": format_duration(c.duration),
            }
            for c in plan.chapters
        ],
        "all_chapters": [
            {"index": c.index, "title": c.title, "start_text": format_duration(c.start)}
            for c in plan.all_chapters
        ],
    }


# ------------------------------------------------------------------ api

@app.get("/api/status")
def status(_: None = Depends(require_auth)) -> dict:
    settings = Settings.load()
    payload = settings.public()
    payload["auth_required"] = bool(APP_PASSWORD)
    payload["ffmpeg"] = bool(find_ffmpeg())
    payload["loudness_targets"] = list(TARGET_CHOICES)
    return payload


@app.get("/api/auth")
def auth_state() -> dict:
    return {"auth_required": bool(APP_PASSWORD)}


@app.post("/api/settings")
def save_settings(payload: dict = Body(...), _: None = Depends(require_auth)) -> dict:
    settings = Settings.load()
    if settings.configured_by_env:
        raise HTTPException(status_code=400, detail="Configured by environment variables.")
    for key in ("server_url", "api_key", "username", "ca_bundle"):
        if key in payload:
            setattr(settings, key, str(payload[key]).strip())
    password = payload.get("password")
    settings.save()
    client = _client(settings)
    try:
        if password:
            client.login(settings.username, password)
            settings.token, settings.refresh_token = client.token, client.refresh_token
            settings.api_key = ""
        user = client.me()
    except AbsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    settings.username = user.get("username") or settings.username
    settings.save()
    return settings.public()


@app.get("/api/books")
def books(q: str = Query(default=""), _: None = Depends(require_auth)) -> dict:
    client = _client(Settings.load())
    try:
        found = client.search_books(q) if q.strip() else client.items_in_progress()
    except AbsError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"books": [_book_entry(b) for b in found]}


@app.get("/api/books/{item_id}/plan")
def plan(
    item_id: str,
    hours: float = Query(default=2.0, gt=0, le=24),
    start_chapter: Optional[int] = Query(default=None),
    _: None = Depends(require_auth),
) -> dict:
    client = _client(Settings.load())
    try:
        item = client.item(item_id)
        progress = client.progress(item_id)
    except AbsError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    built = build_plan(item, progress, hours * 3600.0, start_chapter=start_chapter)
    if not built.chapters:
        raise HTTPException(status_code=400, detail="No chapters could be determined.")
    return _plan_payload(built)


@app.post("/api/jobs")
def create_job(payload: dict = Body(...), _: None = Depends(require_auth)) -> dict:
    settings = Settings.load()
    client = _client(settings)
    item_id = str(payload.get("item_id") or "")
    if not item_id:
        raise HTTPException(status_code=400, detail="No book selected.")
    try:
        item = client.item(item_id)
        progress = client.progress(item_id)
    except AbsError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    built = build_plan(
        item,
        progress,
        float(payload.get("hours", settings.hours)) * 3600.0,
        start_chapter=payload.get("start_chapter"),
    )
    if not built.chapters:
        raise HTTPException(status_code=400, detail="No chapters could be determined.")
    job = manager.start(
        client,
        built,
        {
            "ffmpeg": _ffmpeg(),
            "bitrate": int(payload.get("bitrate", settings.bitrate)),
            "mono": bool(payload.get("mono", settings.mono)),
            "normalize_loudness": bool(
                payload.get("normalize_loudness", settings.normalize_loudness)
            ),
            "loudness_target": float(
                payload.get("loudness_target", settings.loudness_target)
            ),
        },
    )
    return job.public()


@app.get("/api/jobs/{job_id}")
def job_state(job_id: str, _: None = Depends(require_auth)) -> dict:
    job = manager.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="No such job.")
    return job.public()


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, _: None = Depends(require_auth)) -> dict:
    return {"cancelled": manager.cancel(job_id)}


@app.get("/api/jobs/{job_id}/files/{name}")
def job_file(job_id: str, name: str, _: None = Depends(require_auth)) -> FileResponse:
    job = manager.get(job_id)
    if not job or not job.folder:
        raise HTTPException(status_code=404, detail="No such job.")
    # Resolve and confine: a name from the client never escapes the job folder.
    candidate = (job.folder / name).resolve()
    if candidate.parent != job.folder.resolve() or not candidate.is_file():
        raise HTTPException(status_code=404, detail="No such file.")
    return FileResponse(candidate, media_type="audio/mpeg", filename=candidate.name)


@app.get("/api/jobs/{job_id}/zip")
def job_zip(job_id: str, _: None = Depends(require_auth)) -> FileResponse:
    job = manager.get(job_id)
    if not job or job.state != "done":
        raise HTTPException(status_code=404, detail="Job is not finished.")
    archive = manager.zip_path(job)
    safe = "".join(ch for ch in job.title if ch.isalnum() or ch in " -_").strip() or "chapters"
    return FileResponse(archive, media_type="application/zip", filename=f"{safe}.zip")


@app.get("/healthz")
def healthz() -> JSONResponse:
    return JSONResponse({"ok": True, "ffmpeg": bool(find_ffmpeg())})


app.mount("/", StaticFiles(directory=str(STATIC), html=True), name="static")
