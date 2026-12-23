"""Pick the model client from MODEL_NAME (migration step 1).

- "gemini-..."            -> GeminiPreview (the original Gemini client)
- "anthropic/claude-..."  -> LiteLlm, Claude via the Anthropic API (ANTHROPIC_API_KEY)
- "bedrock/au.anthropic..." -> LiteLlm, Claude on Bedrock (later; AWS credentials)

A provider prefix ("anthropic/", "bedrock/") means LiteLLM; no prefix means Gemini.
Switching models is a change to .env, not to code.
"""

import os

from google.adk.models.lite_llm import LiteLlm

from app.gemini_custom import GeminiPreview


def uses_litellm(model_name: str) -> bool:
    return "/" in (model_name or "")


def _cache_points():
    """Improvement #9: prompt caching on Claude.

    Anthropic caches the prompt prefix up to a cache_control marker. The request order
    is tools -> system prompt -> messages, so a marker after the system prompt caches the
    tool definitions and system prompt of every agent (identical on every call and every
    application). LiteLLM adds the marker for us. PROMPT_CACHING=off turns it off.
    """
    if os.getenv("PROMPT_CACHING", "on").lower() in ("off", "false", "0", "no"):
        return None
    return [{"location": "message", "role": "system"}]


def make_model(model_name: str, reasoning_effort: str | None = None):
    """reasoning_effort ("low" / "medium" / "high"): turn on Claude's thinking for this
    agent. LiteLLM maps it to Anthropic's thinking setting (adaptive thinking on newer
    models). Thinking tokens are billed as output. None = no thinking (default)."""
    if uses_litellm(model_name):
        kwargs = {}
        points = _cache_points()
        if points and model_name.startswith("anthropic/"):
            kwargs["cache_control_injection_points"] = points
        if reasoning_effort:
            kwargs["reasoning_effort"] = reasoning_effort
        return LiteLlm(model=model_name, **kwargs)
    return GeminiPreview(model=model_name)
