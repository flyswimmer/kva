"""Offline pipeline tests: mocks for brain/search/skill, no cloud, no LLM cost.

Run: python3 tests/test_offline.py   (or pytest tests/)
"""
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Windows consoles default to cp1252; this script prints ✓ and Chinese text.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

import kva.skill as skill_pkg
from kva import brain as brain_mod
from kva import search as search_mod
from kva.events import EventLog
from kva.job import Job
from kva.pipeline import Pipeline


class MockSkill:
    def __init__(self):
        self.submissions = []
        self.histories = []
        self.collected = []
        self.session = "sesn_mock_1"

    def create_session(self, job_id, title):
        return {"http": 200}, self.session

    def session_status(self, session):
        return "running", {"http": 200}

    def history(self, session):
        return self.histories.pop(0) if self.histories else {"http": 200, "events": []}

    def submit(self, session, event_id, text, attachments):
        self.submissions.append((event_id, text, len(attachments)))
        return {"http": 200}

    def collect(self, session, event_id, index, output, min_duration):
        out = Path(output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mock")
        self.collected.append((event_id, index, str(out)))
        return {"duration_s": 60.0, "width": 1280, "height": 720}

    def redact(self, text):
        return text

    def inspect_attachment(self, path, kind):
        return {"type": kind, "path": str(path), "bytes": 10,
                "sha256": "a" * 64, "mime_type": "application/pdf"}


def install_mocks():
    brain_mod.plan_search_queries = lambda b, t, a: ["q1", "q2", "q3"]
    brain_mod.summarize = lambda b, t, facts: f"提炼了{len(facts)}份材料的要点"
    brain_mod.recommend_style = lambda b, t, a, s: {"style": "水墨国风", "reason": "测试"}
    brain_mod.draft_requirements = lambda b, *a: "制作要求草稿：主题守株待兔"
    brain_mod.revise_draft = lambda b, draft, ins: draft + f"\n（按意见修改：{ins}）"
    brain_mod.judge_cloud_message = lambda b, text: (
        {"needs_reply": True, "draft_reply": "好的，请继续", "summary": "提问"}
        if "请确认" in text else
        {"needs_reply": False, "draft_reply": "", "summary": "进度"})
    brain_mod.pick_final_video = lambda b, cands: {
        "event_id": cands[-1]["event_id"], "url_index": 0,
        "confident": True, "reason": "最新且明确是成片"}
    search_mod.search_web = lambda q, max_results=5: [
        {"title": f"结果{q}-{i}", "url": f"https://example.com/{q}/{i}", "snippet": ""}
        for i in range(3)]
    search_mod.fetch_page = lambda url, max_chars=20000: "守株待兔的正文内容。" * 50
    skill_pkg.prompt_template = lambda: "- 主题：\n- 风格："


def agent_event(id_, text, processed, videos=0, stop=None):
    return {"id": id_, "type": "agent.message", "processed_at": processed,
            "text": text, "video_candidates": videos, "stop_reason": stop or {}}


def build(tmp):
    job = Job(Path(tmp) / "state", "守株待兔", audience="小学生")
    skill = MockSkill()
    log = EventLog(Path(tmp) / "events.jsonl")
    notes = []
    cancel = threading.Event()
    pipe = Pipeline(job, skill, object(), log,
                    lambda tag, msg: notes.append((tag, msg)), cancel,
                    poll_interval=0.05, monitor_timeout=3)
    return job, skill, log, notes, cancel, pipe


def test_full_flow():
    with tempfile.TemporaryDirectory() as tmp:
        job, skill, log, notes, cancel, pipe = build(tmp)

        # gather → draft → stop at confirm checkpoint
        assert pipe.run() == "waiting_confirm"
        assert job.stage == "confirm"
        assert len(job.facts) == 6           # 3 queries × 2 pages
        assert "提炼" in job.facts_summary
        assert job.style["name"] == "水墨国风"
        assert job.draft

        # user revises the draft, still at confirm
        assert pipe.revise_draft("时长改成90秒").startswith("waiting")
        assert "90秒" in job.draft

        # confirm → create+submit → monitor → cloud question pauses
        skill.histories.append({"http": 200, "events": [
            agent_event("e1", "开始制作分镜", "2026-12-31T10:00:00")]})
        skill.histories.append({"http": 200, "events": [
            agent_event("e2", "请确认旁白文稿是否采用", "2026-12-31T10:05:00"),
            agent_event("e1", "开始制作分镜", "2026-12-31T10:00:00")]})
        assert pipe.confirm_draft() == "waiting_reply"
        assert job.session_id == "sesn_mock_1"
        assert skill.submissions[0][0] == "evt_initial_v1"
        assert job.pending_question["event_id"] == "e2"
        assert job.pending_question["draft_reply"] == "好的，请继续"

        # reply → back to monitor → video candidate pauses at collect
        skill.histories.append({"http": 200, "events": [
            agent_event("e3", "成片已生成 [下载视频](https://x/final.mp4)",
                        "2026-12-31T10:40:00", videos=1),
            agent_event("e2", "请确认旁白文稿是否采用", "2026-12-31T10:05:00"),
            agent_event("e1", "开始制作分镜", "2026-12-31T10:00:00")]})
        assert pipe.reply_question() == "waiting_collect"
        assert skill.submissions[1][0] == "evt_reply_v2"
        assert job.pending_question is None
        assert job.video_choice == {"event_id": "e3", "url_index": 0}

        # collect → done
        job.set_stage("collect")
        assert pipe.run() == "done"
        assert job.stage == "done"
        assert len(job.outputs) == 1 and skill.collected
        assert Path(job.outputs[0]["path"]).exists()

        # revise after done → back to monitor; new event e4 carries the v2 video
        skill.histories.append({"http": 200, "events": [
            agent_event("e4", "修改版成片已生成 [下载视频](https://x/final2.mp4)",
                        "2026-12-31T11:10:00", videos=1),
            agent_event("e3", "成片已生成 [下载视频](https://x/final.mp4)",
                        "2026-12-31T10:40:00", videos=1)]})
        assert pipe.revise_video("改成水墨风格，节奏放缓") == "waiting_collect"
        assert skill.submissions[2][0] == "evt_revise_v3"
        assert job.stage == "monitor"
        assert job.video_choice["event_id"] == "e4"

        # event log covers the whole journey
        kinds = {r["kind"] for r in log.all()}
        assert {"stage", "search", "llm", "api", "cloud", "user"} <= kinds


def test_cancel_and_resume():
    with tempfile.TemporaryDirectory() as tmp:
        job, skill, log, notes, cancel, pipe = build(tmp)
        job.stage = "monitor"
        job.session_id = "sesn_mock_1"
        threading.Timer(0.2, cancel.set).start()
        t0 = time.monotonic()
        assert pipe.run() == "cancelled"
        assert time.monotonic() - t0 < 2       # sleep is interruptible

        # resume semantics: pending question survives reload
        job.pending_question = {"event_id": "e9", "text": "请确认", "draft_reply": "ok"}
        job.save()
        job2 = Job.load(job.state_dir)
        assert job2.pending_question["event_id"] == "e9"
        cancel2 = threading.Event()
        pipe2 = Pipeline(job2, skill, object(), log, lambda *a: None, cancel2)
        assert pipe2.run() == "waiting_reply"   # monitor re-surfaces the question


def test_monitor_timeout_and_failure():
    with tempfile.TemporaryDirectory() as tmp:
        job, skill, log, notes, cancel, pipe = build(tmp)
        job.stage = "monitor"
        job.session_id = "sesn_mock_1"
        assert pipe.run() == "wait_limit_reached"   # 3s timeout, no events

        skill.histories.append({"http": 200, "events": [
            agent_event("e5", "内部错误", "2026-12-31T11:00:00",
                        stop={"type": "retries_exhausted"})]})
        assert pipe.run().startswith("failed:cloud retries_exhausted")


def test_search_failure_degrades_to_draft():
    with tempfile.TemporaryDirectory() as tmp:
        job, skill, log, notes, cancel, pipe = build(tmp)
        def broken_search(q, max_results=5):
            raise search_mod.SearchError("rate limited")
        search_mod.search_web = broken_search
        # No materials: pipeline still drafts (from the model's own knowledge),
        # the draft prompt marks the gap, and the user can /search or /add later.
        assert pipe.run() == "waiting_confirm"
        assert job.facts == [] and job.stage == "confirm"
        assert any("失败" in msg for _, msg in notes)
        install_mocks()                           # restore for other tests


if __name__ == "__main__":
    install_mocks()
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"✓ {name}")
    print("all offline tests passed")
