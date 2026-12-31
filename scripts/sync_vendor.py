#!/usr/bin/env python3
"""Refresh kva/_vendor from the installed skill; run before release builds.

Usage: python3 scripts/sync_vendor.py [SKILL_ROOT]
Verifies the vendored client passes its offline self-test after copying.
"""
import hashlib
import shutil
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
VENDOR = PROJECT / "kva" / "_vendor"
DEFAULT_ROOT = Path.home() / ".claude" / "skills" / "knowledge-video-agent"
FILES = {
    "scripts/knowledge_video_client_v1.py": "knowledge_video_client_v1.py",
    "assets/knowledge_video_prompt_v1.md": "knowledge_video_prompt_v1.md",
}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def main() -> int:
    root = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else DEFAULT_ROOT
    if not root.is_dir():
        print(f"skill root not found: {root}", file=sys.stderr)
        return 1
    VENDOR.mkdir(parents=True, exist_ok=True)
    for rel, name in FILES.items():
        src = root / rel
        if not src.is_file():
            print(f"missing in skill root: {rel}", file=sys.stderr)
            return 1
        dst = VENDOR / name
        shutil.copyfile(src, dst)
        print(f"vendored {name}  sha256:{sha(dst)}  ({src})")
    (VENDOR / "SYNC_INFO.txt").write_text(
        f"source: {root}\nclient_sha256_16: {sha(VENDOR / FILES['scripts/knowledge_video_client_v1.py'])}\n",
        encoding="utf-8")

    sys.path.insert(0, str(PROJECT))
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "vendored_check", VENDOR / "knowledge_video_client_v1.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.self_test()
    print("vendored client self-test:", result)
    return 0 if result.get("self_test") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
