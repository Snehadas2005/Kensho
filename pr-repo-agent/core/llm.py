import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Type, TypeVar
from dotenv import load_dotenv
import litellm
from pydantic import BaseModel

# Load global ~/.kensho/.env first, then local repo .env
GLOBAL_ENV = Path.home() / ".kensho" / ".env"
BASE_DIR = Path(__file__).resolve().parent.parent
if GLOBAL_ENV.exists():
    load_dotenv(GLOBAL_ENV)
load_dotenv(BASE_DIR / ".env")

litellm.drop_params = True
litellm.suppress_debug_info = True
litellm.num_retries = 0  # Fail immediately on 429 so the next provider is tried at once

T = TypeVar("T", bound=BaseModel)

ZEN_API_BASE = "https://opencode.ai/zen/v1"
KILO_API_BASE = os.getenv("KILO_API_BASE", "https://ai-gateway.kilo.ai/api/v1")   # check models: GET {base}/models
OPENROUTER_API_BASE = "https://openrouter.ai/api/v1"
NVIDIA_API_BASE = "https://integrate.api.nvidia.com/v1"


def _csv_env(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name, "")
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items or default


# Model IDs below were checked against provider docs in Dec 2026. They DO change: override any list with the
# <NAME>_MODELS env var (comma separated) instead of editing code. `max_chars` caps the prompt for providers whose
# free tier has a small tokens-per-minute budget (Groq): the middle of an over-long prompt is trimmed.
PROVIDERS: dict[str, dict] = {
    "gemini": {
        "label": "Gemini", "keys": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "models_env": "GEMINI_MODELS",
        "models": ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"],
        "prefix": "gemini/", "api_base": None, "max_chars": None,
    },
    "groq": {
        "label": "Groq", "keys": ("GROQ_API_KEY",), "models_env": "GROQ_MODELS",
        "models": ["openai/gpt-oss-120b", "llama-3.3-70b-versatile"],
        "prefix": "groq/", "api_base": None, "max_chars": 16000,
    },
    "openrouter": {
        "label": "OpenRouter", "keys": ("OPENROUTER_API_KEY",), "models_env": "OPENROUTER_MODELS",
        "models": ["openrouter/free"],
        "prefix": "openai/", "api_base": OPENROUTER_API_BASE, "max_chars": None,
    },
    "nvidia": {
        "label": "NVIDIA NIM", "keys": ("NVIDIA_API_KEY", "NVIDIA_NIM_API_KEY"), "models_env": "NVIDIA_MODELS",
        "models": ["meta/llama-3.3-70b-instruct"],
        "prefix": "openai/", "api_base": NVIDIA_API_BASE, "max_chars": None,
    },
    "kilo": {
        "label": "Kilo", "keys": ("KILO_API_KEY",), "models_env": "KILO_MODELS", "models": ["kilo/auto"],
        "prefix": "openai/", "api_base": KILO_API_BASE, "max_chars": None,
    },
    "zen": {
        "label": "OpenCode Zen", "keys": ("OPENCODE_ZEN_API_KEY",), "models_env": "ZEN_MODELS",
        "models": ["deepseek-v4.1-flash-free", "glm-5.3-flash-free"],
        "prefix": "openai/", "api_base": ZEN_API_BASE, "max_chars": None,
    },
}
DEFAULT_ORDER = ["gemini", "groq", "openrouter", "nvidia", "kilo", "zen"]


def _provider_key(name: str) -> str:
    for env in PROVIDERS[name]["keys"]:
        val = os.getenv(env, "").strip()
        if val:
            return val
    return ""


def provider_order() -> list[str]:
    order = [p for p in _csv_env("KENSHO_PROVIDER_ORDER", DEFAULT_ORDER) if p in PROVIDERS]
    return order + [p for p in DEFAULT_ORDER if p not in order]


def build_model_chain() -> list[tuple[str, dict]]:
    """Every (litellm model string, config) pair in provider order. Providers without a key are skipped at call time."""
    chain: list[tuple[str, dict]] = []
    for name in provider_order():
        spec = PROVIDERS[name]
        for m in _csv_env(spec["models_env"], spec["models"]):
            chain.append((f"{spec['prefix']}{m}", {"provider": name, "api_base": spec["api_base"], "max_chars": spec["max_chars"]}))
    return chain


MODEL_CHAIN: list[tuple[str, dict]] = build_model_chain()


def configured_providers() -> list[str]:
    return [p for p in provider_order() if _provider_key(p)]


def has_llm_key() -> bool:
    return bool(configured_providers())


def _fit_prompt(text: str, max_chars: int | None) -> str:
    """Trim the MIDDLE of an over-long prompt (head = task, tail = most recent feedback) for small-budget providers."""
    if not max_chars or len(text) <= max_chars:
        return text
    head, tail = int(max_chars * 0.6), int(max_chars * 0.4)
    return text[:head] + "\n\n[...trimmed to fit this provider's free-tier token limit...]\n\n" + text[-tail:]


_COOLDOWN: dict[str, float] = {}   # model -> monotonic time until which it is skipped after a 429


def _classify_error(exc: Exception) -> str:
    """auth | not_found | rate_limit | timeout | parse | other"""
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    if "authentication" in name or "401" in text or "invalid api key" in text or "permission" in name:
        return "auth"
    if "notfound" in name or "404" in text or "does not exist" in text:
        return "not_found"
    if "413" in text or "request too large" in text or "too large for model" in text or "context length" in text:
        return "too_large"
    if "ratelimit" in name or "429" in text or "quota" in text or "resource_exhausted" in text:
        return "rate_limit"
    if "timeout" in name or "timed out" in text:
        return "timeout"
    if isinstance(exc, (ValueError, json.JSONDecodeError)) or "validation" in name:
        return "parse"
    return "other"


def _content(response: object) -> str:
    """Message text of a litellm response (typed loosely: litellm's stubs differ by version / stream wrapper)."""
    choices = getattr(response, "choices", None) or []
    message = getattr(choices[0], "message", None) if choices else None
    return str(getattr(message, "content", "") or "")


def _extract_json(raw: str) -> str:
    """Strip ```json fences / prose around a JSON object (fallback models often ignore response_format)."""
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)
    a, b = raw.find("{"), raw.rfind("}")
    return raw[a : b + 1] if a != -1 and b > a else raw


_LAST_MODEL: str = MODEL_CHAIN[0][0] if MODEL_CHAIN else ""


def get_last_model() -> str:
    return _LAST_MODEL

_TELEMETRY_LOCK = threading.Lock()
_CURRENT_NODE: str = "unknown"
_CALLS: list[dict] = []


@contextmanager
def telemetry_node(name: str) -> Iterator[None]:
    """Tags every LLM call made inside the block with a graph-node name."""
    global _CURRENT_NODE
    with _TELEMETRY_LOCK:
        previous, _CURRENT_NODE = _CURRENT_NODE, name
    try:
        yield
    finally:
        with _TELEMETRY_LOCK:
            _CURRENT_NODE = previous


def _record_call(model: str, prompt_tokens: int, completion_tokens: int, latency_sec: float, ok: bool) -> None:
    with _TELEMETRY_LOCK:
        _CALLS.append({
            "node": _CURRENT_NODE,
            "model": model,
            "prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            "latency_sec": round(latency_sec, 3),
            "ok": ok,
        })


def pop_telemetry(node: str | None = None) -> list[dict]:
    """Returns (and removes) recorded calls, optionally only those of one node."""
    with _TELEMETRY_LOCK:
        taken = [c for c in _CALLS if node is None or c["node"] == node]
        remaining = [c for c in _CALLS if not (node is None or c["node"] == node)]
        _CALLS[:] = remaining
    return taken


def summarize_calls(calls: list[dict]) -> tuple[str, dict]:
    """(human text for the UI, raw numbers) for the successful + failed calls of one node."""
    ok_calls = [c for c in calls if c["ok"]]
    if not calls:
        return "no LLM call", {}
    last_model = (ok_calls[-1] if ok_calls else calls[-1])["model"].split("/")[-1]
    prompt = sum(c["prompt_tokens"] for c in calls)
    completion = sum(c["completion_tokens"] for c in calls)
    latency = round(sum(c["latency_sec"] for c in calls), 2)
    failovers = len(calls) - len(ok_calls)
    text = f"{last_model} · {prompt + completion:,} tok · {latency}s" + (f" · {failovers} failover" if failovers else "")
    return text, {
        "model": last_model, "calls": len(calls), "failovers": failovers,
        "prompt_tokens": prompt, "completion_tokens": completion, "latency_sec": latency,
    }


def call_structured_llm(
    system_prompt: str,
    user_prompt: str,
    response_schema: Type[T],
    timeout_sec: int = 60,
) -> T:
    global _LAST_MODEL
    providers = configured_providers()
    if not providers:
        raise RuntimeError("Missing API keys. Run `git kensho config` to add a Gemini, Groq, OpenRouter, NVIDIA, Kilo or OpenCode Zen key.")

    schema_hint = (
        "\n\nRespond with ONLY one JSON object (no markdown fences, no commentary) matching this JSON schema:\n"
        + json.dumps(response_schema.model_json_schema())
    )
    errors: list[str] = []
    dead: set[str] = set()      # providers whose key is rejected: skip all their models
    rate_limited = False

    def sweep() -> T | None:
        nonlocal rate_limited
        global _LAST_MODEL
        for model_name, cfg in MODEL_CHAIN:
            provider = cfg["provider"]
            if provider not in providers or provider in dead:
                continue
            if _COOLDOWN.get(model_name, 0) > time.monotonic():   # a 429 earlier in this run: do not re-hit it yet
                continue
            kwargs: dict = {"api_key": _provider_key(provider)}
            if cfg.get("api_base"):
                kwargs["api_base"] = cfg["api_base"]
            prompt = _fit_prompt(user_prompt, cfg.get("max_chars"))

            started = time.perf_counter()
            for attempt in (1, 2):  # attempt 2 = one re-ask after unparseable output
                try:
                    response = litellm.completion(
                        model=model_name,
                        messages=[
                            {"role": "system", "content": system_prompt + schema_hint},
                            {"role": "user", "content": prompt},
                        ],
                        response_format=response_schema,
                        temperature=0.1,
                        timeout=timeout_sec,
                        num_retries=0,
                        **kwargs,
                    )
                    parsed = response_schema.model_validate_json(_extract_json(_content(response)))
                    usage = getattr(response, "usage", None)
                    _record_call(model_name, getattr(usage, "prompt_tokens", 0), getattr(usage, "completion_tokens", 0),
                                 time.perf_counter() - started, ok=True)
                    _LAST_MODEL = model_name
                    return parsed
                except Exception as exc:
                    kind = _classify_error(exc)
                    if kind == "parse" and attempt == 1:
                        continue  # re-ask the same model once
                    _record_call(model_name, 0, 0, time.perf_counter() - started, ok=False)
                    errors.append(f"{PROVIDERS[provider]['label']}:{model_name.split('/', 1)[-1]} [{kind}] {str(exc)[:140]}")
                    if kind == "auth":
                        dead.add(provider)
                    elif kind == "rate_limit":
                        rate_limited = True
                        _COOLDOWN[model_name] = time.monotonic() + 65   # free tiers reset per minute
                    break
        return None

    result = sweep()
    if result is None and rate_limited and not dead >= set(providers):
        # Everything left was rate-limited (free tiers allow ~5-30 requests/min): wait for the soonest reset ONCE.
        soonest = min((t - time.monotonic() for t in _COOLDOWN.values() if t > time.monotonic()), default=0)
        if 0 < soonest <= 70:
            time.sleep(min(soonest, 65))
            result = sweep()
    if result is not None:
        return result
    raise RuntimeError("All LLM providers failed (" + ", ".join(PROVIDERS[p]["label"] for p in providers) + "): "
                       + " | ".join(errors or ["no model was tried"]))


def merge_detail(old: dict | None, new: dict) -> dict:
    """Accumulates raw per-node numbers across retries (explorer_coder runs several times)."""
    if not old:
        return dict(new)
    merged = dict(old)
    for key in ("calls", "failovers", "prompt_tokens", "completion_tokens"):
        merged[key] = int(old.get(key, 0)) + int(new.get(key, 0))
    merged["latency_sec"] = round(float(old.get("latency_sec", 0)) + float(new.get("latency_sec", 0)), 2)
    merged["model"] = new.get("model") or old.get("model", "")
    return merged


def detail_text(detail: dict) -> str:
    tokens = int(detail.get("prompt_tokens", 0)) + int(detail.get("completion_tokens", 0))
    text = f"{detail.get('model', '?')} · {tokens:,} tok · {detail.get('latency_sec', 0)}s"
    if detail.get("failovers"):
        text += f" · {detail['failovers']} failover"
    return text
