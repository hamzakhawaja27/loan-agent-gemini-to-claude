"""Orchestrator before-model callback: keep the PDF out of the orchestrator's prompt.

Improvement #10. The PDF arrives in the user's message, so ADK would resend it on
every orchestrator call (~5 per application), although only DocumentExtractionAgent
reads it. extract_request_id_from_request has already copied it into session state
("inline_document"), and the extraction agent injects it from there into its own call.

This callback swaps each attached file for a one-line note before the request goes to
the model. It builds new Content objects, so the session history is not changed.
Turn it off with STRIP_PDF_FROM_ORCHESTRATOR=false (to measure before vs after).
"""

import os

from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmRequest, LlmResponse
from google.genai import types

from app.shared_libraries.logging_config import get_logger

logger = get_logger(__name__)

NOTE = (
    "[Loan application document received and stored for this request. "
    "DocumentExtractionAgent will read it; you do not need its contents.]"
)


def strip_documents_from_orchestrator(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> LlmResponse | None:
    if os.getenv("STRIP_PDF_FROM_ORCHESTRATOR", "true").lower() in ("false", "0", "no"):
        return None

    removed = 0
    new_contents = []
    for content in llm_request.contents or []:
        parts = []
        for part in content.parts or []:
            if getattr(part, "inline_data", None) is not None or getattr(part, "file_data", None) is not None:
                removed += 1
                parts.append(types.Part(text=NOTE))
            else:
                parts.append(part)
        new_contents.append(types.Content(role=content.role, parts=parts))

    if removed:
        llm_request.contents = new_contents
        logger.info(f"Removed {removed} attached file(s) from the orchestrator request")
    return None  # None = carry on and call the model with the edited request
