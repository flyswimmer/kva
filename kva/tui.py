"""Interactive REPL: prompt_toolkit input, rich output, pipeline on a worker thread.

Key semantics:
  Esc            abort the running step (pipeline stage state is preserved)
  Ctrl+C once    same as Esc + hint
  Ctrl+C twice   exit program (job/events on disk; cloud session keeps running)
  Ctrl+D /quit   exit
"""
import shlex
import threading
import time
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from . import brain as brain_mod
from . import styles as styles_mod
from .job import STAGES, STAGE_LABELS

TYPE_BY_EXT = {".pdf": "document", ".png": "image", ".jpg": "image", ".jpeg": "image",
               ".mp4": "video", ".mov": "video", ".avi": "video"}
STAGE_COLORS = {"stage": "bold magenta", "gather": "green", "draft": "yellow",
                "confirm": "yellow", "submit": "blue", "monitor": "cyan",
                "cloud": "cyan", "collect": "blue", "done": "bold green",
                "error": "red", "reply": "blue", "revise": "blue", "user": "white"}
STOP_HINTS = {
    "waiting_confirm": "[yellow]等待确认[/]：/draft 查看草稿 · /confirm 提交 · /style 换风格 · 输入修改意见",
    "waiting_reply": "[yellow]云端等待回复[/]：/question 查看 · /reply <文本> 回复（/reply 直接发草拟回复）",
    "waiting_collect": "[yellow]成片候选就绪[/]：/collect 下载验收（可带 event_id 与索引）",
    "wait_limit_reached": "[yellow]本轮监控超时[/]（云端可能仍在制作）：/watch 继续监控",
    "done": "[bold green]本轮完成[/]：/revise <修改要求> 出下一版 · /quit 退出",
    "cancelled": "[yellow]已中止当前步骤[/]：/continue 继续，或 /quit 退出（云端会话不受影响）",
}


class TUI:
    def __init__(self, job, skill, brain, log, pipeline):
        self.job = job
        self.skill = skill
        self.brain = brain
        self.log = log
        self.pipeline = pipeline
        self.cancel_event = pipeline.cancel_event
        self.console = Console()
        self.session = PromptSession(key_bindings=self._key_bindings())
        self.worker = None
        self.exit_requested = False
        self._last_cc = 0.0
        self.chat_history = []

    # --- output helpers (safe from both threads) ---

    def say(self, markup: str):
        stamp = time.strftime("%H:%M:%S")
        self.console.print(f"[dim]{stamp}[/] {markup}")
        try:
            self.session.app.invalidate()
        except Exception:
            pass

    def notify(self, tag: str, message: str):
        color = STAGE_COLORS.get(tag, "white")
        self.say(f"[{color}]\\[{tag}][/] {message}")

    # --- keys ---

    def _key_bindings(self):
        kb = KeyBindings()

        @kb.add("escape", eager=True)
        def _esc(event):
            self._cancel("Esc")

        @kb.add("c-c")
        def _cc(event):
            now = time.time()
            second = now - self._last_cc < 2.0
            self._last_cc = now
            self._cancel("Ctrl+C")
            if second:
                self.exit_requested = True
                event.app.exit()
            else:
                self.say("[yellow]再按一次 Ctrl+C（2 秒内）退出程序；状态已保存，可 resume[/]")

        return kb

    def _cancel(self, source: str):
        if self.worker and self.worker.is_alive():
            self.cancel_event.set()
            self.say(f"[yellow]⏸ {source}：中止当前步骤（阶段状态保留，云端会话不受影响）[/]")
        elif source == "Ctrl+C":
            pass  # idle: first press only arms the exit
        else:
            self.session.default_buffer.reset()

    # --- worker thread ---

    def busy(self) -> bool:
        return bool(self.worker and self.worker.is_alive())

    def spawn(self, fn, *args):
        if self.busy():
            self.say("[yellow]当前有步骤在运行，Esc 中止后再操作[/]")
            return

        def wrapper():
            try:
                reason = fn(*args) or "ok"
            except Exception as error:  # unexpected crash: keep the REPL alive
                self.log.append("error", f"{type(error).__name__}: {error}"[:300])
                reason = f"error:{type(error).__name__}: {self.skill.redact(str(error))}"
            self._announce_stop(str(reason))
            self.session.app.invalidate()

        self.worker = threading.Thread(target=wrapper, daemon=True)
        self.worker.start()

    def _announce_stop(self, reason: str):
        if reason.startswith("failed:"):
            self.say(f"[red]✗ 失败：{reason[7:]}[/]（诊断保留在状态目录，可 /events 查看）")
        elif reason.startswith("error:"):
            self.say(f"[red]✗ 错误：{reason[6:]}[/]")
        elif reason.startswith("ok"):
            if ":" in reason:
                self.say(f"[green]✓ {reason.split(':', 1)[1]}[/]")
        elif reason in STOP_HINTS:
            self.say(STOP_HINTS[reason])
        else:
            self.say(f"[dim]停止：{reason}[/]")

    # --- main loop ---

    def run(self):
        self._banner()
        self._auto_start()
        while not self.exit_requested:
            try:
                text = self.session.prompt("kva> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if self.exit_requested:
                break
            if not text:
                continue
            if text.startswith("/"):
                self._command(text)
            else:
                self._free_chat(text)
        self._farewell()

    def _banner(self):
        self.console.print(Panel.fit(
            f"[bold]知识视频 Agent · {self.job.title}[/]\n"
            f"[dim]状态目录 {self.job.state_dir} · Esc 中止步骤 · Ctrl+C×2 退出(可续跑) · /help 帮助[/]",
            border_style="cyan"))

    def _auto_start(self):
        stage = self.job.stage
        if stage in ("gather", "draft", "submit", "monitor"):
            self.spawn(self.pipeline.run)
        elif stage == "confirm":
            self._announce_stop("waiting_confirm")
        elif stage == "collect":
            if self.job.video_choice:
                self.spawn(self.pipeline.run)
            else:
                self._announce_stop("waiting_collect")
        elif stage == "done":
            self._announce_stop("done")

    def _farewell(self):
        self.cancel_event.set()
        self.console.print(
            f"\n[bold]已退出。[/]云端会话与本地状态均已保留，续跑：\n"
            f"  [cyan]kva resume --state-dir {self.job.state_dir}[/]")

    # --- commands ---

    def _command(self, text: str):
        try:
            parts = shlex.split(text)
        except ValueError as error:
            self.say(f"[red]解析失败：{error}[/]")
            return
        name, args = parts[0][1:].lower(), parts[1:]
        handler = getattr(self, f"cmd_{name}", None)
        if handler is None:
            self.say(f"[red]未知命令 /{name}[/]，/help 查看命令列表")
            return
        try:
            handler(args)
        except Exception as error:
            self.say(f"[red]命令 /{name} 出错：{self.skill.redact(str(error))}[/]")

    def cmd_help(self, args):
        table = Table(box=None, pad_edge=False)
        table.add_column(style="cyan")
        table.add_column()
        for cmd, desc in [
            ("/status", "查看作业面板：阶段、风格、会话、素材、输出"),
            ("/events [N]", "最近 N 条事件时间线（默认 20）"),
            ("/search <词>", "补充搜索材料并重新提炼"),
            ("/add <路径> [类型]", "登记本地素材（pdf/png/jpg/mp4/mov/avi 自动识别）"),
            ("/facts", "查看已收集材料来源与事实要点"),
            ("/draft [意见]", "查看制作要求草稿；带意见则按意见改稿"),
            ("/style [名|custom 描述]", "查看/切换视频风格；换风格自动重拟草稿"),
            ("/confirm", "确认草稿 → 创建会话并提交制作"),
            ("/question", "查看云端提问与草拟回复"),
            ("/reply [文本]", "回复云端提问（不带文本则发送草拟回复）"),
            ("/watch", "继续监控云端进展"),
            ("/collect [event_id] [索引]", "下载成片并做 ffprobe/抽帧验收"),
            ("/revise <修改要求>", "在原会话提交修改要求，产出下一版"),
            ("/continue", "从中止处继续跑管线"),
            ("/model", "显示当前 LLM 模型"),
            ("/quit", "退出（云端会话继续，可 resume）"),
        ]:
            table.add_row(cmd, desc)
        self.console.print(table)
        self.console.print("[dim]自由文本 = 与 agent 大脑对话（问进展、讨论素材与风格）[/]")

    def cmd_status(self, args):
        job = self.job
        index = STAGES.index(job.stage) if job.stage in STAGES else -1
        marks = []
        for i, stage in enumerate(STAGES):
            label = STAGE_LABELS[stage]
            if i < index:
                marks.append(f"[green]✓{label}[/]")
            elif i == index:
                marks.append(f"[bold yellow]▶{label}[/]")
            else:
                marks.append(f"[dim]{label}[/]")
        style = job.style or {}
        lines = [
            " → ".join(marks),
            f"主题：{job.topic}　受众：{job.audience or '未指定'}",
            f"风格：[bold]{style.get('name', '未定')}[/]（{style.get('origin', '')}）"
            + (f"　理由：{style.get('reason')}" if style.get("reason") else ""),
            f"会话：{job.session_id or '未创建'}　已提交事件：{len(job.submitted_events)}",
            f"材料：本地 {len(job.materials)} 件 · 搜索事实 {len(job.facts)} 条"
            + ("　提炼：✓" if job.facts_summary else ""),
            f"输出：{', '.join(o['path'] for o in job.outputs) or '无'}",
        ]
        if job.pending_question:
            lines.append("[yellow]⚠ 云端有待回复提问（/question）[/]")
        if job.video_choice:
            lines.append(f"[cyan]🎬 成片候选：event {job.video_choice['event_id']}"
                         f" index {job.video_choice['url_index']}（/collect）[/]")
        if self.busy():
            lines.append("[dim]管线运行中（Esc 中止当前步骤）[/]")
        self.console.print(Panel("\n".join(lines), title=f"kva · {job.job_id}",
                                 border_style="cyan"))

    def cmd_events(self, args):
        n = int(args[0]) if args and args[0].isdigit() else 20
        table = Table(box=None, pad_edge=False, expand=True)
        table.add_column(style="dim", width=8)
        table.add_column(width=7)
        table.add_column(overflow="fold")
        for record in self.log.tail(n):
            stamp = time.strftime("%H:%M:%S", time.localtime(record.get("ts", 0)))
            kind = record.get("kind", "")
            table.add_row(stamp, f"[{STAGE_COLORS.get(kind, 'white')}]{kind}[/]",
                          record.get("summary", "")[:160])
        self.console.print(table)

    def cmd_search(self, args):
        if not args:
            self.say("[red]用法：/search <关键词>[/]")
            return
        self.spawn(self.pipeline.gather_more, " ".join(args))

    def cmd_add(self, args):
        if not args:
            self.say("[red]用法：/add <路径> [image|video|document][/]")
            return
        if self.busy():
            self.say("[yellow]管线运行中，Esc 中止后再添加素材[/]")
            return
        path = Path(args[0]).expanduser()
        kind = args[1] if len(args) > 1 else TYPE_BY_EXT.get(path.suffix.lower())
        if kind not in ("image", "video", "document"):
            self.say(f"[red]无法识别类型：{path.suffix}（支持 pdf/png/jpg/mp4/mov/avi）[/]")
            return
        try:
            info = self.skill.inspect_attachment(path, kind)
        except (ValueError, RuntimeError) as error:
            self.say(f"[red]素材校验失败：{self.skill.redact(str(error))}[/]")
            return
        if self.job.add_material(info):
            self.log.append("upload", f"material registered: {path.name}", type=kind,
                            bytes=info.get("bytes"))
            self.say(f"[green]✓ 已登记素材 {path.name}（{kind}，{info['bytes']} 字节；"
                     f"提交制作时上传）[/]")
            if self.job.session_id:
                self.say("[yellow]注意：会话已创建，本版提交后新增素材需 /revise 说明[/]")
        else:
            self.say("[dim]素材已在清单中（按内容去重）[/]")

    def cmd_facts(self, args):
        if not self.job.facts and not self.job.facts_summary:
            self.say("[dim]尚无搜集材料[/]")
            return
        for i, fact in enumerate(self.job.facts, 1):
            self.console.print(f"[dim]{i}.[/] {fact['source']} [dim]({len(fact['text'])} 字)[/]")
        if self.job.facts_summary:
            self.console.print(Panel(Markdown(self.job.facts_summary), title="事实要点",
                                     border_style="green"))

    def cmd_draft(self, args):
        if args:
            self.spawn(self.pipeline.revise_draft, " ".join(args))
            return
        if not self.job.draft:
            self.say("[dim]草稿尚未生成[/]")
            return
        self.console.print(Panel(Markdown(self.job.draft), title="制作要求草稿",
                                 border_style="yellow"))

    def cmd_style(self, args):
        if not args:
            table = Table(title="风格预设（/style <名> 切换；/style custom <描述> 自定义）")
            table.add_column("风格", style="cyan")
            table.add_column("说明", overflow="fold")
            for preset in styles_mod.all_styles():
                mark = "●" if (self.job.style or {}).get("name") == preset["name"] else " "
                table.add_row(f"{mark} {preset['name']}", preset["description"])
            self.console.print(table)
            return
        if self.busy():
            self.say("[yellow]管线运行中，Esc 中止后再换风格[/]")
            return
        if args[0].lower() == "custom":
            if len(args) < 2:
                self.say("[red]用法：/style custom <风格描述>[/]")
                return
            style = styles_mod.custom_style(" ".join(args[1:]))
            style["origin"] = "custom"
        else:
            style = styles_mod.find_style(" ".join(args))
            if not style:
                self.say(f"[red]未找到风格：{' '.join(args)}（/style 查看预设，"
                         f"或 /style custom <描述>）[/]")
                return
            style["origin"] = "user"
        self.job.style = style
        self.job.save()
        self.log.append("user", f"style set: {style['name']}", origin=style.get("origin"))
        self.say(f"[green]✓ 风格已设为 {style['name']}[/]")
        if self.job.stage in ("draft", "confirm"):
            self.job.set_stage("draft")
            self.spawn(self.pipeline.run)

    def cmd_confirm(self, args):
        if self.job.stage != "confirm":
            self.say(f"[red]当前不在确认阶段（stage={self.job.stage}）[/]")
            return
        self.spawn(self.pipeline.confirm_draft)

    def cmd_question(self, args):
        question = self.job.pending_question
        if not question:
            self.say("[dim]当前没有待回复的云端提问[/]")
            return
        self.console.print(Panel(
            f"[bold]云端消息[/]（event {question.get('event_id')}）：\n{question.get('text', '')}\n\n"
            f"[bold]草拟回复[/]{'（含 NEEDS_USER 标注，需你定夺）' if question.get('needs_user') else ''}：\n"
            f"[cyan]{question.get('draft_reply', '')}[/]\n\n"
            f"[dim]/reply 直接发送草拟回复；/reply <文本> 发送你的回复[/]",
            title="待回复", border_style="yellow"))

    def cmd_reply(self, args):
        if not self.job.pending_question:
            self.say("[red]没有待回复的提问[/]")
            return
        self.spawn(self.pipeline.reply_question, " ".join(args) or None)

    def cmd_watch(self, args):
        if self.job.stage not in ("monitor", "collect"):
            self.say(f"[red]当前阶段无法监控（stage={self.job.stage}）[/]")
            return
        if self.job.stage == "collect" and not self.job.video_choice:
            self.job.set_stage("monitor")
        self.spawn(self.pipeline.run)

    def cmd_collect(self, args):
        if args:
            if not self.job.session_id:
                self.say("[red]会话未创建[/]")
                return
            choice = {"event_id": args[0], "url_index": int(args[1]) if len(args) > 1 else 0}
            self.job.video_choice = choice
            self.job.save()
        if not self.job.video_choice:
            self.say("[red]没有成片候选；等 /watch 检出或手动指定 event_id[/]")
            return
        self.job.set_stage("collect")
        self.spawn(self.pipeline.run)

    def cmd_revise(self, args):
        if not args:
            self.say("[red]用法：/revise <修改要求>[/]")
            return
        if not self.job.session_id:
            self.say("[red]会话未创建，无法修改[/]")
            return
        self.spawn(self.pipeline.revise_video, " ".join(args))

    def cmd_continue(self, args):
        if self.job.stage in ("confirm",):
            self._announce_stop("waiting_confirm")
            return
        self.spawn(self.pipeline.run)

    def cmd_model(self, args):
        try:
            self.say(f"LLM 模型：[cyan]{self.brain.resolve_model()}[/]")
        except brain_mod.BrainError as error:
            self.say(f"[red]{error}[/]")

    def cmd_quit(self, args):
        self.exit_requested = True
        self._cancel("quit")
        self.session.app.exit()

    # --- free chat ---

    def _free_chat(self, text: str):
        if self.busy():
            self.say("[yellow]管线运行中；Esc 中止后再聊，或用 /status 查看进展[/]")
            return
        job = self.job
        brief = (f"主题《{job.topic}》；阶段={job.stage}；风格={job.style.get('name', '未定')}；"
                 f"session={job.session_id or '未创建'}；本地素材{len(job.materials)}件；"
                 f"搜索材料{len(job.facts)}条；输出{len(job.outputs)}个")
        try:
            reply = brain_mod.free_chat(self.brain, brief, self.chat_history, text)
        except brain_mod.BrainError as error:
            self.say(f"[red]LLM 错误：{error}[/]")
            return
        self.chat_history.append({"role": "user", "content": text})
        self.chat_history.append({"role": "assistant", "content": reply})
        self.log.append("llm", "free chat", chars=len(reply))
        self.console.print(Markdown(reply))
