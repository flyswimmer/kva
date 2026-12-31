"""Locate and load the knowledge-video skill client (pure stdlib) as a library.

Lookup order — makes the app distributable as a frozen executable:
  1. $KVA_SKILL_ROOT/scripts/knowledge_video_client_v1.py   (explicit override)
  2. ~/.claude/skills/knowledge-video-agent/...             (developer machine)
  3. kva/_vendor/knowledge_video_client_v1.py               (bundled copy)

The skill client owns all cloud-API safety semantics (attempt/receipt guards,
redaction, URL validation). This module never reimplements them.
Run scripts/sync_vendor.py to refresh the bundled copy before releases.
"""
import importlib.util
import os
import sys
from pathlib import Path

DEFAULT_SKILL_ROOT = Path.home() / ".claude" / "skills" / "knowledge-video-agent"
CLIENT_REL = Path("scripts") / "knowledge_video_client_v1.py"
PROMPT_TEMPLATE_REL = Path("assets") / "knowledge_video_prompt_v1.md"
VENDOR_DIR = Path(__file__).resolve().parent / "_vendor"
CLIENT_NAME = "knowledge_video_client_v1.py"
TEMPLATE_NAME = "knowledge_video_prompt_v1.md"


def _frozen_root() -> Path:
    """Support PyInstaller onefile: data files live under sys._MEIPASS."""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) / "kva" / "_vendor" if base else VENDOR_DIR


def _client_script():
    env = os.getenv("KVA_SKILL_ROOT")
    if env:
        candidate = Path(env) / CLIENT_REL
        if candidate.is_file():
            return candidate
        print(f"[warn] KVA_SKILL_ROOT={env} has no {CLIENT_REL}; falling back",
              file=sys.stderr)
    candidate = DEFAULT_SKILL_ROOT / CLIENT_REL
    if candidate.is_file():
        return candidate
    candidate = _frozen_root() / CLIENT_NAME
    if candidate.is_file():
        return candidate
    raise RuntimeError("knowledge-video client not found (checked KVA_SKILL_ROOT, "
                       f"{DEFAULT_SKILL_ROOT}, bundled copy)")


def load_client_module():
    script = _client_script()
    spec = importlib.util.spec_from_file_location("kv_skill_client", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def client_source() -> str:
    return str(_client_script())


def prompt_template() -> str:
    env = os.getenv("KVA_SKILL_ROOT")
    for candidate in ([Path(env) / PROMPT_TEMPLATE_REL] if env else []) + [
            DEFAULT_SKILL_ROOT / PROMPT_TEMPLATE_REL,
            _frozen_root() / TEMPLATE_NAME]:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    return ""


class Skill:
    """Thin facade over the skill client bound to one job state dir."""

    def __init__(self, state_dir):
        self.mod = load_client_module()
        self.state_dir = Path(state_dir)
        self.client = self.mod.Client(self.state_dir / "private")

    # --- cloud API (guarded by the client's attempt/receipt mechanism) ---

    def create_session(self, job_id: str, title: str):
        raw = self.client.create(job_id, title)
        return self.mod.public_receipt(raw), raw.get("body", {}).get("id")

    def session_status(self, session: str):
        raw = self.client.status(session)
        return raw.get("body", {}).get("status"), self.mod.public_receipt(raw)

    def history(self, session: str):
        return self.mod.public_history(self.client.history(session))

    def submit(self, session: str, event_id: str, text: str, attachments):
        raw = self.client.submit(session, event_id, text, attachments)
        receipt = self.mod.public_receipt(raw)
        receipt["server_event_ids"] = [
            e.get("id") for e in (raw.get("body", {}).get("data") or []) if isinstance(e, dict)
        ]
        return receipt

    def collect(self, session: str, event_id: str, url_index: int, output, min_duration: float):
        return self.mod.collect(self.client, session, event_id, url_index, output, min_duration)

    # --- local helpers ---

    def inspect_attachment(self, path, kind: str):
        return self.mod.inspect(path, kind)

    def video_urls(self, event: dict):
        return self.mod.video_urls(event)

    def event_text(self, event: dict):
        return self.mod.event_text(event)

    def redact(self, text):
        return self.mod.redact(text)
