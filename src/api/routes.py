"""FastAPI service for the web team.

Set ``MOCK_MODE=true`` and every endpoint serves fixtures from ``tests/fixtures`` without calling a model, so the
UI can be built before the real pipeline is wired in. No authentication: run it on an internal network only.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from src.pipeline import STAGES, PipelineError
from src.schemas import ReviewFlag, SpecDraft

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
MOCK_STAGE_SECONDS = 0.6
MAX_UPLOAD_BYTES = 50 * 2**20
SSE_POLL_SECONDS = 0.2
Status = Literal["queued", "running", "done", "failed"]


class JobCreate(BaseModel):
    fhx_file: str
    instances_file: str | None = None
    module_class: str


class JobCreated(BaseModel):
    job_id: str
    status: Status


class JobStatus(BaseModel):
    job_id: str
    status: Status
    stage: str | None
    progress: float
    started_at: str
    error: str | None = None
    details: list[str] = []
    summary: dict | None = None
    detail: str | None = None
    elapsed_s: float = 0.0
    stages: list[str] = STAGES


@dataclass
class Job:
    id: str
    module_class: str
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    started_mono: float = field(default_factory=time.monotonic)
    status: Status = "queued"
    stage: str | None = None
    progress: float = 0.0
    error: str | None = None
    details: list[str] = field(default_factory=list)
    summary: dict | None = None
    detail: str | None = None
    finished_mono: float | None = None
    docx: Path | None = None


def mock_mode() -> bool:
    return os.environ.get("MOCK_MODE", "").lower() in ("1", "true", "yes")


def create_app(data: Path | None = None) -> FastAPI:
    data = data or Path(os.environ.get("DDS_DATA_DIR", "data"))
    app = FastAPI(title="DDS pipeline API", version="0.1.0",
                  description="Runs the DeltaV FHX to DDS pipeline and serves the draft, flags and Word document. Output is a draft for engineer review.")
    origins = [o.strip() for o in os.environ.get("DDS_CORS_ORIGINS", "http://localhost:3000,http://localhost:5173").split(",") if o.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"])
    jobs: dict[str, Job] = {}
    pool = ThreadPoolExecutor(max_workers=1)  # simple in-process queue: one pipeline at a time (shared GPUs)
    lock = threading.Lock()

    # ---- mock helpers --------------------------------------------------------------------------
    def mock_draft() -> SpecDraft:
        return SpecDraft.model_validate_json((FIXTURES / "mock_spec_draft.json").read_text(encoding="utf-8"))

    def mock_docx() -> Path:
        from src.assemble.docx_builder import build_docx
        out = Path(os.environ.get("TMPDIR", "/tmp")) / "dds_mock_fixture.docx"
        build_docx(mock_draft(), out, fhx_name="_EM-DEMO-CL.fhx", instances="instances.csv")
        return out

    def refresh(job: Job) -> Job:
        """In mock mode the state is a pure function of elapsed time, so there is no thread to manage."""
        if mock_mode() and job.status not in ("done", "failed"):
            n = int((time.monotonic() - job.started_mono) / MOCK_STAGE_SECONDS)
            if n >= len(STAGES):
                job.status, job.stage, job.progress = "done", None, 1.0
            else:
                job.status, job.stage, job.progress = "running", STAGES[n], n / len(STAGES)
        return job

    def get_job(job_id: str) -> Job:
        if job_id not in jobs:
            raise HTTPException(404, f"unknown job {job_id}")
        return refresh(jobs[job_id])

    def status_of(j: Job) -> JobStatus:
        return JobStatus(job_id=j.id, status=j.status, stage=j.stage, progress=round(j.progress, 3), started_at=j.started_at, error=j.error,
                         details=j.details, summary=j.summary, detail=j.detail,
                         elapsed_s=round((j.finished_mono or time.monotonic()) - j.started_mono, 1))

    # ---- real pipeline -------------------------------------------------------------------------
    def run_real(job: Job, body: JobCreate) -> None:
        from src.config import load_settings
        from src.llm.client import LLMClient
        from src.pipeline import run_pipeline

        def progress(stage: str, frac: float) -> None:
            with lock:
                job.stage, job.progress, job.detail = (None if stage == "done" else stage), frac, None

        def detail(text: str) -> None:
            job.detail = text

        job.status = "running"
        try:
            settings = load_settings()
            job.docx = run_pipeline(data / "input" / body.fhx_file, body.module_class, data, settings, LLMClient(settings),
                                    progress=progress, instances=body.instances_file, detail=detail)
            job.summary = summarize(data, body.module_class)
            job.status, job.stage, job.progress, job.detail = "done", None, 1.0, None
            job.finished_mono = time.monotonic()
        except PipelineError as exc:
            job.status, job.error, job.details = "failed", str(exc), exc.details
            job.finished_mono = time.monotonic()
        except Exception as exc:  # noqa: BLE001  # surfaced to the UI, never swallowed
            job.status, job.error = "failed", f"{type(exc).__name__}: {exc}"
            job.finished_mono = time.monotonic()

    def summarize(root: Path, cls: str) -> dict:
        em = json.loads((root / "extracted" / f"{cls}.json").read_text(encoding="utf-8"))
        rv = json.loads((root / "generated" / f"{cls}.reviewed.json").read_text(encoding="utf-8"))
        snaps = root / "extracted" / f"{cls}.snaps.json"
        return {"module_class": cls, "commands": len(em["commands"]), "alarms": len(em["alarms"]),
                "configured_monitors": sum(1 for m in em["monitors"] if m["configured"]), "monitor_slots": len(em["monitors"]),
                "fail_branches": len(em["fail_logic"]), "review_questions": len(rv["flags"]),
                "values_snapped_to_source": len(json.loads(snaps.read_text())) if snaps.exists() else 0,
                "models": rv["model_versions"]}

    def input_file(name: str) -> Path:
        root = (data / "input").resolve()
        p = (root / name).resolve()
        if root not in p.parents or not p.is_file():
            raise HTTPException(400, f"{name!r} is not a file in the input directory")
        return p

    # ---- endpoints -----------------------------------------------------------------------------
    @app.post("/jobs", response_model=JobCreated, status_code=202)
    def create_job(body: JobCreate) -> JobCreated:
        job = Job(id=uuid.uuid4().hex[:12], module_class=body.module_class)
        if mock_mode():
            job.status, job.stage = "running", STAGES[0]
        else:
            input_file(body.fhx_file)
            if body.instances_file:
                input_file(body.instances_file)
            from src.config import load_settings
            try:
                load_settings()
            except RuntimeError as exc:
                raise HTTPException(503, str(exc)) from exc
            pool.submit(run_real, job, body)
        jobs[job.id] = job
        return JobCreated(job_id=job.id, status=job.status)

    @app.get("/jobs/{job_id}", response_model=JobStatus)
    def job_status(job_id: str) -> JobStatus:
        return status_of(get_job(job_id))

    @app.get("/jobs/{job_id}/events")
    async def job_events(job_id: str) -> StreamingResponse:
        """Server-sent events: one `data:` line (a JobStatus) whenever the stage changes, until the job ends."""
        get_job(job_id)

        async def gen():
            last = None
            while True:
                s = status_of(get_job(job_id))
                key = (s.status, s.stage)
                if key != last:
                    last = key
                    yield f"data: {s.model_dump_json()}\n\n"
                if s.status in ("done", "failed"):
                    return
                await asyncio.sleep(SSE_POLL_SECONDS)

        return StreamingResponse(gen(), media_type="text/event-stream")

    def ensure_done(job: Job) -> None:
        if job.status == "failed":
            raise HTTPException(409, f"job failed: {job.error}")
        if job.status != "done":
            raise HTTPException(409, f"job is {job.status} (stage {job.stage})")

    def draft_of(job: Job) -> SpecDraft:
        ensure_done(job)
        if mock_mode():
            return mock_draft()
        return SpecDraft.model_validate_json((data / "generated" / f"{job.module_class}.reviewed.json").read_text(encoding="utf-8"))

    @app.get("/jobs/{job_id}/draft", response_model=SpecDraft)
    def job_draft(job_id: str) -> SpecDraft:
        return draft_of(get_job(job_id))

    @app.get("/jobs/{job_id}/flags", response_model=list[ReviewFlag])
    def job_flags(job_id: str) -> list[ReviewFlag]:
        return draft_of(get_job(job_id)).flags

    @app.get("/jobs/{job_id}/docx")
    def job_docx(job_id: str) -> FileResponse:
        j = get_job(job_id)
        ensure_done(j)
        path = mock_docx() if mock_mode() else j.docx
        if path is None or not path.exists():
            raise HTTPException(404, "document not found")
        return FileResponse(path, filename=path.name if not mock_mode() else "DDS_Section6_demo.docx",
                            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    @app.post("/upload", response_model=JobCreated, status_code=202)
    async def upload(request: Request, filename: str, module_class: str | None = None) -> JobCreated:
        """Upload an .fhx (raw request body) and start the pipeline. The equipment module class is detected if not given."""
        body = await request.body()
        if not body or len(body) > MAX_UPLOAD_BYTES:
            raise HTTPException(413 if body else 400, f"upload must be between 1 byte and {MAX_UPLOAD_BYTES // 2**20} MB")
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name) or "upload.fhx"
        if mock_mode():
            job = Job(id=uuid.uuid4().hex[:12], module_class=module_class or "_EM-DEMO-CL", status="running", stage=STAGES[0])
            jobs[job.id] = job
            return JobCreated(job_id=job.id, status=job.status)
        from src.config import load_settings
        from src.ingest.detect import detect_main_class
        try:
            load_settings()
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        (data / "input").mkdir(parents=True, exist_ok=True)
        dest = data / "input" / safe
        dest.write_bytes(body)
        try:
            cls, candidates = detect_main_class(dest) if not module_class else (module_class, [module_class])
        except (UnicodeError, ValueError) as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(400, f"that does not look like a DeltaV .fhx export: {exc}") from exc
        if not cls:
            raise HTTPException(422, f"could not tell which module class to document; candidates: {candidates or 'none found'}")
        job = Job(id=uuid.uuid4().hex[:12], module_class=cls)
        jobs[job.id] = job
        pool.submit(run_real, job, JobCreate(fhx_file=safe, module_class=cls))
        return JobCreated(job_id=job.id, status=job.status)

    @app.get("/jobs/{job_id}/pdf")
    def job_pdf(job_id: str, download: bool = False) -> FileResponse:
        j = get_job(job_id)
        ensure_done(j)
        if mock_mode():
            from src.report.pdf import build_pdf
            path = build_pdf(mock_draft(), None, Path(os.environ.get("TMPDIR", "/tmp")) / "dds_mock_fixture.pdf", source_name="_EM-DEMO-CL.fhx")
        else:
            path = (j.docx or Path()).with_suffix(".pdf")
        if not path.exists():
            raise HTTPException(404, "report not found")
        return FileResponse(path, media_type="application/pdf", filename=path.name,
                            content_disposition_type="attachment" if download else "inline")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(Path(__file__).parent / "static" / "index.html", media_type="text/html")

    @app.get("/modules")
    def modules() -> list[dict]:
        if mock_mode():
            return [{"module_class": "_EM-DEMO-CL", "reviewed": True, "generated_at": mock_draft().generated_at}]
        out = []
        for p in sorted((data / "generated").glob("*.reviewed.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            out.append({"module_class": d["module_name"], "reviewed": True, "generated_at": d["generated_at"]})
        return out

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "mock_mode": mock_mode()}

    return app
