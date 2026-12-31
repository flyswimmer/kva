"""Job state: the small projection that lets a run resume after exit.

The EventLog is the full history; Job is the minimal current state (stage,
topic, style, materials, session, draft, outputs) persisted atomically after
every mutation so Ctrl+C / Esc exits are always resumable.
"""
import json
import os
import re
import time
from pathlib import Path

STAGES = ("gather", "draft", "confirm", "submit", "monitor", "collect", "done")
STAGE_LABELS = {
    "gather": "收集材料",
    "draft": "拟制作要求",
    "confirm": "等待用户确认",
    "submit": "提交制作",
    "monitor": "监控进展",
    "collect": "下载验收",
    "done": "完成",
}


def make_job_id(topic: str) -> str:
    ascii_part = re.sub(r"[^A-Za-z0-9]+", "-", topic).strip("-").lower()[:40]
    stem = ascii_part or "kva"
    return f"{stem}_{int(time.time())}"


class Job:
    def __init__(self, state_dir, topic: str, title: str = None, job_id: str = None,
                 audience: str = "", style: dict = None):
        self.state_dir = Path(state_dir)
        self.topic = topic
        self.title = title or topic
        self.job_id = job_id or make_job_id(topic)
        self.audience = audience
        self.style = style or {}     # {"name", "guidance", "reason", "origin"}
        self.stage = "gather"
        self.materials = []          # inspected attachment dicts (skill client format)
        self.facts = []              # {"source": ..., "text": ...} gathered material
        self.facts_summary = ""      # LLM-distilled key facts for drafting
        self.draft = ""              # current 制作要求 text
        self.session_id = None
        self.submitted_events = []   # client event ids already submitted
        self.pending_question = None  # {"event_id", "text", "draft_reply"}
        self.video_choice = None     # {"event_id", "url_index"} picked final video
        self.last_cloud_event_id = None
        self.seen_cloud_ids = []     # cloud event ids already processed by monitor
        self.outputs = []            # [{"version", "path", "event_id"}]
        self.created_at = time.time()
        self.updated_at = self.created_at

    # --- persistence ---

    @property
    def path(self) -> Path:
        return self.state_dir / "job.json"

    def to_dict(self) -> dict:
        keys = ("topic", "title", "job_id", "audience", "style", "stage", "materials",
                "facts", "facts_summary", "draft", "session_id", "submitted_events",
                "pending_question", "video_choice", "last_cloud_event_id",
                "seen_cloud_ids", "outputs", "created_at", "updated_at")
        return {k: getattr(self, k) for k in keys}

    def save(self):
        self.updated_at = time.time()
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_dir.chmod(0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(self.to_dict(), stream, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        self.path.chmod(0o600)

    @classmethod
    def load(cls, state_dir) -> "Job":
        state_dir = Path(state_dir)
        data = json.loads((state_dir / "job.json").read_text(encoding="utf-8"))
        job = cls(state_dir, data["topic"])
        for key, value in data.items():
            setattr(job, key, value)
        return job

    # --- stage machine ---

    def set_stage(self, stage: str):
        if stage not in STAGES:
            raise ValueError(f"unknown stage: {stage}")
        self.stage = stage
        self.save()

    def advance(self):
        index = STAGES.index(self.stage)
        if index + 1 < len(STAGES):
            self.set_stage(STAGES[index + 1])

    # --- materials ---

    def add_material(self, info: dict, source: str = "local"):
        for existing in self.materials:
            if existing.get("sha256") == info.get("sha256"):
                return False
        info = dict(info)
        info["source"] = source
        self.materials.append(info)
        self.save()
        return True

    def add_fact(self, source: str, text: str) -> bool:
        for existing in self.facts:
            if existing.get("source") == source:
                return False
        self.facts.append({"source": source, "text": text})
        self.save()
        return True

    # --- outputs ---

    def next_version(self) -> int:
        return len(self.outputs) + 1

    def output_path(self, version: int) -> Path:
        return self.state_dir / "output" / f"knowledge_video_v{version}.mp4"

    def record_output(self, version: int, path, event_id: str):
        self.outputs.append({"version": version, "path": str(path), "event_id": event_id})
        self.save()

    # --- events submitted ---

    def next_event_id(self, kind: str = "msg") -> str:
        return f"evt_{kind}_v{len(self.submitted_events) + 1}"
