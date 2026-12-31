#!/usr/bin/env python3
"""Volcano Engine CN Knowledge Video client; plan/self-test never call the cloud."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_BASE = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_ENV = "/Users/bytedance/Trae/20261008_通用/0-VolcanoEngine.env"
MAX_FILE_BYTES = 128 * 1024 * 1024  # Client policy, not an official quota.
ACTIVE_SECRET = None


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


def digest(value):
    return hashlib.sha256(wire(value)).hexdigest()


def safe_id(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value):
        raise ValueError("ID must use letters, digits, hyphens or underscores")
    return value


def secret():
    if os.environ.get("ARK_API_KEY"):
        return os.environ["ARK_API_KEY"]
    region, section = None, None
    path = Path(os.getenv("ARK_ENV_FILE", DEFAULT_ENV))
    if not path.is_file():
        raise ValueError("Set ARK_API_KEY or an authorized ARK_ENV_FILE")
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("#"):
            header = re.match(r"^(#+)\s*(.*?)\s*$", line.strip())
            if len(header[1]) == 1:
                region, section = header[2], None
            else:
                section = header[2]
            continue
        match = re.match(r"\s*(?:export\s+)?(ARK_API_KEY|APIkey)\s*=\s*(.+?)\s*$", line)
        if match and (match[1] == "ARK_API_KEY" or (
                region in ("火山引擎", "VolcanoEngine") and section in ("方舟Ark", "Ark"))):
            value = match[2].strip("'\"")
            if value:
                return value
    raise ValueError("No domestic Ark API Key in the authorized environment file")


def private_save(root, name, value, exclusive=False):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    path = root / name
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(wire(value))
    path.chmod(0o600)
    return path


def redact(text):
    text = re.sub(r"(https://[^\s<>`\"()?#]+)\?[^\s<>`\"()]*", r"\1?[redacted]", str(text))
    key = ACTIVE_SECRET or os.environ.get("ARK_API_KEY")
    return text.replace(key, "[redacted]") if key else text


def validate_url(url, resolve=True):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("A public HTTPS URL without userinfo is required")
    if resolve:
        addresses = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ValueError("Non-public network address rejected")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("API redirects are not allowed")


class Client:
    def __init__(self, root):
        self.root = Path(root)
        self.base = os.getenv("ARK_BASE_URL", DEFAULT_BASE).rstrip("/")
        validate_url(self.base, resolve=False)
        if urllib.parse.urlsplit(self.base).hostname.endswith("bytepluses.com"):
            raise ValueError("Use the domestic Ark endpoint, not BytePlus")

    def request(self, method, path, data=None, content_type="application/json"):
        global ACTIVE_SECRET
        ACTIVE_SECRET = secret()
        raw = data if isinstance(data, bytes) else (None if data is None else wire(data))
        req = urllib.request.Request(self.base + path, raw, method=method, headers={
            "Authorization": "Bearer " + ACTIVE_SECRET, "Content-Type": content_type})
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=90) as response:
                return {"http": response.status, "body": json.load(response),
                        "request_id": response.headers.get("X-Request-Id")}
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"unparsed_error": True}
            return {"http": error.code, "body": body,
                    "retry_after": error.headers.get("Retry-After"),
                    "request_id": error.headers.get("X-Request-Id")}
        except (urllib.error.URLError, TimeoutError, OSError):
            raise RuntimeError("Network outcome uncertain; reconcile private attempt and remote history") from None

    def guarded(self, name, identity, action):
        attempt = self.root / (name + "_attempt_v1.json")
        receipt = self.root / (name + "_receipt_v1.json")
        if attempt.exists():
            if json.loads(attempt.read_text(encoding="utf-8"))["sha256"] != digest(identity):
                raise ValueError("ID already used with different input")
            if receipt.exists():
                saved = json.loads(receipt.read_text(encoding="utf-8"))
                saved["reused_local_receipt"] = True
                return saved
            raise RuntimeError("Previous outcome uncertain; reconcile before another submission")
        private_save(self.root, attempt.name, {"sha256": digest(identity), "input": identity}, exclusive=True)
        result = action()
        # 5xx can follow a completed mutation; never treat it as safe to resubmit.
        if result["http"] >= 500 or 300 <= result["http"] < 400:
            private_save(self.root, name + "_uncertain_v1.json", result)
            raise RuntimeError("Server outcome uncertain; inspect history before any further mutation")
        private_save(self.root, receipt.name, result)
        return result

    def create(self, job, title):
        safe_id(job)
        if not title.strip() or len(title.encode("utf-8")) > 255:
            raise ValueError("Session title must be nonempty and at most 255 UTF-8 bytes")
        payload = {"scene": "knowledge-video", "title": title,
                   "tags": [{"key": "client_job_id", "value": job}]}
        return self.guarded("create_" + job, payload, lambda: self.request("POST", "/sessions", payload))

    def status(self, session):
        safe_id(session)
        result = self.request("GET", "/sessions/" + session)
        private_save(self.root, session + "_status_v1.json", result)
        return result

    def upload(self, attachment):
        path = Path(attachment["path"])
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != attachment["sha256"]:
            raise ValueError("Attachment changed after planning")
        boundary = "kv" + uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"purpose\"\r\n\r\nagent\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\""
                f"attachment{path.suffix.lower()}\"\r\nContent-Type: {attachment['mime_type']}\r\n\r\n").encode()
        result = self.request("POST", "/files", body + raw + f"\r\n--{boundary}--\r\n".encode(),
                              "multipart/form-data; boundary=" + boundary)
        private_save(self.root, "upload_" + attachment["sha256"] + "_v1.json", result)
        if not 200 <= result["http"] < 300:
            raise RuntimeError("File upload not accepted; inspect private upload receipt")
        file_id = result.get("body", {}).get("id")
        if not file_id:
            raise RuntimeError("Upload response has no file ID")
        for _ in range(12):
            metadata = self.request("GET", "/files/" + urllib.parse.quote(file_id, safe=""))
            private_save(self.root, "file_" + safe_id(file_id) + "_v1.json", metadata)
            item = metadata.get("body", {})
            if metadata["http"] == 200 and item.get("status") == "active":
                if item.get("bytes") != len(raw):
                    raise RuntimeError("Uploaded byte count does not match original")
                if isinstance(item.get("expire_at"), (int, float)) and item["expire_at"] <= time.time():
                    raise RuntimeError("Uploaded file has expired")
                validate_url(item.get("download_url", ""))
                return item["download_url"]
            if metadata["http"] != 200 or item.get("status") in ("error", "expired", "deleted"):
                raise RuntimeError("Uploaded file not active; inspect private metadata")
            time.sleep(5)
        raise RuntimeError("File activation wait limit reached; reconcile uploaded file before continuing")

    def submit(self, session, event, text, attachments):
        safe_id(session)
        safe_id(event)
        if not isinstance(text, str) or not text.strip() or len(text) > 32000:
            raise ValueError("Text must contain 1–32000 Unicode characters")
        if len(attachments) > 19:
            raise ValueError("At most 20 content blocks including the required text")
        identity = {"session": session, "id": event, "text": text, "attachments": attachments}

        def send():
            content = [{"type": "text", "text": text}]
            for attachment in attachments:
                content.append({"type": attachment["type"], "source": {
                    "type": "url", "url": self.upload(attachment)}})
            payload = {"events": [{"id": event, "type": "user.message", "content": content}]}
            private_save(self.root, session + "_" + event + "_payload_v1.json", payload)
            return self.request("POST", "/sessions/" + session + "/events", payload)
        return self.guarded(session + "_" + event, identity, send)

    def history(self, session):
        safe_id(session)
        page, visited, collected = None, set(), {}
        for _ in range(100):
            query = [("types", "agent.message"), ("types", "session.status_idle"),
                     ("order", "desc"), ("limit", "20")]
            if page:
                query.append(("page", page))
            result = self.request("GET", "/sessions/" + session + "/events?" + urllib.parse.urlencode(query))
            private_save(self.root, session + "_history_page_" + str(len(visited)) + "_v1.json", result)
            if result["http"] != 200:
                return result
            body = result.get("body", {})
            data = body.get("data", []) if isinstance(body, dict) else body
            items = data if isinstance(data, list) else (
                data.get("events", data.get("items", [])) if isinstance(data, dict) else [])
            for index, item in enumerate(items or []):
                if isinstance(item, dict):
                    collected.setdefault(item.get("id") or f"anonymous_{len(visited)}_{index}", item)
            next_page = body.get("next_page") if isinstance(body, dict) else None
            if isinstance(data, dict):
                next_page = data.get("next_page", next_page)
            if not next_page or next_page in visited:
                complete = not next_page
                break
            visited.add(next_page)
            page = next_page
        else:
            complete = False
        result = {"http": 200, "body": {"data": list(collected.values()), "pagination_complete": complete}}
        private_save(self.root, session + "_history_v1.json", result)
        return result


def event_text(event):
    content = event.get("content") or []
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return content.get("text", "")
    return "\n".join(str(item.get("text", "")) for item in content if isinstance(item, dict))


def video_urls(event):
    if event.get("type") != "agent.message":
        return []
    text = event_text(event)
    found = []
    for label, url in re.findall(r"\[([^\]]+)\]\((https://[^\s<>`\"]+)\)", text):
        if re.search(r"mp4|download.*video|video.*download|下载.*视频|视频.*下载|下载.*成片", label, re.I):
            found.append(url)
    for url in re.findall(r"https://[^\s<>`\"()]+", text):
        url = url.rstrip(".,，。;")
        if urllib.parse.urlsplit(url).path.lower().endswith(".mp4"):
            found.append(url)
    return list(dict.fromkeys(found))


def inspect(path, kind):
    path = Path(path).resolve()
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_FILE_BYTES:
        raise ValueError("Attachment missing, empty or exceeds 128 MiB client policy")
    with path.open("rb") as stream:
        magic = stream.read(1024)
    mime = None
    if kind == "image":
        mime = "image/png" if magic.startswith(b"\x89PNG\r\n\x1a\n") else (
            "image/jpeg" if magic.startswith(b"\xff\xd8\xff") else None)
    elif kind == "document":
        mime = "application/pdf" if path.suffix.lower() == ".pdf" and b"%PDF-" in magic else None
    elif kind == "video":
        if magic[4:8] == b"ftyp":
            mime = "video/quicktime" if magic[8:12] == b"qt  " else "video/mp4"
        elif magic[:4] == b"RIFF" and magic[8:12] == b"AVI ":
            mime = "video/x-msvideo"
    if not mime:
        raise ValueError("Use actual PNG/JPEG, PDF or MP4/MOV/AVI matching attachment type")
    info = {"type": kind, "path": str(path), "bytes": path.stat().st_size, "mime_type": mime}
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    info["sha256"] = hasher.hexdigest()
    if kind in ("image", "video"):
        probe = probe_media(path)
        visual = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), {})
        if not visual.get("width") or not visual.get("height"):
            raise ValueError("Attachment has no readable visual stream")
        info.update(width=visual["width"], height=visual["height"])
        if kind == "video":
            info["duration_s"] = float(probe.get("format", {}).get("duration", 0))
            if info["duration_s"] <= 0:
                raise ValueError("Video has no positive duration")
    return info


def probe_media(path):
    if not shutil.which("ffprobe"):
        raise ValueError("Install ffprobe to validate visual media")
    result = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                             "-of", "json", str(path)], capture_output=True, text=True)
    if result.returncode:
        raise ValueError("ffprobe could not read media")
    return json.loads(result.stdout)


def prepare(prompt_file, manifest_file):
    text = Path(prompt_file).read_text(encoding="utf-8")
    if not text.strip() or len(text) > 32000:
        raise ValueError("Text must contain 1–32000 Unicode characters")
    attachments = []
    if manifest_file:
        path = Path(manifest_file).resolve()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        items = manifest.get("attachments") if isinstance(manifest, dict) else None
        if not isinstance(items, list):
            raise ValueError("Manifest needs an attachments list")
        if len(items) > 19:
            raise ValueError("At most 19 attachments with one text block")
        if manifest.get("stage") == "draft_preview_only":
            raise ValueError("Adopt draft references before submission")
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise ValueError("Attachment needs a local path")
            if "://" in item["path"]:
                raise ValueError("Manifest accepts original local files, not hosted URLs")
            attachments.append(inspect(path.parent / item["path"], item.get("type")))
    return text, attachments


def public_history(result):
    if result["http"] != 200:
        return {k: result.get(k) for k in ("http", "request_id", "retry_after")}
    return {"http": 200, "pagination_complete": result["body"]["pagination_complete"], "events": [
        {"id": e.get("id"), "type": e.get("type"), "processed_at": e.get("processed_at"),
         "text": redact(event_text(e)), "stop_reason": redact(e.get("stop_reason", {})),
         "video_candidates": len(video_urls(e))} for e in result["body"]["data"]]}

def public_receipt(raw):
    result = {k: raw.get(k) for k in ("http", "request_id", "retry_after", "reused_local_receipt")}
    body = raw.get("body")
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", code):
        result["error_code"] = code
    return result


def watch(client, session, timeout):
    deadline, seen = time.monotonic() + timeout, {}
    while time.monotonic() < deadline:
        result = client.history(session)
        if result["http"] == 429:
            try:
                delay = min(60, max(5, float(result.get("retry_after") or 20)))
            except ValueError:
                delay = 20
        elif result["http"] != 200:
            return public_history(result)
        else:
            events = result["body"]["data"]
            for event in sorted(events, key=lambda e: str(e.get("processed_at") or "")):
                key = event.get("id") or digest(event)
                if seen.get(key) != digest(event):
                    print(json.dumps(public_history({"http": 200, "body": {
                        "data": [event], "pagination_complete": result["body"]["pagination_complete"]}}),
                        ensure_ascii=False), flush=True)
                    seen[key] = digest(event)
                stop = event.get("stop_reason") or {}
                if isinstance(stop, dict) and stop.get("type") == "retries_exhausted":
                    return {"status": "failed", "session_id": session}
            if any(video_urls(e) for e in events):
                return {"status": "video_candidate_requires_review", "session_id": session}
            if events and events[0].get("type") == "session.status_idle":
                state = client.status(session)
                if state["http"] != 200:
                    return public_receipt(state)
                status = state.get("body", {}).get("status")
                if status in ("failed", "terminated"):
                    return {"status": "failed", "remote_status": status, "session_id": session}
                if status == "idle":
                    return {"status": "idle_requires_review", "session_id": session}
            delay = 20
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
    return {"status": "wait_limit_reached", "session_id": session}


def collect(client, session, event_id, index, output, min_duration):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise ValueError("Install ffmpeg and ffprobe before collection")
    result = client.history(session)
    if result["http"] != 200:
        raise RuntimeError("History unavailable; no download attempted")
    event = next((e for e in result["body"]["data"] if e.get("id") == event_id), None)
    urls = video_urls(event or {})
    if not 0 <= index < len(urls):
        raise ValueError("Selected Agent event or video URL index not found")
    url = urls[index]
    validate_url(url)

    class PublicRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            validate_url(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    output = Path(output).resolve()
    if output.suffix.lower() != ".mp4" or not re.search(r"_v[0-9]+$", output.stem):
        raise ValueError("Use a versioned filename such as knowledge_video_v1.mp4")
    report = output.with_name(output.stem + "_verification_v1.json")
    frames = output.parent / "review" / output.stem
    if output.exists() or report.exists() or frames.exists():
        raise ValueError("Output or verification artifacts exist; choose a new version")
    output.parent.mkdir(parents=True, exist_ok=True)
    # No Ark Authorization in this independent opener.
    with output.open("xb") as dest:
        with urllib.request.build_opener(PublicRedirect()).open(url, timeout=90) as source:
            shutil.copyfileobj(source, dest, length=1024 * 1024)
    probe = probe_media(output)
    duration = float(probe.get("format", {}).get("duration", 0))
    streams = probe.get("streams", [])
    visual = next((s for s in streams if s.get("codec_type") == "video"), {})
    decode = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(output),
                             "-f", "null", "-"], capture_output=True)
    frames.mkdir(parents=True)
    frame_paths, frame_ok = [], True
    for number, fraction in enumerate((0.1, 0.5, 0.9), 1):
        target = frames / f"frame_{number:02d}_v1.jpg"
        extracted = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(duration * fraction),
                                    "-i", str(output), "-frames:v", "1", str(target)], capture_output=True)
        frame_ok &= extracted.returncode == 0 and target.is_file() and target.stat().st_size > 0
        frame_paths.append(str(target))
    passed = bool(visual.get("width") and visual.get("height") and duration > 0 and
                  duration >= min_duration and decode.returncode == 0 and frame_ok)
    verification = {"path": str(output), "bytes": output.stat().st_size, "duration_s": duration,
                    "width": visual.get("width"), "height": visual.get("height"),
                    "frame_rate": visual.get("avg_frame_rate"), "frame_count": visual.get("nb_frames"),
                    "has_audio": any(s.get("codec_type") == "audio" for s in streams),
                    "full_decode_passed": decode.returncode == 0, "frame_paths": frame_paths,
                    "basic_checks_passed": passed, "content_review_required": True,
                    "session_id": session, "agent_event_id": event_id, "url_index": index}
    report.write_bytes(wire(verification))
    if not passed:
        raise RuntimeError("Basic media checks failed; retain output and verification report for review")
    return verification


def self_test():
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        client = Client(root / "private")
        client.request = lambda *a, **k: {"http": 200, "body": {"id": "sesn_test"}}
        assert client.create("job_v1", "test")["body"]["id"] == "sesn_test"
        assert client.create("job_v1", "test")["reused_local_receipt"]
        try:
            client.create("job_v1", "changed")
            raise AssertionError("Changed input accepted")
        except ValueError:
            pass
        for title in ("", "中" * 86):
            try:
                client.create("bad_title_v1", title)
                raise AssertionError("Invalid title accepted")
            except ValueError:
                pass
        for text, attachments in (("", []), ("x" * 32001, []), ("x", [{}] * 20)):
            try:
                client.submit("sesn_test", "invalid_event_v1", text, attachments)
                raise AssertionError("Invalid content accepted")
            except ValueError:
                pass
        client.request = lambda *a, **k: {"http": 503, "body": {}}
        for _ in range(2):
            try:
                client.create("unknown_v1", "test")
                raise AssertionError("Unknown mutation replayed")
            except RuntimeError:
                pass
        responses = iter([
            {"http": 200, "body": {"data": [{"id": "e1", "type": "agent.message"}], "next_page": "p2"}},
            {"http": 200, "body": {"data": [{"id": "e1"}, {"id": "e2"}]}}])
        client.request = lambda *a, **k: next(responses)
        history = client.history("sesn_test")
        assert history["body"]["pagination_complete"] and len(history["body"]["data"]) == 2
        event = {"type": "agent.message", "content": [{"type": "text",
                 "text": "[下载视频](https://example.com/final.mp4?secret=hidden)"}]}
        assert len(video_urls(event)) == 1 and "hidden" not in redact(event_text(event))
        assert not video_urls({"type": "user.message", "content": event["content"]})
        (root / "source_v1.pdf").write_bytes(b"%PDF-1.7\n%%EOF")
        assert inspect(root / "source_v1.pdf", "document")["mime_type"] == "application/pdf"
        attachment = inspect(root / "source_v1.pdf", "document")
        calls = []

        def mock_upload(method, path, data=None, content_type="application/json"):
            calls.append((method, path, data, content_type))
            if method == "POST" and path == "/files":
                assert b'name="purpose"\r\n\r\nagent' in data and b"%PDF-1.7" in data
                return {"http": 200, "body": {"id": "file_test"}}
            if method == "GET":
                return {"http": 200, "body": {"id": "file_test", "status": "active",
                        "bytes": attachment["bytes"], "expire_at": time.time() + 3600,
                        "download_url": "https://example.com/source.pdf?signature=test"}}
            assert len(data["events"]) == 1
            assert data["events"][0]["content"][1]["type"] == "document"
            assert data["events"][0]["content"][1]["source"]["type"] == "url"
            return {"http": 200, "body": {}}
        client.request = mock_upload
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]):
            assert client.submit("sesn_test", "evt_pdf_v1", "Explain the PDF", [attachment])["http"] == 200
            assert client.submit("sesn_test", "evt_pdf_v1", "Explain the PDF", [attachment])["reused_local_receipt"]
        assert len(calls) == 3
        (root / "model_v1.blend").write_bytes(b"BLENDER-v300")
        try:
            inspect(root / "model_v1.blend", "document")
            raise AssertionError("3D file accepted")
        except ValueError:
            pass
        env = root / "env"
        env.write_text("#火山引擎\n##方舟Ark\nAPIkey=cn_test\n##豆包语音\nAPIkey=wrong\n"
                       "#BytePlus\n##ModelArk\nAPIkey=byteplus_wrong", encoding="utf-8")
        with patch.dict(os.environ, {"ARK_ENV_FILE": str(env), "ARK_API_KEY": ""}):
            assert secret() == "cn_test"
        env.write_text("#火山引擎\n##豆包语音\nAPIkey=wrong\n#BytePlus\n##ModelArk\nAPIkey=wrong2",
                       encoding="utf-8")
        with patch.dict(os.environ, {"ARK_ENV_FILE": str(env), "ARK_API_KEY": ""}):
            try:
                secret()
                raise AssertionError("Non-CN credential accepted")
            except ValueError:
                pass
        assert Client(root / "private").base == DEFAULT_BASE
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]):
            try:
                validate_url("https://example.com")
                raise AssertionError("Loopback accepted")
            except ValueError:
                pass
        if os.name == "posix":  # chmod permission bits are Unix-only semantics
            assert (client.root.stat().st_mode & 0o777) == 0o700
            assert all((p.stat().st_mode & 0o777) == 0o600 for p in client.root.iterdir())
    return {"self_test": "passed", "network_called": False, "cloud_generation_called": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default=os.getenv("KNOWLEDGE_VIDEO_STATE_DIR",
                        str(Path.home() / ".cache" / "knowledge-video-agent")))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("self-test")
    create = sub.add_parser("create")
    create.add_argument("--job-id", required=True)
    create.add_argument("--title", required=True)
    for command in ("plan", "submit"):
        entry = sub.add_parser(command)
        entry.add_argument("--prompt-file", required=True)
        entry.add_argument("--attachments")
        if command == "submit":
            entry.add_argument("--session", required=True)
            entry.add_argument("--event-id", required=True)
    for command in ("status", "history", "watch", "collect"):
        entry = sub.add_parser(command)
        entry.add_argument("--session", required=True)
        if command == "watch":
            entry.add_argument("--timeout", type=int, default=3600)
        if command == "collect":
            entry.add_argument("--event-id", required=True)
            entry.add_argument("--url-index", type=int, required=True)
            entry.add_argument("--output", required=True)
            entry.add_argument("--min-duration", type=float, default=0)
    args = parser.parse_args()
    try:
        if args.command == "self-test":
            result = self_test()
        elif args.command in ("plan", "submit"):
            text, attachments = prepare(args.prompt_file, args.attachments)
            if args.command == "plan":
                result = {"network_called": False, "text_characters": len(text),
                          "attachments": attachments, "transport": "files_url",
                          "client_per_file_bytes_limit": MAX_FILE_BYTES}
            else:
                raw = Client(args.state_dir).submit(args.session, args.event_id, text, attachments)
                result = public_receipt(raw)
                result.update(session_id=args.session, client_event_id=args.event_id)
                result["server_event_ids"] = [e.get("id") for e in
                    (raw.get("body", {}).get("data") or []) if isinstance(e, dict)]
        elif args.command == "create":
            raw = Client(args.state_dir).create(args.job_id, args.title)
            result = public_receipt(raw)
            result["session_id"] = raw.get("body", {}).get("id")
        elif args.command == "status":
            raw = Client(args.state_dir).status(args.session)
            result = public_receipt(raw)
            result.update(session_id=args.session, status=raw.get("body", {}).get("status"))
        elif args.command == "history":
            result = public_history(Client(args.state_dir).history(args.session))
        elif args.command == "watch":
            result = watch(Client(args.state_dir), args.session, args.timeout)
        else:
            result = collect(Client(args.state_dir), args.session, args.event_id,
                             args.url_index, args.output, args.min_duration)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("http", 200) >= 300 or result.get("status") == "failed":
            raise SystemExit(1)
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as error:
        # Never print exception details from network libraries or server bodies.
        if isinstance(error, (ValueError, RuntimeError)):
            print(json.dumps({"error": redact(str(error))}, ensure_ascii=False))
        else:
            print(json.dumps({"error": type(error).__name__, "inspect_private_state": True}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
