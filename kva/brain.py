"""LLM brain: OpenAI-compatible chat completions on ARK (stdlib only).

The brain never talks to the knowledge-video endpoints — those belong to the
skill client. It only does content work: summarize materials, recommend a
style, draft the production requirements, judge cloud agent messages, chat.
"""
import json
import os
import re
import urllib.error
import urllib.request

DEFAULT_BASE = "https://ark.cn-beijing.volces.com/api/v3"
# Model families on ARK that do not serve /chat/completions.
NON_CHAT = ("seedance", "seedream", "audio", "tts", "music", "embed", "rerank")


def _model_score(model: str) -> int:
    name = model.lower()
    if any(tag in name for tag in NON_CHAT):
        return -1
    score = 0
    if "deepseek" in name:
        score += 10
    elif "doubao" in name:
        score += 6
    elif "kimi" in name or "glm" in name:
        score += 4
    else:
        return -1  # unknown family: don't auto-pick
    if "pro" in name or "max" in name:
        score += 1
    if "economy" in name or "lite" in name or "flash" in name:
        score -= 2
    return score


class BrainError(RuntimeError):
    pass


def _api_key() -> str:
    key = os.environ.get("ARK_API_KEY")
    if not key:
        raise BrainError("ARK_API_KEY is not set")
    return key


class Brain:
    def __init__(self, model: str = None, base: str = None, timeout: int = 180):
        self.base = (base or os.getenv("ARK_BASE_URL", DEFAULT_BASE)).rstrip("/")
        self.model = model or os.getenv("KVA_MODEL")
        self.timeout = timeout

    # --- transport ---

    def _request(self, method: str, path: str, data=None):
        req = urllib.request.Request(
            self.base + path,
            None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8"),
            method=method,
            headers={"Authorization": "Bearer " + _api_key(),
                     "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")[:500]
            raise BrainError(f"LLM HTTP {error.code}: {body}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise BrainError(f"LLM network error: {type(error).__name__}") from None

    def list_models(self) -> list:
        data = self._request("GET", "/models").get("data", [])
        return [item.get("id") for item in data if isinstance(item, dict) and item.get("id")]

    def resolve_model(self) -> str:
        if self.model:
            return self.model
        try:
            models = self.list_models()
        except BrainError:
            models = []
        scored = [(score, model) for model in models
                  if (score := _model_score(model)) > 0]
        if scored:
            self.model = max(scored)[1]
            return self.model
        raise BrainError("No chat model available on this key; set KVA_MODEL explicitly")

    def chat(self, system: str, user: str, history: list = None, temperature: float = 0.4) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.extend(history or [])
        messages.append({"role": "user", "content": user})
        body = self._request("POST", "/chat/completions", {
            "model": self.resolve_model(),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": 4096,
        })
        choice = (body.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or message.get("reasoning_content") or ""
        if not content.strip():
            raise BrainError("LLM returned empty content")
        return content.strip()


def parse_json_block(text: str):
    """Lenient JSON extraction: first {...} block that parses."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except ValueError:
            pass
    return None


# --- task-level prompts -----------------------------------------------------

SYSTEM_BASE = (
    "你是知识视频制作 agent 的内容引擎。回答使用中文。"
    "只依据给定材料，不臆造事实；材料不足时明确指出缺口。"
)


def summarize(brain: Brain, topic: str, sources: list) -> str:
    material = "\n\n".join(
        f"【来源{i + 1}】{item['source']}\n{item['text'][:6000]}"
        for i, item in enumerate(sources[:8])
    )
    return brain.chat(
        SYSTEM_BASE,
        f"主题：{topic}\n\n以下是搜集到的材料。请提炼与制作知识视频相关的关键事实："
        f"出处、原文/原述、核心情节或要点、寓意/结论、常见误读。\n"
        f"输出为简洁的中文要点列表（不超过 800 字）。\n\n{material}",
    )


def recommend_style(brain: Brain, topic: str, audience: str, styles: list) -> dict:
    catalog = "\n".join(f"- {s['name']}：{s['description']}" for s in styles)
    result = brain.chat(
        SYSTEM_BASE + "严格输出 JSON。",
        f"视频主题：{topic}\n受众：{audience or '未指定'}\n可选风格：\n{catalog}\n\n"
        f'推荐最适合的一种风格，输出 JSON：{{"style": "风格名", "reason": "一句话理由"}}',
    )
    return parse_json_block(result) or {"style": "", "reason": result[:200]}


def draft_requirements(brain: Brain, topic: str, audience: str, style: dict,
                       facts: str, materials_desc: str, template: str) -> str:
    return brain.chat(
        SYSTEM_BASE,
        f"为知识视频服务端 Agent 撰写《制作要求》。\n"
        f"主题：{topic}\n受众：{audience or '未指定'}\n"
        f"风格：{style.get('name', '未定')}（{style.get('reason', '')}）\n"
        f"风格视觉要点：{style.get('guidance', '')}\n\n"
        f"已核实的事实要点：\n{facts[:12000]}\n\n"
        f"随附素材：\n{materials_desc or '（无附件，纯文字任务）'}\n\n"
        f"按以下模板逐项填写，输出纯文本制作要求（不要输出模板外的解释）；"
        f"模板中不适用或未知的项写“未指定”，不得编造：\n\n{template}",
        temperature=0.3,
    )


def judge_cloud_message(brain: Brain, message_text: str) -> dict:
    result = brain.chat(
        SYSTEM_BASE + "严格输出 JSON。",
        f"以下是知识视频服务端 Agent 发来的消息。判断它是否在向用户提问/请求确认方案，"
        f"如果是，草拟一条得体的中文回复（同意其建议或给出常规选择；旁白文稿类问题需用户确认，"
        f"回复草稿中标注 NEEDS_USER）。\n"
        f'输出 JSON：{{"needs_reply": true/false, "draft_reply": "...", "summary": "消息一句话摘要"}}\n\n'
        f"消息内容：\n{message_text[:8000]}",
    )
    return parse_json_block(result) or {"needs_reply": False, "draft_reply": "",
                                        "summary": result[:200]}


def plan_search_queries(brain: Brain, topic: str, audience: str) -> list:
    result = brain.chat(
        SYSTEM_BASE + "严格输出 JSON。",
        f"要为知识视频《{topic}》（受众：{audience or '未指定'}）搜集资料。"
        f'生成 3 个互补的中文搜索词（出处/原文、解释与寓意、延伸背景各一），'
        f'输出 JSON：{{"queries": ["...", "...", "..."]}}',
    )
    data = parse_json_block(result) or {}
    queries = [q for q in data.get("queries", []) if isinstance(q, str) and q.strip()]
    return queries[:3] or [topic]


def revise_draft(brain: Brain, draft: str, instruction: str) -> str:
    return brain.chat(
        SYSTEM_BASE,
        f"以下是一份知识视频《制作要求》草稿。按用户意见修改后输出完整新稿"
        f"（纯文本，不要解释；未涉及的项保持原样）。\n\n用户意见：{instruction}\n\n草稿：\n{draft[:16000]}",
        temperature=0.3,
    )


def pick_final_video(brain: Brain, candidates: list) -> dict:
    listing = "\n\n".join(
        f"【候选{i + 1}】event_id={c['event_id']} url_index={c['url_index']}\n"
        f"消息时间：{c.get('processed_at')}\n消息文本：{c['text'][:2000]}"
        for i, c in enumerate(candidates)
    )
    result = brain.chat(
        SYSTEM_BASE + "严格输出 JSON。",
        f"以下是知识视频服务端 Agent 发来的含视频链接的消息。挑出明确描述【目标成片/最终版本】"
        f"的那一条（排除参考素材、旧版本、测试片段）。没有把握时 confident=false。\n"
        f'输出 JSON：{{"event_id": "...", "url_index": 0, "confident": true/false, "reason": "..."}}\n\n'
        f"{listing}",
    )
    return parse_json_block(result) or {"confident": False, "reason": result[:200]}


def free_chat(brain: Brain, job_brief: str, history: list, user_text: str) -> str:
    return brain.chat(
        SYSTEM_BASE + "你在一个知识视频制作 CLI 里与用户对话。可以解释进展、讨论素材与风格、"
                      "帮助用户组织制作要求。回答尽量简短。",
        user_text,
        history=[{"role": "system", "content": f"当前作业状态：{job_brief}"}] + history[-10:],
    )
