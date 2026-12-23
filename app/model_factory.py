"""Pick the model client from MODEL_NAME (migration step 1).

- "gemini-..."            -> GeminiPreview (the original Gemini client)
- "anthropic/claude-..."  -> LiteLlm, Claude via the Anthropic API (ANTHROPIC_API_KEY)
- "bedrock/au.anthropic..." -> LiteLlm, Claude on Bedrock (later; AWS credentials)

A provider prefix ("anthropic/", "bedrock/") means LiteLLM; no prefix means Gemini.
Switching models is a change to .env, not to code.
"""

from google.adk.models.lite_llm import LiteLlm

from app.gemini_custom import GeminiPreview


def uses_litellm(model_name: str) -> bool:
    return "/" in (model_name or "")


def make_model(model_name: str):
    if uses_litellm(model_name):
        return LiteLlm(model=model_name)
    return GeminiPreview(model=model_name)
