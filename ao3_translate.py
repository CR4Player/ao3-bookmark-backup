"""Multi-provider LLM translation client and consistency-preserving chunk translator (Layer 3.5)."""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from ao3_content import fragment_blocks
from ao3_diff import Export, chapter_heading
from ao3_repos import TranslationProviderProfile


PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "openai": {
        "label": "OpenAI 官方",
        "protocol": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    "deepseek": {
        "label": "DeepSeek",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
    },
    "openrouter": {
        "label": "OpenRouter",
        "protocol": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-4o-mini",
    },
    "siliconflow": {
        "label": "硅基流动 (SiliconFlow)",
        "protocol": "openai_compatible",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-72B-Instruct",
    },
    "gemini": {
        "label": "Google Gemini",
        "protocol": "gemini",
        "base_url": "https://generativelanguage.googleapis.com",
        "model": "gemini-2.5-flash",
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "model": "claude-3-5-haiku-latest",
    },
    "ollama": {
        "label": "Ollama 本地模型",
        "protocol": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:14b",
    },
    "custom": {
        "label": "自定义服务商",
        "protocol": "openai_compatible",
        "base_url": "",
        "model": "",
    },
}

DEFAULT_SYSTEM_PROMPT = """你是一位精通同人文学与小说翻译的专业文学译者。
请将用户提供的待译段落精确、自然、富有文学感染力地翻译为目标语言，并严格遵守以下规则：
1. 忠实传达原文的叙事风格、情感张力、对话语气与人物性格，不擅自删改、省略或概括任何内容。
2. 保持同一作品中的角色译名、称呼方式（如你/您、昵称）、CP 关系与设定专有名词前后一致；如提供了「前文衔接参考」和「作品元数据/术语备注」，请严格对齐其中的代词指代与人名译法。
3. 「前文衔接参考」仅供理解语境和人称指代，绝对不要将其再次翻译或放入输出中。
4. 必须严格返回合法的 JSON 对象，格式为 {"translations": {"0": "第一段译文", "1": "第二段译文"}}，键名与输入编号完全一一对应，不要附加任何 Markdown 解释文字。"""


_LANG_ALIASES: dict[str, set[str]] = {
    "zh-cn": {"简体中文", "中文", "汉语", "普通话", "chinese", "zh", "zh-cn", "zh_cn", "zh-hans", "中文-普通话 國語", "中文-普通话 国语"},
    "zh-tw": {"繁體中文", "繁体中文", "chinese", "zh-tw", "zh_tw", "zh-hant"},
    "en": {"english", "英文", "英语", "en", "en-us", "en-gb"},
    "ja": {"日本語", "日语", "日文", "japanese", "ja"},
    "ko": {"한국어", "韩语", "韩文", "korean", "ko"},
    "fr": {"français", "法语", "法文", "french", "fr"},
    "es": {"español", "西班牙语", "spanish", "es"},
    "de": {"deutsch", "德语", "德文", "german", "de"},
    "ru": {"русский", "俄语", "俄文", "russian", "ru"},
}


def _lang_group(value: str) -> str:
    norm = (value or "").strip().casefold()
    if not norm:
        return ""
    for group, aliases in _LANG_ALIASES.items():
        if norm in aliases:
            return group
    if "中文" in norm or "chinese" in norm:
        return "zh-cn"
    return norm


def should_skip_language(article: Export, metadata: dict[str, Any], target_lang: str) -> bool:
    target_group = _lang_group(target_lang)
    if not target_group:
        return False
    lang_vals = article.fields.get("语言") or ()
    source_lang = lang_vals[0] if lang_vals else str(metadata.get("language") or "")
    source_group = _lang_group(source_lang)
    return bool(source_group and source_group == target_group)


def _parse_json_obj(raw: str, label: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{label} 不是有效的 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{label} 必须是 JSON 对象（{{...}}）")
    return parsed


def _openai_endpoint(base_url: str, suffix: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("请填写 API Base URL")
    if base.endswith("/chat/completions"):
        return base if suffix == "/chat/completions" else base[: -len("/chat/completions")] + suffix
    return base + suffix


def _anthropic_endpoint(base_url: str, suffix: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("请填写 Anthropic Base URL")
    if base.endswith("/v1/messages"):
        return base if suffix == "/v1/messages" else base[: -len("/v1/messages")] + suffix
    if base.endswith("/v1"):
        return base + suffix.removeprefix("/v1")
    return base + suffix


def _gemini_endpoint(base_url: str, path: str) -> str:
    base = (base_url or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    if base.endswith("/v1beta"):
        return base + path.removeprefix("/v1beta")
    if base.endswith("/v1"):
        return base[: -len("/v1")] + path
    return base + path


def _validate_http_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError(f"API 地址格式无效：{url}")
    return url


def _http_json(
    url: str,
    *,
    method: str = "POST",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: int = 120,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    _validate_http_url(url)
    req_headers = {"Accept": "application/json", "User-Agent": "ao3-bookmark-backup/1.0"}
    if headers:
        req_headers.update({str(k): str(v) for k, v in headers.items()})
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")

    last_error: Exception | None = None
    for attempt in range(4):
        if stop_event and stop_event.is_set():
            raise InterruptedError("翻译任务已停止")
        req = Request(url, data=data, headers=req_headers, method=method)
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return json.loads(raw) if raw.strip() else {}
        except HTTPError as exc:
            body_txt = ""
            try:
                body_txt = exc.read().decode("utf-8", "replace")[:400]
            except Exception:
                pass
            if exc.code in {429, 502, 503, 504} and attempt < 3:
                wait = min(15.0, 1.5 * (2 ** attempt))
                if stop_event:
                    if stop_event.wait(wait):
                        raise InterruptedError("翻译任务已停止") from exc
                else:
                    time.sleep(wait)
                last_error = exc
                continue
            detail = body_txt.strip() or exc.reason
            raise RuntimeError(f"LLM API 请求失败（HTTP {exc.code}）：{detail}") from exc
        except URLError as exc:
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                last_error = exc
                continue
            raise RuntimeError(f"无法连接到 LLM 服务商：{exc.reason}") from exc
        except TimeoutError as exc:
            if attempt < 1:
                last_error = exc
                continue
            raise RuntimeError(f"LLM API 请求超时（>{timeout}s）") from exc
        except ValueError as exc:
            raise RuntimeError(f"LLM API 返回了无法解析的 JSON：{exc}") from exc
    raise RuntimeError(f"LLM API 请求失败：{last_error}")


def call_llm(
    profile: TranslationProviderProfile,
    api_key: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int | None = None,
    stop_event: threading.Event | None = None,
    http_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Call configured LLM provider and return (content, normalized_finish_reason)."""
    if not profile.model.strip():
        raise ValueError("请先在 AI 翻译设置中填写模型名称")
    request_fn = http_fn or _http_json
    extra_headers = _parse_json_obj(profile.extra_headers, "自定义请求头")
    extra_body = _parse_json_obj(profile.extra_body, "自定义请求体参数")
    limit_tokens = max_tokens if max_tokens is not None else profile.max_tokens
    thinking_level = str(getattr(profile, "thinking_level", "off") or "off").strip().lower()

    if profile.protocol == "anthropic":
        url = _anthropic_endpoint(profile.base_url, "/v1/messages")
        headers = {
            "anthropic-version": "2023-06-01",
            **extra_headers,
        }
        if api_key:
            headers["x-api-key"] = api_key
        sys_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        chat_msgs = [
            {"role": m["role"], "content": m["content"]}
            for m in messages
            if m.get("role") in {"user", "assistant"}
        ]
        payload: dict[str, Any] = {
            "model": profile.model,
            "messages": chat_msgs,
            "max_tokens": limit_tokens,
            "temperature": profile.temperature,
        }
        if sys_parts:
            payload["system"] = "\n\n".join(sys_parts)
        if profile.top_p is not None:
            payload["top_p"] = profile.top_p
        if thinking_level != "off":
            budget_map = {"minimal": 1024, "low": 2048, "medium": 6144, "high": 16384}
            budget = budget_map.get(thinking_level, 2048)
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
            payload["max_tokens"] = max(limit_tokens, budget + 1024)
            payload.pop("temperature", None)
            payload.pop("top_p", None)
        payload.update(extra_body)
        resp = request_fn(url, method="POST", headers=headers, payload=payload, timeout=profile.timeout, stop_event=stop_event)
        blocks = resp.get("content") or []
        text = "".join(
            str(b.get("text") or "")
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text"
        )
        stop_reason = str(resp.get("stop_reason") or "stop")
        reason = "length" if stop_reason == "max_tokens" else stop_reason
        return text, reason

    if profile.protocol == "gemini":
        url = _gemini_endpoint(profile.base_url, f"/v1beta/models/{quote(profile.model, safe='.-_:')}:generateContent")
        headers = {**extra_headers}
        if api_key:
            headers["x-goog-api-key"] = api_key
        sys_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        contents = [
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
            if m.get("role") in {"user", "assistant"}
        ]
        gen_cfg: dict[str, Any] = {
            "temperature": profile.temperature,
            "maxOutputTokens": limit_tokens,
        }
        if profile.top_p is not None:
            gen_cfg["topP"] = profile.top_p
        if thinking_level != "off":
            gen_cfg["thinkingConfig"] = {"thinkingLevel": thinking_level.upper()}
        payload = {
            "contents": contents,
            "generationConfig": gen_cfg,
        }
        if sys_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(sys_parts)}]}
        payload.update(extra_body)
        resp = request_fn(url, method="POST", headers=headers, payload=payload, timeout=profile.timeout, stop_event=stop_event)
        candidates = resp.get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini 未返回有效候选结果")
        cand = candidates[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
        finish = str(cand.get("finishReason") or "STOP")
        reason = "length" if finish == "MAX_TOKENS" else finish.lower()
        return text, reason

    # Default: OpenAI-compatible Chat Completions
    url = _openai_endpoint(profile.base_url, "/chat/completions")
    headers = {**extra_headers}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": profile.model,
        "messages": messages,
        "temperature": profile.temperature,
        "max_tokens": limit_tokens,
    }
    if profile.top_p is not None:
        payload["top_p"] = profile.top_p
    if thinking_level != "off":
        payload["reasoning_effort"] = thinking_level
    payload.update(extra_body)
    resp = request_fn(url, method="POST", headers=headers, payload=payload, timeout=profile.timeout, stop_event=stop_event)
    choices = resp.get("choices") or []
    if not choices:
        raise RuntimeError("API 响应中缺少 choices 字段")
    first = choices[0]
    msg = first.get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        text = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    else:
        text = str(content or "")
    reason = str(first.get("finish_reason") or "stop")
    return text, reason


def test_provider_connection(
    profile: TranslationProviderProfile,
    api_key: str,
    *,
    http_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send a minimal probe request to verify endpoint, auth, and model."""
    t0 = time.monotonic()
    try:
        thinking_level = str(getattr(profile, "thinking_level", "off") or "off").strip().lower()
        probe_max_tokens = None if thinking_level != "off" else 32
        reply, reason = call_llm(
            profile,
            api_key,
            [{"role": "user", "content": "Reply with OK."}],
            max_tokens=probe_max_tokens,
            http_fn=http_fn,
        )
        ms = int((time.monotonic() - t0) * 1000)
        return {"ok": True, "latency_ms": ms, "reply": reply.strip()[:120], "finish_reason": reason}
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        return {"ok": False, "latency_ms": ms, "error": str(exc)}


def fetch_provider_models(
    profile: TranslationProviderProfile,
    api_key: str,
    *,
    http_fn: Callable[..., dict[str, Any]] | None = None,
) -> list[str]:
    """Best-effort fetch of available model IDs from provider."""
    request_fn = http_fn or _http_json
    extra_headers = _parse_json_obj(profile.extra_headers, "自定义请求头")
    if profile.protocol == "gemini":
        url = _gemini_endpoint(profile.base_url, "/v1beta/models")
        headers = {**extra_headers}
        if api_key:
            headers["x-goog-api-key"] = api_key
        resp = request_fn(url, method="GET", headers=headers, timeout=min(30, profile.timeout))
        models = [
            str(m.get("name") or "").removeprefix("models/")
            for m in (resp.get("models") or [])
            if isinstance(m, dict) and m.get("name")
        ]
        return sorted(dict.fromkeys(m for m in models if m))

    if profile.protocol == "anthropic":
        url = _anthropic_endpoint(profile.base_url, "/v1/models")
        headers = {"anthropic-version": "2023-06-01", **extra_headers}
        if api_key:
            headers["x-api-key"] = api_key
        resp = request_fn(url, method="GET", headers=headers, timeout=min(30, profile.timeout))
        models = [str(m.get("id") or "") for m in (resp.get("data") or []) if isinstance(m, dict)]
        return sorted(dict.fromkeys(m for m in models if m))

    url = _openai_endpoint(profile.base_url, "/models")
    headers = {**extra_headers}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    resp = request_fn(url, method="GET", headers=headers, timeout=min(30, profile.timeout))
    models = [str(m.get("id") or "") for m in (resp.get("data") or []) if isinstance(m, dict)]
    return sorted(dict.fromkeys(m for m in models if m))


def _strip_code_fence(text: str) -> str:
    s = (text or "").strip()
    m = re.match(r"^```(?:json)?\s*\n?(.*?)\n?```$", s, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        return s[start : end + 1]
    return s


def _parse_translation_map(raw: str, expected_keys: list[str]) -> dict[str, str]:
    cleaned = _strip_code_fence(raw)
    data = json.loads(cleaned)
    if isinstance(data, dict) and isinstance(data.get("translations"), dict):
        data = data["translations"]
    if not isinstance(data, dict):
        raise ValueError("译文结果不是 JSON 对象")
    out: dict[str, str] = {}
    for key in expected_keys:
        if key in data and data[key] is not None:
            val = str(data[key]).strip()
            if val:
                out[key] = val
    return out


def _work_context_dict(article: Export, metadata: dict[str, Any]) -> dict[str, Any]:
    values = article.values(metadata)
    return {
        "title": " / ".join(values.get("标题") or ()) or str(metadata.get("title") or ""),
        "fandoms": list(values.get("原作") or metadata.get("fandoms") or ())[:5],
        "relationships": list(values.get("关系标签") or metadata.get("relationships") or ())[:6],
        "characters": list(values.get("角色标签") or metadata.get("characters") or ())[:8],
    }


def _build_translation_messages(
    batch: list[tuple[str, str]],
    *,
    profile: TranslationProviderProfile,
    target_lang: str,
    work_context: dict[str, Any],
    prev_context: list[tuple[str, str]] | None = None,
) -> list[dict[str, str]]:
    sys_prompt = (profile.system_prompt or "").strip() or DEFAULT_SYSTEM_PROMPT
    lines: list[str] = [f"目标语言：{target_lang}"]
    ctx_parts: list[str] = []
    if work_context.get("title"):
        ctx_parts.append(f"作品标题：{work_context['title']}")
    if work_context.get("fandoms"):
        ctx_parts.append("原作：" + "、".join(work_context["fandoms"]))
    if work_context.get("relationships"):
        ctx_parts.append("CP 关系：" + "、".join(work_context["relationships"]))
    if work_context.get("characters"):
        ctx_parts.append("主要角色：" + "、".join(work_context["characters"]))
    if ctx_parts:
        lines.append("【作品元数据（仅供译名与背景参考）】\n" + "\n".join(ctx_parts))
    if profile.glossary_notes.strip():
        lines.append("【自定义术语与译名对照】\n" + profile.glossary_notes.strip())
    if prev_context:
        ref_lines = []
        for idx, (src, dst) in enumerate(prev_context, 1):
            ref_lines.append(f"[参考{idx}] 原文：{src}\n[参考{idx}] 译文：{dst}")
        lines.append("【前文衔接参考（仅用于理解指代、称呼与语气，严禁再次翻译或输出）】\n" + "\n".join(ref_lines))

    payload_obj = {k: v for k, v in batch}
    lines.append(
        "【待译段落 JSON（请返回 {\"translations\": {\"编号\": \"译文\"}}，编号必须完整保留）】\n"
        + json.dumps(payload_obj, ensure_ascii=False, indent=2)
    )
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": "\n\n".join(lines)},
    ]


def _split_long_text(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    sentences = re.split(r"(?<=[。！？!?\.])\s+", text)
    if len(sentences) <= 1:
        mid = len(text) // 2
        return [text[:mid], text[mid:]]
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for s in sentences:
        if buf and buf_len + len(s) + 1 > limit:
            chunks.append(" ".join(buf))
            buf = [s]
            buf_len = len(s)
        else:
            buf.append(s)
            buf_len += len(s) + 1
    if buf:
        chunks.append(" ".join(buf))
    return chunks if len(chunks) > 1 else [text[: len(text) // 2], text[len(text) // 2 :]]


def _translate_batch_resilient(
    batch: list[tuple[str, str]],
    *,
    profile: TranslationProviderProfile,
    api_key: str,
    target_lang: str,
    work_context: dict[str, Any],
    prev_context: list[tuple[str, str]],
    stop_event: threading.Event | None = None,
    llm_fn: Callable[..., tuple[str, str]] | None = None,
    depth: int = 0,
) -> dict[str, str]:
    if not batch:
        return {}
    if stop_event and stop_event.is_set():
        raise InterruptedError("翻译任务已停止")

    caller = llm_fn or call_llm
    keys = [k for k, _ in batch]
    messages = _build_translation_messages(
        batch,
        profile=profile,
        target_lang=target_lang,
        work_context=work_context,
        prev_context=prev_context,
    )
    raw, reason = caller(profile, api_key, messages, stop_event=stop_event)

    parsed: dict[str, str] = {}
    parse_err: Exception | None = None
    try:
        parsed = _parse_translation_map(raw, keys)
    except Exception as exc:
        parse_err = exc

    truncated = (reason == "length")
    missing = [item for item in batch if item[0] not in parsed]

    if not truncated and not missing and parse_err is None:
        return parsed

    # If a multi-item batch hit truncation, JSON error, or dropped items, split in half sequentially!
    if len(batch) > 1 and depth < 8:
        mid = len(batch) // 2
        left_items = batch[:mid]
        right_items = batch[mid:]
        left_res = _translate_batch_resilient(
            left_items,
            profile=profile,
            api_key=api_key,
            target_lang=target_lang,
            work_context=work_context,
            prev_context=prev_context,
            stop_event=stop_event,
            llm_fn=llm_fn,
            depth=depth + 1,
        )
        tail_n = max(0, profile.context_paragraphs)
        right_ctx = list(prev_context)
        if tail_n:
            combined = right_ctx + [(src, left_res[k]) for k, src in left_items if k in left_res]
            right_ctx = combined[-tail_n:]
        right_res = _translate_batch_resilient(
            right_items,
            profile=profile,
            api_key=api_key,
            target_lang=target_lang,
            work_context=work_context,
            prev_context=right_ctx,
            stop_event=stop_event,
            llm_fn=llm_fn,
            depth=depth + 1,
        )
        return {**left_res, **right_res}

    # Single-block fallback: split an oversized paragraph by sentences and rejoin.
    if len(batch) == 1:
        only_key, only_text = batch[0]
        if (truncated or parse_err is not None) and len(only_text) > 500 and depth < 4:
            pieces = _split_long_text(only_text, max(400, len(only_text) // 2))
            if len(pieces) > 1:
                piece_out: list[str] = []
                cur_ctx = list(prev_context)
                for idx, piece in enumerate(pieces):
                    sub_key = f"{only_key}_{idx}"
                    sub_res = _translate_batch_resilient(
                        [(sub_key, piece)],
                        profile=profile,
                        api_key=api_key,
                        target_lang=target_lang,
                        work_context=work_context,
                        prev_context=cur_ctx,
                        stop_event=stop_event,
                        llm_fn=llm_fn,
                        depth=depth + 1,
                    )
                    tr = sub_res.get(sub_key, "")
                    piece_out.append(tr)
                    if profile.context_paragraphs > 0 and tr:
                        cur_ctx = (cur_ctx + [(piece, tr)])[-profile.context_paragraphs :]
                return {only_key: " ".join(p for p in piece_out if p)}
        if only_key in parsed:
            return parsed
        if parse_err is not None:
            raise RuntimeError(f"模型返回译文解析失败：{parse_err}") from parse_err
        raise RuntimeError("模型未返回对应段落译文")

    raise RuntimeError(f"分段译文不完整（缺失 {len(missing)} 段）")


def translate_blocks(
    blocks: list[str],
    *,
    profile: TranslationProviderProfile,
    api_key: str,
    target_lang: str,
    work_context: dict[str, Any],
    prev_context: list[tuple[str, str]] | None = None,
    stop_event: threading.Event | None = None,
    llm_fn: Callable[..., tuple[str, str]] | None = None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Translate ordered paragraph blocks sequentially with sliding context window."""
    if not blocks:
        return [], list(prev_context or [])

    tail_n = max(0, profile.context_paragraphs)
    cur_ctx = list(prev_context or [])[-tail_n:] if tail_n else []
    results = [""] * len(blocks)
    chunk_limit = max(400, profile.chunk_chars)

    batches: list[list[tuple[str, str]]] = []
    cur_batch: list[tuple[str, str]] = []
    cur_chars = 0
    for idx, text in enumerate(blocks):
        tlen = len(text)
        if cur_batch and (cur_chars + tlen > chunk_limit or len(cur_batch) >= 24):
            batches.append(cur_batch)
            cur_batch = []
            cur_chars = 0
        cur_batch.append((str(idx), text))
        cur_chars += tlen
    if cur_batch:
        batches.append(cur_batch)

    for batch in batches:
        translated = _translate_batch_resilient(
            batch,
            profile=profile,
            api_key=api_key,
            target_lang=target_lang,
            work_context=work_context,
            prev_context=cur_ctx,
            stop_event=stop_event,
            llm_fn=llm_fn,
        )
        for key, src in batch:
            idx = int(key)
            dst = translated.get(key, "")
            results[idx] = dst
            if tail_n and dst:
                cur_ctx = (cur_ctx + [(src, dst)])[-tail_n:]

    return results, cur_ctx


def translate_chapter(
    article: Export,
    metadata: dict[str, Any],
    chapter_index: int,
    *,
    profile: TranslationProviderProfile,
    api_key: str,
    target_lang: str,
    prev_context: list[tuple[str, str]] | None = None,
    include_front_matter: bool = False,
    stop_event: threading.Event | None = None,
    llm_fn: Callable[..., tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Translate one chapter (and optionally work front/end metadata) aligned 1:1 with DOM keys."""
    if not (0 <= chapter_index < len(article.chapters)):
        raise ValueError(f"无效的章节索引：{chapter_index}")

    work_ctx = _work_context_dict(article, metadata)
    cur_ctx = list(prev_context or [])
    meta_out: dict[str, Any] = {}

    if include_front_matter:
        meta_keys: list[tuple[str, str]] = []
        raw_title = work_ctx["title"]
        if raw_title:
            meta_keys.append(("title", raw_title))

        sec_map: dict[str, list[str]] = {
            "summary": fragment_blocks(article.sections.get("作品简介", [])),
            "start_notes": fragment_blocks(article.sections.get("作品首注", [])),
            "end_notes": fragment_blocks(article.sections.get("作品尾注", [])),
        }
        if not sec_map["summary"]:
            summary_vals = article.values(metadata).get("作品简介") or ()
            if summary_vals:
                sec_map["summary"] = [str(s) for s in summary_vals if str(s).strip()]

        flat_meta: list[str] = [v for _, v in meta_keys]
        slices: dict[str, tuple[int, int]] = {}
        for skey, sblocks in sec_map.items():
            start = len(flat_meta)
            flat_meta.extend(sblocks)
            slices[skey] = (start, len(flat_meta))

        if flat_meta:
            tr_meta, cur_ctx = translate_blocks(
                flat_meta,
                profile=profile,
                api_key=api_key,
                target_lang=target_lang,
                work_context=work_ctx,
                prev_context=cur_ctx,
                stop_event=stop_event,
                llm_fn=llm_fn,
            )
            if meta_keys:
                meta_out["title"] = tr_meta[0]
            for skey, (start, end) in slices.items():
                if end > start:
                    meta_out[skey] = tr_meta[start:end]

    chapter = article.chapters[chapter_index]
    heading_src = chapter_heading(chapter, chapter_index + 1)
    summary_src = fragment_blocks(chapter.summary)
    start_src = fragment_blocks(chapter.start_notes)
    body_src = fragment_blocks(chapter.body)
    end_src = fragment_blocks(chapter.end_notes)

    packed: list[str] = [heading_src]
    p_sum_s = len(packed)
    packed.extend(summary_src)
    p_sum_e = len(packed)
    packed.extend(start_src)
    p_start_e = len(packed)
    packed.extend(body_src)
    p_body_e = len(packed)
    packed.extend(end_src)

    tr_packed, cur_ctx = translate_blocks(
        packed,
        profile=profile,
        api_key=api_key,
        target_lang=target_lang,
        work_context=work_ctx,
        prev_context=cur_ctx,
        stop_event=stop_event,
        llm_fn=llm_fn,
    )

    chapter_out = {
        "title": tr_packed[0] if tr_packed else heading_src,
        "summary": tr_packed[p_sum_s:p_sum_e],
        "start_notes": tr_packed[p_sum_e:p_start_e],
        "body": tr_packed[p_start_e:p_body_e],
        "end_notes": tr_packed[p_body_e:],
    }
    return {
        "meta": meta_out,
        "chapter": chapter_out,
        "tail_context": [[s, d] for s, d in cur_ctx],
    }


def translate_article(
    article: Export,
    metadata: dict[str, Any],
    *,
    profile: TranslationProviderProfile,
    api_key: str,
    target_lang: str,
    existing_body: dict[str, Any] | None = None,
    translate_metadata: bool = True,
    stop_event: threading.Event | None = None,
    on_progress: Callable[[int, int, dict[str, Any]], None] | None = None,
    llm_fn: Callable[..., tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Translate an entire Export article chapter-by-chapter, resuming cleanly from existing_body."""
    total = len(article.chapters)
    state: dict[str, Any] = {
        "meta": dict((existing_body or {}).get("meta") or {}),
        "chapters": dict((existing_body or {}).get("chapters") or {}),
    }
    tail_ctx: list[tuple[str, str]] = []
    need_meta = translate_metadata and not state["meta"]

    for idx in range(total):
        if stop_event and stop_event.is_set():
            raise InterruptedError("翻译任务已停止")
        key = str(idx)
        existing_ch = state["chapters"].get(key)
        if existing_ch and isinstance(existing_ch.get("body"), list) and len(existing_ch["body"]) == len(fragment_blocks(article.chapters[idx].body)):
            # Reuse completed chapter and seed sliding context from its trailing paragraphs.
            src_body = fragment_blocks(article.chapters[idx].body)
            dst_body = existing_ch["body"]
            tail_n = max(0, profile.context_paragraphs)
            if tail_n and src_body:
                tail_ctx = list(zip(src_body[-tail_n:], dst_body[-tail_n:]))
            continue

        res = translate_chapter(
            article,
            metadata,
            idx,
            profile=profile,
            api_key=api_key,
            target_lang=target_lang,
            prev_context=tail_ctx,
            include_front_matter=need_meta,
            stop_event=stop_event,
            llm_fn=llm_fn,
        )
        need_meta = False
        if res["meta"]:
            state["meta"] = res["meta"]
        state["chapters"][key] = res["chapter"]
        tail_ctx = [(pair[0], pair[1]) for pair in res.get("tail_context") or []]
        if on_progress is not None:
            on_progress(idx + 1, total, state)

    return state


def translation_to_markdown(
    article: Export,
    metadata: dict[str, Any],
    trans_body: dict[str, Any],
    *,
    bilingual: bool = False,
) -> str:
    """Render saved translation (or bilingual interleaved) as Markdown."""
    values = article.values(metadata)
    orig_title = " / ".join(values.pop("标题", ())) or str(metadata.get("title") or "AO3")
    meta_t = trans_body.get("meta") or {}
    chapters_t = trans_body.get("chapters") or {}

    title_t = str(meta_t.get("title") or "").strip()
    if bilingual and title_t and title_t != orig_title:
        lines = [f"# {orig_title} / {title_t}"]
    else:
        lines = [f"# {title_t or orig_title}"]

    author = "、".join(values.pop("作者", ()))
    if author:
        lines.append(author)

    def add_section(label: str, src_blocks: list[str], dst_blocks: list[str], level: str = "##") -> None:
        if not src_blocks and not dst_blocks:
            return
        lines.append(f"{level} {label}")
        if bilingual:
            for i in range(max(len(src_blocks), len(dst_blocks))):
                s = src_blocks[i] if i < len(src_blocks) else ""
                d = dst_blocks[i] if i < len(dst_blocks) else ""
                if s:
                    lines.append(s)
                if d:
                    lines.append(f"> {d}")
        else:
            for d in (dst_blocks or src_blocks):
                lines.append(d)

    orig_sum = fragment_blocks(article.sections.get("作品简介", [])) or list(values.get("作品简介", ()))
    add_section("作品简介", orig_sum, list(meta_t.get("summary") or ()))
    add_section("作品首注", fragment_blocks(article.sections.get("作品首注", [])), list(meta_t.get("start_notes") or ()))

    for idx, ch in enumerate(article.chapters):
        ch_t = chapters_t.get(str(idx)) or {}
        orig_h = chapter_heading(ch, idx + 1)
        tr_h = str(ch_t.get("title") or "").strip()
        if bilingual and tr_h and tr_h != orig_h:
            lines.append(f"## {orig_h} / {tr_h}")
        else:
            lines.append(f"## {tr_h or orig_h}")
        add_section("章节简介", fragment_blocks(ch.summary), list(ch_t.get("summary") or ()), "###")
        add_section("章首作者附注", fragment_blocks(ch.start_notes), list(ch_t.get("start_notes") or ()), "###")
        src_body = fragment_blocks(ch.body)
        dst_body = list(ch_t.get("body") or ())
        if bilingual:
            for i in range(max(len(src_body), len(dst_body))):
                s = src_body[i] if i < len(src_body) else ""
                d = dst_body[i] if i < len(dst_body) else ""
                if s:
                    lines.append(s)
                if d:
                    lines.append(f"> {d}")
        else:
            for d in (dst_body or src_body):
                lines.append(d)
        add_section("章末作者附注", fragment_blocks(ch.end_notes), list(ch_t.get("end_notes") or ()), "###")

    add_section("作品尾注", fragment_blocks(article.sections.get("作品尾注", [])), list(meta_t.get("end_notes") or ()))
    return "\n\n".join(lines) + "\n"
