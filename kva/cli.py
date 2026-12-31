"""CLI entry: kva new / resume / status / models / self-test.

Cross-platform (Windows/Linux/macOS): platform-appropriate default state dir,
UTF-8 console reconfiguration, pathlib everywhere. External requirement:
ffmpeg/ffprobe on PATH (needed for collect and video/image inspection).
"""
import argparse
import os
import sys
from pathlib import Path

from . import brain as brain_mod
from . import styles as styles_mod
from .events import EventLog
from .job import Job, make_job_id
from .pipeline import Pipeline
from .skill import Skill
from .tui import TYPE_BY_EXT, TUI


def _force_utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def default_data_root() -> Path:
    override = os.getenv("KVA_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "kva"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "kva"
    return Path(os.getenv("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "kva"


def _check_ffmpeg(warn_only=True):
    import shutil
    missing = [tool for tool in ("ffmpeg", "ffprobe") if not shutil.which(tool)]
    if not missing:
        return
    hint = {"win32": "winget install Gyan.FFmpeg",
            "darwin": "brew install ffmpeg"}.get(sys.platform, "apt install ffmpeg")
    message = f"缺少 {'/'.join(missing)}（下载验收需要）；安装示例：{hint}"
    if warn_only:
        print(f"[warn] {message}")
    else:
        raise SystemExit(message)


def _latest_pointer() -> Path:
    return default_data_root() / "latest.txt"


def _build_runtime(job: Job, model: str = None):
    skill = Skill(job.state_dir)
    brain = brain_mod.Brain(model=model)
    log = EventLog(job.state_dir / "events.jsonl")
    pipeline = Pipeline(job, skill, brain, log, notify=None)  # notify bound below
    tui = TUI(job, skill, brain, log, pipeline)
    pipeline.notify = tui.notify
    return tui


def cmd_new(args) -> int:
    _check_ffmpeg()
    job_id = make_job_id(args.topic)
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else (
        default_data_root() / job_id)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    job = Job(state_dir, args.topic, title=args.title, job_id=job_id,
              audience=args.audience or "")
    if args.style:
        style = styles_mod.find_style(args.style)
        if not style:
            raise SystemExit(f"未知风格：{args.style}（可选：{'、'.join(styles_mod.style_names())}"
                             f"；自定义用 --style-custom）")
        job.style = {**style, "origin": "user"}
    elif args.style_custom:
        job.style = {**styles_mod.custom_style(args.style_custom), "origin": "custom"}
    skill = Skill(state_dir)
    for raw in args.materials or []:
        path = Path(raw).expanduser()
        kind = TYPE_BY_EXT.get(path.suffix.lower())
        if not kind:
            raise SystemExit(f"无法识别素材类型：{path}（支持 pdf/png/jpg/mp4/mov/avi）")
        job.add_material(skill.inspect_attachment(path, kind))
    job.save()
    _latest_pointer().parent.mkdir(parents=True, exist_ok=True)
    _latest_pointer().write_text(str(state_dir), encoding="utf-8")
    tui = _build_runtime(job, model=args.model)
    tui.run()
    return 0


def cmd_resume(args) -> int:
    state_dir = args.state_dir
    if not state_dir:
        pointer = _latest_pointer()
        if not pointer.is_file():
            raise SystemExit("没有可续跑的作业；用 kva new 创建，或 --state-dir 指定")
        state_dir = pointer.read_text(encoding="utf-8").strip()
    state_dir = Path(state_dir).expanduser()
    if not (state_dir / "job.json").is_file():
        raise SystemExit(f"状态目录无效：{state_dir}")
    job = Job.load(state_dir)
    tui = _build_runtime(job, model=args.model)
    tui.run()
    return 0


def cmd_status(args) -> int:
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else Path(
        _latest_pointer().read_text(encoding="utf-8").strip())
    job = Job.load(state_dir)
    from rich.console import Console
    console = Console()
    skill = Skill(state_dir)
    log = EventLog(state_dir / "events.jsonl")
    brain = brain_mod.Brain()
    pipeline = Pipeline(job, skill, brain, log, notify=lambda *a: None)
    tui = TUI(job, skill, brain, log, pipeline)
    tui.cmd_status([])
    tui.cmd_events([str(args.events)])
    return 0


def cmd_models(args) -> int:
    brain = brain_mod.Brain()
    for model in brain.list_models():
        print(model)
    return 0


def cmd_self_test(args) -> int:
    """Offline checks: skill client self-test + local modules. No cloud calls."""
    import json
    import tempfile
    from .skill import load_client_module
    results = {}
    skill_mod = load_client_module()
    results["skill_self_test"] = skill_mod.self_test()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        log = EventLog(root / "events.jsonl")
        log.append("system", "hello")
        assert log.tail(1)[0]["summary"] == "hello"
        job = Job(root / "job", "守株待兔")
        job.style = {"name": "水墨国风"}
        job.save()
        loaded = Job.load(root / "job")
        assert loaded.topic == "守株待兔" and loaded.style["name"] == "水墨国风"
        assert loaded.next_event_id("initial") == "evt_initial_v1"
        assert styles_mod.find_style("stickman")["name"] == "火柴人"
        assert styles_mod.find_style("水墨")["name"] == "水墨国风"
        results["local_modules"] = "passed"
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    _force_utf8_stdio()
    from . import __version__
    parser = argparse.ArgumentParser(
        prog="kva", description="知识视频独立 Agent（火山方舟知识视频 skill 的编排器）")
    parser.add_argument("--version", action="version", version=f"kva {__version__}")
    parser.add_argument("--model", help="覆盖 LLM 模型（默认 KVA_MODEL 或自动选择）")
    sub = parser.add_subparsers(dest="command", required=True)

    new = sub.add_parser("new", help="创建新作业并进入交互 REPL")
    new.add_argument("topic", help="视频主题，如：守株待兔")
    new.add_argument("--title", help="会话标题（默认同主题）")
    new.add_argument("--audience", help="受众，如：小学生")
    new.add_argument("--style", help="风格预设名，如：水墨国风/火柴人/漫画")
    new.add_argument("--style-custom", dest="style_custom", help="自定义风格描述")
    new.add_argument("--materials", nargs="*", help="本地素材路径（pdf/png/jpg/mp4/mov/avi）")
    new.add_argument("--state-dir", dest="state_dir", help="状态目录（默认平台数据目录下）")
    new.set_defaults(handler=cmd_new)

    resume = sub.add_parser("resume", help="续跑已有作业（默认最近一次）")
    resume.add_argument("--state-dir", dest="state_dir")
    resume.set_defaults(handler=cmd_resume)

    status = sub.add_parser("status", help="非交互查看作业面板与事件")
    status.add_argument("--state-dir", dest="state_dir")
    status.add_argument("--events", type=int, default=15)
    status.set_defaults(handler=cmd_status)

    models = sub.add_parser("models", help="列出 ARK 可用 LLM 模型")
    models.set_defaults(handler=cmd_models)

    selftest = sub.add_parser("self-test", help="离线自测（不调用云端）")
    selftest.set_defaults(handler=cmd_self_test)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except brain_mod.BrainError as error:
        print(f"[error] {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
