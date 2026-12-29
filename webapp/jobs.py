"""Background prepare-jobs: download, measure, convert - one per request."""

from __future__ import annotations

import shutil
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from abs_shokz.absclient import AbsClient
from abs_shokz.pipeline import Cancelled, Reporter, run_job
from abs_shokz.planning import Plan, format_duration, format_size

from .settings import jobs_dir

# Finished jobs are kept this long so the phone can still fetch the files,
# then deleted - a pool of 300 MB exports must not grow without bound.
JOB_TTL_SECONDS = 6 * 3600
MAX_FINISHED_JOBS = 8


@dataclass
class Job:
    id: str
    title: str
    state: str = "running"          # running | done | error | cancelled
    progress: float = 0.0
    status: str = "Starting..."
    log: List[str] = field(default_factory=list)
    error: str = ""
    folder: Optional[Path] = None
    files: List[dict] = field(default_factory=list)
    finished_at: float = 0.0
    cancel: threading.Event = field(default_factory=threading.Event)

    def public(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "state": self.state,
            "progress": round(self.progress, 4),
            "status": self.status,
            "log": self.log[-40:],
            "error": self.error,
            "files": self.files,
        }


class JobManager:
    def __init__(self) -> None:
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def start(self, client: AbsClient, plan: Plan, options: dict) -> Job:
        self._sweep()
        job = Job(id=uuid.uuid4().hex[:12], title=plan.title)
        folder = jobs_dir() / job.id
        folder.mkdir(parents=True, exist_ok=True)
        job.folder = folder
        with self._lock:
            self._jobs[job.id] = job
        threading.Thread(
            target=self._run, args=(job, client, plan, options), daemon=True
        ).start()
        return job

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job and job.state == "running":
            job.cancel.set()
            return True
        return False

    def _run(self, job: Job, client: AbsClient, plan: Plan, options: dict) -> None:
        reporter = Reporter(
            log=lambda text: job.log.append(text),
            progress=lambda value: setattr(job, "progress", value),
            status=lambda text: setattr(job, "status", text),
            cancel=job.cancel,
        )
        try:
            run_job(
                client,
                plan,
                job.folder,
                options["ffmpeg"],
                reporter,
                bitrate=options["bitrate"],
                mono=options["mono"],
                book_subfolder=False,
                clear_output=False,
                normalize_loudness=options["normalize_loudness"],
                loudness_target=options["loudness_target"],
            )
            # Sorted by name: the numbered prefix is the playing order, and the
            # page writes them to the player in exactly this sequence.
            job.files = [
                {"name": p.name, "size": p.stat().st_size, "size_text": format_size(p.stat().st_size)}
                for p in sorted(job.folder.glob("*.mp3"))
            ]
            job.state = "done"
            job.progress = 1.0
            job.status = "{n} chapters ready - {dur}".format(
                n=len(job.files), dur=format_duration(plan.duration)
            )
        except Cancelled:
            job.state = "cancelled"
            job.status = "Cancelled."
        except Exception as exc:  # noqa: BLE001 - surfaced to the page
            job.state = "error"
            job.error = str(exc)
            job.status = "Failed."
        finally:
            job.finished_at = time.time()

    def zip_path(self, job: Job) -> Path:
        """Bundle the chapters, numbered so an extractor keeps the order."""
        archive = job.folder.with_suffix(".zip")
        if not archive.exists():
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as zf:
                for entry in sorted(job.folder.glob("*.mp3")):
                    zf.write(entry, entry.name)
        return archive

    def _sweep(self) -> None:
        """Drop old exports so the data volume does not fill up."""
        now = time.time()
        with self._lock:
            finished = [
                j for j in self._jobs.values()
                if j.state != "running" and j.finished_at
            ]
            stale = [j for j in finished if now - j.finished_at > JOB_TTL_SECONDS]
            surplus = sorted(finished, key=lambda j: j.finished_at)[:-MAX_FINISHED_JOBS]
            for job in {j.id: j for j in stale + surplus}.values():
                self._jobs.pop(job.id, None)
                if job.folder:
                    shutil.rmtree(job.folder, ignore_errors=True)
                    job.folder.with_suffix(".zip").unlink(missing_ok=True)


manager = JobManager()
