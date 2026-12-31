"""Stage state machine: deterministic skeleton, LLM only inside stages.

Runs inside a worker thread. `run()` executes from the current job stage until
it reaches a checkpoint (waiting for the user) or a terminal state, and returns
a stop reason. Cancellation is cooperative: every loop checks the cancel event,
and sleeps use `cancel_event.wait(...)` so Esc stops monitoring immediately.

Stop reasons:
  waiting_confirm | waiting_reply | waiting_collect | wait_limit_reached
  | done | cancelled | failed:<why> | error:<what>
"""
import threading
import time

from . import brain as brain_mod
from . import search as search_mod
from . import styles as styles_mod
from .job import STAGES


class Pipeline:
    def __init__(self, job, skill, brain, log, notify, cancel_event=None,
                 search_budget=3, pages_per_query=2, poll_interval=20,
                 monitor_timeout=3600, min_duration=10.0):
        self.job = job
        self.skill = skill
        self.brain = brain
        self.log = log
        self.notify = notify
        self.cancel_event = cancel_event or threading.Event()
        self.search_budget = search_budget
        self.pages_per_query = pages_per_query
        self.poll_interval = poll_interval
        self.monitor_timeout = monitor_timeout
        self.min_duration = min_duration

    # --- plumbing ---

    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def _sleep(self, seconds: float) -> bool:
        """Interruptible sleep; returns True if cancelled."""
        return self.cancel_event.wait(seconds)

    def run(self) -> str:
        try:
            while not self.cancelled():
                stage = self.job.stage
                if stage == "gather":
                    self._stage_gather()
                elif stage == "draft":
                    reason = self._stage_draft()
                    if reason:
                        return reason
                elif stage == "confirm":
                    return "waiting_confirm"
                elif stage == "submit":
                    reason = self._stage_submit()
                    if reason:
                        return reason
                elif stage == "monitor":
                    reason = self._stage_monitor()
                    if reason:
                        return reason
                elif stage == "collect":
                    reason = self._stage_collect()
                    if reason:
                        return reason
                elif stage == "done":
                    return "done"
                else:
                    return f"error:unknown stage {stage}"
            return "cancelled"
        except (ValueError, RuntimeError, OSError, KeyError, TypeError) as error:
            why = self.skill.redact(str(error)) or type(error).__name__
            self.log.append("error", why, stage=self.job.stage)
            return f"error:{why}"

    def _set_stage(self, stage: str):
        self.job.set_stage(stage)
        self.log.append("stage", f"→ {stage}", stage=stage)
        self.notify("stage", f"进入阶段：{stage}")

    # --- stages ---

    def _stage_gather(self):
        job = self.job
        if not job.facts:
            self.notify("gather", "生成搜索词…")
            queries = brain_mod.plan_search_queries(self.brain, job.topic, job.audience)
            self.log.append("search", "queries planned", queries=queries)
            for query in queries[:self.search_budget]:
                if self.cancelled():
                    return
                self.notify("gather", f"搜索：{query}")
                try:
                    results = search_mod.search_web(query, max_results=5)
                except search_mod.SearchError as error:
                    self.log.append("search", f"search failed: {error}", query=query)
                    self.notify("gather", f"搜索失败（跳过）：{query}")
                    continue
                for item in results[:self.pages_per_query]:
                    if self.cancelled():
                        return
                    if any(f["source"] == item["url"] for f in job.facts):
                        continue  # already captured by an earlier query
                    try:
                        text = search_mod.fetch_page(item["url"])
                    except search_mod.SearchError as error:
                        self.log.append("search", f"fetch failed: {error}", url=item["url"])
                        continue
                    if len(text) >= 200 and job.add_fact(item["url"], text[:6000]):
                        self.log.append("search", "fact captured", url=item["url"],
                                        title=item.get("title", "")[:80], chars=len(text))
                        self.notify("gather", f"✓ 材料：{item.get('title') or item['url']}"[:100])
        if job.facts and not job.facts_summary:
            self.notify("gather", f"提炼 {len(job.facts)} 份材料的关键事实…")
            job.facts_summary = brain_mod.summarize(self.brain, job.topic, job.facts)
            job.save()
            self.log.append("llm", "facts summarized", facts=len(job.facts),
                            chars=len(job.facts_summary))
        self._set_stage("draft")

    def _stage_draft(self):
        job = self.job
        if not job.style:
            self.notify("draft", "推荐视频风格…")
            rec = brain_mod.recommend_style(self.brain, job.topic, job.audience,
                                            styles_mod.all_styles())
            preset = styles_mod.find_style(rec.get("style", ""))
            if preset:
                job.style = {**preset, "reason": rec.get("reason", ""), "origin": "recommend"}
            else:
                job.style = {"name": rec.get("style") or "待定", "guidance": "",
                             "reason": rec.get("reason", ""), "origin": "recommend"}
            job.save()
            self.log.append("llm", "style recommended", style=job.style.get("name"),
                            reason=job.style.get("reason"))
            self.notify("draft", f"推荐风格：{job.style['name']}（{job.style.get('reason', '')}）")
        if self.cancelled():
            return "cancelled"
        self.notify("draft", "起草制作要求…")
        from .skill import prompt_template
        materials_desc = "\n".join(
            f"- {m['path']}（{m['type']}，{m.get('bytes', '?')} 字节）" for m in job.materials)
        job.draft = brain_mod.draft_requirements(
            self.brain, job.topic, job.audience, job.style,
            job.facts_summary or "（无搜索结果，仅凭主题常识，谨慎起草并标注缺口）",
            materials_desc, prompt_template())
        job.save()
        self.log.append("llm", "draft written", chars=len(job.draft))
        self._set_stage("confirm")
        self.notify("confirm", "草稿就绪：/draft 查看，/confirm 确认提交，/style 换风格，"
                               "或直接输入修改意见")
        return "waiting_confirm"

    def _stage_submit(self):
        job = self.job
        if not job.session_id:
            self.notify("submit", "创建云端会话…")
            receipt, session_id = self.skill.create_session(job.job_id, job.title)
            if not session_id:
                return f"failed:create session: {receipt}"
            job.session_id = session_id
            job.save()
            self.log.append("api", "session created", session=session_id, **receipt)
            self.notify("submit", f"✓ session={session_id}")
        if self.cancelled():
            return "cancelled"
        event_id = job.next_event_id("initial")
        self.notify("submit", f"提交制作要求（{len(job.materials)} 个附件，上传中）…")
        receipt = self.skill.submit(job.session_id, event_id, job.draft, job.materials)
        job.submitted_events.append(event_id)
        job.save()
        self.log.append("api", "requirements submitted", event=event_id, **receipt)
        if receipt.get("http", 500) >= 300 and not receipt.get("reused_local_receipt"):
            return f"failed:submit rejected: {receipt}"
        self.notify("submit", f"✓ 已受理（HTTP 200 仅表示受理，进入监控）")
        self._set_stage("monitor")
        return None

    def _stage_monitor(self):
        job = self.job
        if job.pending_question:
            self.notify("cloud", "⚠ 仍有待回复的云端提问：/question 查看，/reply <文本> 回复")
            return "waiting_reply"
        deadline = time.monotonic() + self.monitor_timeout
        while not self.cancelled():
            if time.monotonic() >= deadline:
                self.notify("monitor", "本轮监控超时；云端可能仍在制作，/watch 继续监控")
                return "wait_limit_reached"
            history = self.skill.history(job.session_id)
            if history.get("http") != 200:
                if history.get("http") == 429:
                    self.notify("monitor", "限流(429)，退避后重试…")
                    if self._sleep(30):
                        return "cancelled"
                    continue
                return f"failed:history http {history.get('http')}"
            events = sorted(history.get("events", []),
                            key=lambda e: str(e.get("processed_at") or ""))
            question_event = None
            candidate_event = None
            for event in events:
                marker = f"{event.get('id')}@{event.get('processed_at')}"
                if marker in job.seen_cloud_ids:
                    continue
                job.seen_cloud_ids.append(marker)
                job.last_cloud_event_id = event.get("id")
                text = event.get("text", "")
                self.log.append("cloud", (text[:120] or event.get("type")),
                                event_id=event.get("id"), type=event.get("type"),
                                videos=event.get("video_candidates", 0))
                self.notify("cloud", f"[{event.get('type')}] {text[:160]}")
                stop = event.get("stop_reason") or {}
                if isinstance(stop, dict) and stop.get("type") == "retries_exhausted":
                    job.save()
                    return f"failed:cloud retries_exhausted (event {event.get('id')})"
                if event.get("type") == "session.status_idle":
                    # idle can mean "waiting for reply" or a dead session; check.
                    status, _ = self.skill.session_status(job.session_id)
                    if status in ("failed", "terminated"):
                        return f"failed:session {status}"
                if event.get("type") == "agent.message":
                    if event.get("video_candidates", 0) > 0:
                        candidate_event = event
                    elif text.strip():
                        verdict = brain_mod.judge_cloud_message(self.brain, text)
                        if verdict.get("needs_reply"):
                            question_event = (event, verdict)
            job.save()
            if question_event:
                event, verdict = question_event
                job.pending_question = {"event_id": event.get("id"),
                                        "text": event.get("text", ""),
                                        "draft_reply": verdict.get("draft_reply", ""),
                                        "needs_user": "NEEDS_USER" in verdict.get("draft_reply", "")}
                job.save()
                self.log.append("cloud", "question detected", event_id=event.get("id"),
                                needs_user=job.pending_question["needs_user"])
                self.notify("cloud", "⚠ 服务端请求确认，/question 查看，/reply <文本> 回复")
                return "waiting_reply"
            if candidate_event:
                choice = {"event_id": candidate_event.get("id"), "url_index": 0}
                if candidate_event.get("video_candidates", 0) > 1:
                    self.notify("monitor", "多个候选视频，LLM 挑选目标成片…")
                    candidates = [{"event_id": e.get("id"), "url_index": i,
                                   "processed_at": e.get("processed_at"), "text": e.get("text", "")}
                                  for e in events if e.get("video_candidates", 0)
                                  for i in range(e.get("video_candidates", 0))]
                    picked = brain_mod.pick_final_video(self.brain, candidates)
                    if picked.get("confident") and picked.get("event_id"):
                        choice = {"event_id": picked["event_id"],
                                  "url_index": int(picked.get("url_index") or 0)}
                        self.log.append("llm", "final video picked", **choice,
                                        reason=picked.get("reason"))
                job.video_choice = choice
                job.save()
                self.notify("monitor", f"🎬 候选成片就绪（event {choice['event_id']}），"
                                       "/collect 下载验收")
                return "waiting_collect"
            if self._sleep(self.poll_interval):
                return "cancelled"
        return "cancelled"

    def _stage_collect(self):
        job = self.job
        choice = job.video_choice
        if not choice:
            return "waiting_collect"
        version = job.next_version()
        output = job.output_path(version)
        self.notify("collect", f"下载成片 v{version} → {output} …")
        verification = self.skill.collect(job.session_id, choice["event_id"],
                                          choice["url_index"], output, self.min_duration)
        job.record_output(version, output, choice["event_id"])
        job.video_choice = None
        self._set_stage("done")
        self.log.append("api", "video collected", version=version, path=str(output),
                        duration_s=verification.get("duration_s"),
                        width=verification.get("width"), height=verification.get("height"))
        self.notify("done", f"✓ 成片：{output}（{verification.get('duration_s', 0):.1f}s "
                            f"{verification.get('width')}x{verification.get('height')}，"
                            f"抽帧在 {output.parent / 'review'}，请人工核对内容/旁白/字幕）")
        self.notify("done", "修改意见用 /revise <要求>，在原会话产出 v2；/quit 退出")
        return "done"

    # --- user-triggered actions (called by the TUI, also in the worker thread) ---

    def gather_more(self, query: str) -> str:
        """Supplemental search from the REPL (/search); re-summarizes facts."""
        job = self.job
        try:
            results = search_mod.search_web(query, max_results=5)
        except search_mod.SearchError as error:
            return f"error:搜索失败: {error}"
        added = 0
        for item in results[:self.pages_per_query]:
            if self.cancelled():
                return "cancelled"
            try:
                text = search_mod.fetch_page(item["url"])
            except search_mod.SearchError:
                continue
            if len(text) >= 200:
                job.add_fact(item["url"], text[:6000])
                added += 1
                self.notify("gather", f"✓ 材料：{(item.get('title') or item['url'])[:80]}")
        if added and job.facts:
            job.facts_summary = brain_mod.summarize(self.brain, job.topic, job.facts)
            job.save()
        self.log.append("user", f"manual search +{added} facts", query=query)
        if job.stage == "confirm" and added:
            self.notify("confirm", "材料已更新；/draft <意见> 让草稿吸收新材料")
        return f"ok:补充了 {added} 份材料" + ("，已重新提炼事实要点" if added else "")

    def confirm_draft(self) -> str:
        """User approved the draft → move to submit and continue."""
        if self.job.stage != "confirm":
            return f"error:not in confirm stage (current: {self.job.stage})"
        self.log.append("user", "draft confirmed")
        self._set_stage("submit")
        return self.run()

    def revise_draft(self, instruction: str) -> str:
        """LLM rewrites the draft per user feedback; stays in confirm."""
        if self.job.stage not in ("confirm", "draft"):
            return f"error:not in confirm stage (current: {self.job.stage})"
        self.notify("draft", "按意见修改草稿…")
        self.job.draft = brain_mod.revise_draft(self.brain, self.job.draft, instruction)
        self.job.save()
        self.log.append("user", "draft revised", instruction=instruction[:200])
        self.notify("confirm", "草稿已更新：/draft 查看，/confirm 确认")
        return "waiting_confirm"

    def reply_question(self, text: str = None) -> str:
        """Send a reply to the cloud agent's pending question, back to monitor."""
        job = self.job
        if not job.pending_question:
            return "error:no pending question"
        text = (text or job.pending_question.get("draft_reply", "")).strip()
        if not text:
            return "error:empty reply (draft was empty; pass explicit text)"
        event_id = job.next_event_id("reply")
        self.notify("reply", f"回复云端（event {event_id}）…")
        receipt = self.skill.submit(job.session_id, event_id, text, [])
        job.submitted_events.append(event_id)
        job.pending_question = None
        job.save()
        self.log.append("api", "reply submitted", event=event_id, **receipt)
        if receipt.get("http", 500) >= 300 and not receipt.get("reused_local_receipt"):
            return f"failed:reply rejected: {receipt}"
        self._set_stage("monitor")
        return self.run()

    def revise_video(self, instruction: str) -> str:
        """Post-delivery revision: new event in the same session, back to monitor."""
        job = self.job
        if not job.session_id:
            return "error:no session yet"
        event_id = job.next_event_id("revise")
        self.notify("revise", f"提交修改要求（event {event_id}）…")
        receipt = self.skill.submit(job.session_id, event_id, instruction, [])
        job.submitted_events.append(event_id)
        job.save()
        self.log.append("api", "revision submitted", event=event_id, **receipt)
        if receipt.get("http", 500) >= 300 and not receipt.get("reused_local_receipt"):
            return f"failed:revision rejected: {receipt}"
        self._set_stage("monitor")
        return self.run()
