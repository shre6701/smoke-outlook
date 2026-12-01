"""Plain OpenAI-compatible chat client (SPEC §8). Provider only from env:
LLM_BASE_URL, LLM_MODEL, LLM_API_KEY (falls back to NVIDIA_API_KEY for the NVIDIA catalog).

Trial endpoint: only public documents go to it, never user data or user questions.
Every reply is cached by a hash of (model, messages, settings), so re-runs cost nothing.
"""

import hashlib
import json
import os
import time

from ingest import config

CACHE = config.DATA_DIR / "llm_cache"
DEFAULT_BASE = "https://integrate.api.nvidia.com/v1"
DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"


def settings() -> tuple[str, str, str]:
    from dotenv import load_dotenv

    load_dotenv(config.ROOT / ".env")
    base = os.environ.get("LLM_BASE_URL") or DEFAULT_BASE
    model = os.environ.get("LLM_MODEL") or DEFAULT_MODEL
    key = os.environ.get("LLM_API_KEY") or os.environ.get("NVIDIA_API_KEY") or ""
    if not key:
        raise SystemExit("Set LLM_API_KEY (or NVIDIA_API_KEY) in .env")
    return base, model, key


def chat(messages: list[dict], *, temperature: float = 0.0, max_tokens: int = 4000,
         json_mode: bool = True) -> str:  # fmt: skip
    """Reply text; cached on disk; backs off on 429 / 5xx."""
    from openai import APIStatusError, OpenAI, RateLimitError

    base, model, key = settings()
    body = {"model": model, "messages": messages, "temperature": temperature,
            "max_tokens": max_tokens, "json": json_mode}  # fmt: skip
    h = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    path = CACHE / f"{h}.json"
    if path.exists():
        return json.loads(path.read_text())["reply"]
    client = OpenAI(base_url=base, api_key=key, timeout=180, max_retries=0)
    extra = {"response_format": {"type": "json_object"}} if json_mode else {}
    # Reasoning models spend the whole token budget thinking on long documents; extraction
    # does not need it (every field is checked against the page text afterwards).
    extra["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
    for attempt in range(6):
        try:
            r = client.chat.completions.create(model=model, messages=messages,
                                               temperature=temperature, max_tokens=max_tokens,
                                               **extra)  # fmt: skip
            reply = r.choices[0].message.content or ""
            if not reply.strip():
                raise RuntimeError(f"empty reply ({r.choices[0].finish_reason})")
            break
        except RateLimitError:
            time.sleep(min(60, 5 * 2**attempt))
        except APIStatusError as e:
            if e.status_code < 500:
                raise
            time.sleep(min(60, 5 * 2**attempt))
    else:
        raise RuntimeError("LLM endpoint kept failing (rate limit or server error)")
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"model": model, "reply": reply}))
    return reply


def parse_json(reply: str) -> dict:
    """First JSON object in the reply (models sometimes wrap it in text or fences)."""
    s = reply.strip()
    if "```" in s:
        s = s.split("```")[1].removeprefix("json").strip()
    i, j = s.find("{"), s.rfind("}")
    return json.loads(s[i:j + 1])
