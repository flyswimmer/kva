"""Append-only JSONL event log — the source of truth for job progress.

Progress queries (`/events`, `/status`, resume) are projections of this log,
mirroring the event-sourcing idea: never edit history, only append.
"""
import json
import os
import time
from pathlib import Path

KINDS = ("stage", "llm", "search", "upload", "api", "cloud", "user", "system", "error")


class EventLog:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.path.exists():
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
        self.path.chmod(0o600)
        self._listeners = []

    def subscribe(self, listener):
        self._listeners.append(listener)

    def append(self, kind: str, summary: str, **detail) -> dict:
        if kind not in KINDS:
            raise ValueError(f"unknown event kind: {kind}")
        record = {"ts": time.time(), "kind": kind, "summary": summary}
        record.update({k: v for k, v in detail.items() if v is not None})
        line = json.dumps(record, ensure_ascii=False)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        for listener in self._listeners:
            listener(record)
        return record

    def all(self) -> list:
        if not self.path.is_file():
            return []
        records = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                # Torn tail from an interrupted write: drop it, keep the rest.
                continue
        return records

    def tail(self, n: int = 20) -> list:
        return self.all()[-n:]

    def latest(self, kind: str = None, n: int = 1) -> list:
        records = [r for r in self.all() if kind is None or r.get("kind") == kind]
        return records[-n:]
