"""Research jobs: one folder per question under ``~/.whyline/research``.

A job is ``<home>/<id>/job.json`` plus the pack files copied into ``packs/`` and
the pack pages fetched into ``pages/``. The link to an inbox idea lives in
``job.json`` only."""
from __future__ import annotations

import builtins
import json
import os
import secrets
import shutil
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

from whyline.tools import knowledge

DEPTHS = ("quick", "standard", "deep")
STATES = ("planning", "plan_review", "running", "writing", "done", "failed", "cancelled")
QUESTION_MIN = 3
QUESTION_MAX = 2000
MAX_PACK_FILES = 50
MAX_FILE_BYTES = 2 * 1024 * 1024


@dataclass
class Job:
    id: str
    question: str
    depth: str = "standard"
    packs: list[str] = field(default_factory=list)
    state: str = "planning"
    agents: list[str] = field(default_factory=list)
    rounds: int = 0
    started: str = ""
    finished: str = ""
    error: str = ""
    web: bool | None = None
    idea_id: int | None = None
    pid: int = 0  # the detached child running this job; 0 when none

    @property
    def path(self) -> Path:
        return home() / self.id


def home() -> Path:
    return Path.home() / ".whyline" / "research"


def _new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


def _check(question: str, depth: str, packs) -> str:
    text = str(question).strip()
    if not QUESTION_MIN <= len(text) <= QUESTION_MAX:
        raise ValueError(
            f"The question must be {QUESTION_MIN} to {QUESTION_MAX:,} characters.")
    if depth not in DEPTHS:
        raise ValueError(f"The depth must be one of {', '.join(DEPTHS)}.")
    for name in packs:
        try:
            knowledge.get_pack(name)
        except KeyError:
            raise ValueError(f"No knowledge pack named {name}.") from None
    return text


def _copy_files(items, folder: Path) -> None:
    count = 0
    for item in items:
        source = Path(item.value)
        if source.is_dir():
            candidates = sorted(p for p in source.rglob("*") if p.is_file())
        elif source.is_file():
            candidates = [source]
        else:
            continue
        for path in candidates:
            if count >= MAX_PACK_FILES:
                return
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / f"{count + 1:02d}-{path.name}"
                shutil.copyfile(path, target)
            except OSError:
                continue
            count += 1


def create(question: str, *, depth: str = "standard", packs=(), review_plan: bool = False,
           idea_id: int | None = None, opener=None) -> Job:
    packs = [str(p) for p in packs]
    text = _check(question, depth, packs)
    job = Job(
        id=_new_id(), question=text, depth=depth, packs=packs,
        state="plan_review" if review_plan else "planning",
        started=datetime.now().astimezone().isoformat(timespec="seconds"),
        idea_id=idea_id,
    )
    while job.path.exists():
        job.id = _new_id()
    job.path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if packs:
        items = knowledge.resolve([f"{knowledge.PACK_PREFIX}{p}" for p in packs], Path.home())
        _copy_files([i for i in items if not i.is_url], job.path / "packs")
        urls = [i.value for i in items if i.is_url]
        if urls:
            knowledge.fetch_pages(urls, job.path / "pages", opener=opener)
    save(job)
    return job


def _from_dict(data: dict) -> Job:
    known = {f.name for f in fields(Job)}
    return Job(**{k: v for k, v in data.items() if k in known})


def load_dir(folder: Path) -> Job:
    return _from_dict(json.loads((Path(folder) / "job.json").read_text(encoding="utf-8")))


def load(job_id: str) -> Job:
    if not job_id or Path(job_id).name != job_id or job_id in (".", ".."):
        raise KeyError(job_id)
    try:
        return load_dir(home() / job_id)
    except (OSError, ValueError, TypeError):
        raise KeyError(job_id) from None


def save(job: Job) -> None:
    if job.state not in STATES:
        raise ValueError(f"Unknown job state {job.state!r}.")
    folder = job.path
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = folder / "job.json.tmp"
    tmp.write_text(json.dumps(asdict(job), indent=2), encoding="utf-8")
    os.replace(tmp, folder / "job.json")


def list(limit: int = 50) -> builtins.list[Job]:  # the public name shadows the builtin
    root = home()
    if not root.is_dir():
        return []
    found = []
    for folder in root.iterdir():
        try:
            found.append(load_dir(folder))
        except (OSError, ValueError, TypeError):
            continue
    found.sort(key=lambda j: j.id, reverse=True)
    return found[:limit]


def for_idea(idea_id: int) -> Job | None:
    for job in list(limit=10**9):
        if job.idea_id == idea_id and job.state == "done":
            return job
    return None
