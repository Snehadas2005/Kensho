from types import SimpleNamespace

import pytest

from core import llm
from core.schemas import ReproTestDraft

KEYS = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY",
        "NVIDIA_NIM_API_KEY", "KILO_API_KEY", "OPENCODE_ZEN_API_KEY", "KENSHO_PROVIDER_ORDER")
OK_JSON = ReproTestDraft(explanation="e", test_code="c").model_dump_json()


def _ok(text=OK_JSON):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
    )


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    llm._COOLDOWN.clear()
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)   # never really wait in tests


def test_default_order_is_gemini_then_groq_and_a_bad_key_skips_the_whole_provider(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GROQ_API_KEY", "q")
    seen = []

    def fake(**kw):
        seen.append(kw["model"])
        if kw["model"].startswith("gemini/"):
            raise RuntimeError("401 invalid api key")
        return _ok()

    monkeypatch.setattr(llm.litellm, "completion", fake)
    assert llm.call_structured_llm("s", "u", ReproTestDraft).test_code == "c"
    assert seen == ["gemini/gemini-3.8-flash", "groq/openai/gpt-oss-120b"]   # other Gemini models were NOT tried


def test_rate_limited_model_is_cooled_down_and_not_hit_again(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GROQ_API_KEY", "q")
    seen = []

    def fake(**kw):
        seen.append(kw["model"])
        if kw["model"].startswith("gemini/"):
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota")
        return _ok()

    monkeypatch.setattr(llm.litellm, "completion", fake)
    llm.call_structured_llm("s", "u", ReproTestDraft)
    first = len(seen)
    llm.call_structured_llm("s", "u", ReproTestDraft)
    second_calls = seen[first:]
    assert second_calls == ["groq/openai/gpt-oss-120b"]   # Gemini models skipped during their cooldown


def test_groq_prompt_is_trimmed_to_its_free_tier_budget_but_gemini_gets_it_whole(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "q")
    sent = {}

    def fake(**kw):
        sent["user"] = kw["messages"][1]["content"]
        return _ok()

    monkeypatch.setattr(llm.litellm, "completion", fake)
    llm.call_structured_llm("s", "x" * 60000, ReproTestDraft)
    assert len(sent["user"]) < 17000 and "trimmed to fit" in sent["user"]

    monkeypatch.delenv("GROQ_API_KEY")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    llm.call_structured_llm("s", "x" * 60000, ReproTestDraft)
    assert len(sent["user"]) == 60000


def test_openrouter_and_nvidia_use_openai_compatible_routes(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "o")
    monkeypatch.setenv("NVIDIA_API_KEY", "n")
    calls = []

    def fake(**kw):
        calls.append((kw["model"], kw.get("api_base")))
        raise RuntimeError("503 down")

    monkeypatch.setattr(llm.litellm, "completion", fake)
    with pytest.raises(RuntimeError):
        llm.call_structured_llm("s", "u", ReproTestDraft)
    assert calls == [("openai/openrouter/free", "https://openrouter.ai/api/v1"),
                     ("openai/meta/llama-3.3-70b-instruct", "https://integrate.api.nvidia.com/v1")]


def test_provider_order_can_be_changed_for_private_repos(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GROQ_API_KEY", "q")
    monkeypatch.setenv("KENSHO_PROVIDER_ORDER", "groq,gemini")
    assert llm.configured_providers()[:2] == ["groq", "gemini"]


def test_fenced_json_is_repaired(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setattr(llm.litellm, "completion", lambda **kw: _ok("Sure!\n```json\n" + OK_JSON + "\n```"))
    assert llm.call_structured_llm("s", "u", ReproTestDraft).test_code == "c"


def test_final_error_lists_every_failure(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GROQ_API_KEY", "q")

    def fake(**kw):
        raise RuntimeError("413 request too large" if kw["model"].startswith("groq") else "404 does not exist")

    monkeypatch.setattr(llm.litellm, "completion", fake)
    with pytest.raises(RuntimeError) as e:
        llm.call_structured_llm("s", "u", ReproTestDraft)
    msg = str(e.value)
    assert "[not_found]" in msg and "[too_large]" in msg and "Gemini" in msg and "Groq" in msg


def test_no_keys():
    assert not llm.has_llm_key()
    with pytest.raises(RuntimeError, match="Missing API keys"):
        llm.call_structured_llm("s", "u", ReproTestDraft)
