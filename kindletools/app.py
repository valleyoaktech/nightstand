"""FastAPI app: drag-and-drop a PDF or paste a URL, watch the log, download the EPUB."""
from __future__ import annotations
import asyncio
import json
import os
import tempfile
import traceback
import uuid
from pathlib import Path
from fastapi import FastAPI, UploadFile, Form, File
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .pipeline import run

app = FastAPI(title="Kindle Tools")
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

jobs: dict[str, dict] = {}


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (STATIC_DIR / "index.html").read_text()


@app.get("/config")
def get_config():
    """Server-side config the frontend needs to render accurately."""
    return {"force_marker_locked": bool(os.environ.get("USE_MARKER"))}


@app.post("/convert")
async def convert(
    url: str | None = Form(default=None),
    file: UploadFile | None = File(default=None),
    send_email: bool = Form(default=True),
    force_marker: bool = Form(default=False),
):
    if not url and (not file or not file.filename):
        return JSONResponse(
            {"error": "provide either url or file"}, status_code=400
        )

    job_id = uuid.uuid4().hex[:12]
    jobs[job_id] = {"status": "running", "logs": [], "result": None, "error": None}

    workdir = Path(tempfile.mkdtemp(prefix=f"kindletools_{job_id}_"))
    pdf_path: Path | None = None
    filename: str | None = None
    if file and file.filename:
        filename = file.filename
        pdf_path = workdir / filename
        pdf_path.write_bytes(await file.read())

    cleaned_url = url.strip() if url else None

    async def worker() -> None:
        def log(msg: str) -> None:
            jobs[job_id]["logs"].append(msg)

        try:
            result = await asyncio.to_thread(
                run,
                url=cleaned_url,
                pdf_path=pdf_path,
                filename=filename,
                workdir=workdir,
                send_email=send_email,
                force_marker=force_marker,
                on_progress=log,
            )
            jobs[job_id]["result"] = {
                "epub_path": str(result.epub_path),
                "epub_name": result.epub_path.name,
                "warnings": result.warnings,
                "emailed_to": result.emailed_to,
            }
            jobs[job_id]["status"] = "done"
        except Exception as e:
            jobs[job_id]["error"] = f"{type(e).__name__}: {e}\n\n{traceback.format_exc()}"
            jobs[job_id]["status"] = "error"

    asyncio.create_task(worker())
    return {"job_id": job_id}


@app.get("/jobs/{job_id}")
def job_status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        return JSONResponse({"error": "job not found"}, status_code=404)
    return job


@app.get("/jobs/{job_id}/stream")
async def stream_job(job_id: str):
    async def events():
        seen = 0
        while True:
            job = jobs.get(job_id)
            if not job:
                yield f"data: {json.dumps({'error': 'job not found'})}\n\n"
                return
            for msg in job["logs"][seen:]:
                yield f"data: {json.dumps({'log': msg})}\n\n"
            seen = len(job["logs"])
            if job["status"] == "done":
                yield f"data: {json.dumps({'status': 'done', 'result': job['result']})}\n\n"
                return
            if job["status"] == "error":
                yield f"data: {json.dumps({'status': 'error', 'error': job['error']})}\n\n"
                return
            await asyncio.sleep(0.4)

    return StreamingResponse(events(), media_type="text/event-stream")


@app.get("/download/{job_id}")
def download(job_id: str):
    job = jobs.get(job_id)
    if not job or not job.get("result"):
        return JSONResponse({"error": "not ready"}, status_code=404)
    path = Path(job["result"]["epub_path"])
    return FileResponse(
        path,
        filename=path.name,
        media_type="application/epub+zip",
    )
