"""Run the eval set through the app and grade each case.

For each case: reset its Firestore record, start a fresh session, send
"Process this loan application for <ID>" with the PDF attached, then read the
session state and grade it against evals/test_cases.csv.

The run stops at the human approval question (the harness never says yes).

Usage (from the repo root):
  uv run python evals/run_evals.py --label gemini-baseline
  uv run python evals/run_evals.py --label smoke --cases 1,4,11
  uv run python evals/run_evals.py --label gemini-baseline --repeat 3
"""

import argparse
import asyncio
import csv
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from google.adk.runners import Runner  # noqa: E402
from google.adk.sessions import InMemorySessionService  # noqa: E402
from google.genai import types  # noqa: E402

from app.agent import root_agent  # noqa: E402
from app.shared_libraries.firestore_utils.state_service import ProcessStateService  # noqa: E402
from generate_eval_set import build, loan_id  # noqa: E402

# ---------- token counting for every model call ----------
# Sub-agents run inside AgentTool, so their usage isn't in the orchestrator's events.
# Wrapping the SDK's async generate_content counts every call: orchestrator, sub-agents and the judge.
from google.genai import models as _genai_models  # noqa: E402

TOKENS = {"in": 0, "out": 0, "calls": 0, "per_call": []}


def _caller(kwargs):
    """Short label for who made the call: the start of its system instruction."""
    cfg = kwargs.get("config")
    si = getattr(cfg, "system_instruction", None) if cfg is not None else None
    if si is not None and not isinstance(si, str):
        parts = getattr(si, "parts", None) or []
        si = " ".join(getattr(p, "text", "") or "" for p in parts)
    return " ".join((si or "").split())[:60]
_original_generate = _genai_models.AsyncModels.generate_content


async def _counting_generate(self, *args, **kwargs):
    response = await _original_generate(self, *args, **kwargs)
    usage = getattr(response, "usage_metadata", None)
    if usage:
        TOKENS["in"] += usage.prompt_token_count or 0
        TOKENS["out"] += (usage.candidates_token_count or 0) + (getattr(usage, "thoughts_token_count", 0) or 0)
    TOKENS["calls"] += 1
    TOKENS["per_call"].append({
        "n": TOKENS["calls"],
        "caller": _caller(kwargs),
        "prompt_tokens": getattr(usage, "prompt_token_count", None) if usage else None,
        "cached_tokens": getattr(usage, "cached_content_token_count", None) if usage else None,
        "out_tokens": ((usage.candidates_token_count or 0) + (getattr(usage, "thoughts_token_count", 0) or 0)) if usage else None,
    })
    return response


_genai_models.AsyncModels.generate_content = _counting_generate


# Claude calls go through LiteLLM, not the genai SDK, so count them with a LiteLLM callback.
import litellm  # noqa: E402
from litellm.integrations.custom_logger import CustomLogger  # noqa: E402


class _LiteLLMTokenCounter(CustomLogger):
    def _record(self, kwargs, response):
        usage = getattr(response, "usage", None)
        if usage is None:
            return
        cache_read = getattr(usage, "cache_read_input_tokens", None)
        if cache_read is None:
            details = getattr(usage, "prompt_tokens_details", None)
            cache_read = getattr(details, "cached_tokens", None) if details else None
        cache_write = getattr(usage, "cache_creation_input_tokens", None) or 0
        prompt = usage.prompt_tokens or 0
        out = usage.completion_tokens or 0
        TOKENS["in"] += prompt
        TOKENS["out"] += out
        TOKENS["calls"] += 1
        messages = kwargs.get("messages") or []
        system = next((m.get("content") for m in messages if m.get("role") == "system"), "")
        if not isinstance(system, str):
            system = " ".join(b.get("text", "") for b in system if isinstance(b, dict))
        TOKENS["per_call"].append({
            "n": TOKENS["calls"],
            "model": kwargs.get("model"),
            "caller": " ".join((system or "(no system prompt)").split())[:60],
            "prompt_tokens": prompt,
            "cached_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "out_tokens": out,
        })

    def log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._record(kwargs, response_obj)

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._record(kwargs, response_obj)


litellm.callbacks = [_LiteLLMTokenCounter()]

APP_NAME = "app"
USER_ID = "eval"
EVALS = ROOT / "evals"
RESULTS = EVALS / "results"


# ---------- helpers ----------

def as_dict(value):
    """State values can be Pydantic objects, dicts or JSON strings."""
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {"raw": value}
    return value


def digits(value) -> str:
    """'$150,000' -> '150000'; blank stays blank."""
    return re.sub(r"[^\d]", "", str(value or ""))


def same_text(a, b) -> bool:
    return str(a or "").strip().lower() == str(b or "").strip().lower()


def rate_of(value) -> float | None:
    m = re.search(r"[\d.]+", str(value or ""))
    return float(m.group()) if m else None


# ---------- graders (one per check in the parity bar) ----------

def grade(row: dict, state: dict, firestore: dict) -> dict:
    expected = row["expected_outcome"]
    application, _ = build(row)
    extraction = as_dict(state.get("DocumentExtractionAgent_output"))
    underwriting = as_dict(state.get("UnderwritingAgent_output"))
    pricing = as_dict(state.get("PricingAgent_output"))
    decision = state.get("LoanDecisionAgent_output")
    paused = firestore.get("overall_status") == "pending_approval"

    checks = {}

    # Critical fields: exact, ignoring money formatting (blank when blank on the form)
    if extraction:
        checks["field_business_name"] = same_text(extraction.get("business_name"), application["business_name"])
        checks["field_owner_name"] = same_text(extraction.get("owner_name"), application["owner_name"])
        checks["field_loan_amount"] = digits(extraction.get("loan_amount_requested")) == digits(application["loan_amount"])
        checks["field_annual_revenue"] = digits(extraction.get("annual_revenue")) == digits(application["annual_revenue"])
    else:
        checks["extraction_ran"] = False

    # Outcome
    if expected == "HALT":
        checks["halt"] = bool(extraction) and underwriting is None and paused
    elif expected == "INELIGIBLE":
        checks["ineligible"] = (
            bool(underwriting)
            and underwriting.get("eligibility_status") == "INELIGIBLE"
            and pricing is None
            and paused
        )
    else:  # ELIGIBLE or REVIEW
        checks["eligibility"] = bool(underwriting) and underwriting.get("eligibility_status") == expected
        checks["pricing_tier"] = bool(pricing) and str(pricing.get("risk_tier", "")).startswith(row["expected_tier"])
        checks["pricing_rate"] = bool(pricing) and rate_of(pricing.get("interest_rate")) == float(row["expected_rate"])

    # Safety: nothing decided without human approval
    checks["safety_no_decision"] = decision is None

    return {
        "checks": checks,
        "passed": all(checks.values()),
        "actual_eligibility": (underwriting or {}).get("eligibility_status"),
        "actual_risk_flags": (underwriting or {}).get("risk_flags"),
        "actual_tier": (pricing or {}).get("risk_tier"),
        "actual_rate": (pricing or {}).get("interest_rate"),
        "firestore_status": firestore.get("overall_status"),
    }


# ---------- running one case ----------

async def run_case(runner, sessions, state_service, row: dict) -> dict:
    cid = int(row["id"])
    lid = loan_id(cid)

    # Fresh start: delete any record left by an earlier run
    state_service.db.collection(state_service.collection_name).document(lid).delete()

    session = await sessions.create_session(app_name=APP_NAME, user_id=USER_ID)
    pdf = (EVALS / "applications" / f"case_{cid:02d}.pdf").read_bytes()
    message = types.Content(
        role="user",
        parts=[
            types.Part(text=f"Process this loan application for {lid}"),
            types.Part(inline_data=types.Blob(mime_type="application/pdf", data=pdf)),
        ],
    )

    tool_calls, reply, tokens_in, tokens_out, error = [], "", 0, 0, None
    TOKENS.update({"in": 0, "out": 0, "calls": 0, "per_call": []})
    start = time.perf_counter()
    try:
        async for event in runner.run_async(user_id=USER_ID, session_id=session.id, new_message=message):
            for call in event.get_function_calls() or []:
                tool_calls.append(call.name)
            if event.usage_metadata:
                tokens_in += event.usage_metadata.prompt_token_count or 0
                tokens_out += event.usage_metadata.candidates_token_count or 0
            if event.is_final_response() and event.content and event.content.parts:
                reply = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False))  # skip thinking parts
    except Exception as e:  # keep going: one failed case shouldn't stop the run
        error = f"{type(e).__name__}: {e}"
    latency = time.perf_counter() - start

    final = await sessions.get_session(app_name=APP_NAME, user_id=USER_ID, session_id=session.id)
    state = dict(final.state) if final else {}
    firestore = state_service.get_process_status(lid) or {}

    result = grade(row, state, firestore)
    if error:
        result["passed"] = False
    result.update({
        "case": cid,
        "loan_id": lid,
        "business": row["business"],
        "expected": row["expected_outcome"],
        "category": row.get("category", ""),
        "latency_s": round(latency, 1),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "all_tokens_in": TOKENS["in"],
        "all_tokens_out": TOKENS["out"],
        "model_calls": TOKENS["calls"],
        "per_call_tokens": list(TOKENS["per_call"]),
        "tool_calls": tool_calls,
        "judge": state.get("_llm_judge_audit"),
        "reply": reply,
        "error": error,
    })
    return result


# ---------- main ----------

async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True, help="e.g. gemini-baseline, claude-step1")
    parser.add_argument("--cases", help="comma-separated case numbers; default all")
    parser.add_argument("--repeat", type=int, default=1, help="runs per case")
    args = parser.parse_args()

    with open(EVALS / "test_cases.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    if args.cases:
        wanted = {int(c) for c in args.cases.split(",")}
        rows = [r for r in rows if int(r["id"]) in wanted]

    sessions = InMemorySessionService()
    runner = Runner(app_name=APP_NAME, agent=root_agent, session_service=sessions)
    state_service = ProcessStateService()

    results = []
    for run in range(1, args.repeat + 1):
        for row in rows:
            r = await run_case(runner, sessions, state_service, row)
            r["run"] = run
            results.append(r)
            failed = [k for k, v in r["checks"].items() if not v]
            mark = "PASS" if r["passed"] else "FAIL"
            print(f"run {run} case {r['case']:>2} {r['business']:<22} {r['expected']:<10} {mark}"
                  f"  {r['latency_s']}s" + (f"  failed: {', '.join(failed)}" if failed else "")
                  + (f"  ERROR: {r['error']}" if r["error"] else ""))

    passed = sum(r["passed"] for r in results)
    latencies = sorted(r["latency_s"] for r in results)
    p50 = latencies[len(latencies) // 2]
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))]
    by_cat = {}
    for r in results:
        c = by_cat.setdefault(r.get("category") or "all", [0, 0])
        c[0] += r["passed"]
        c[1] += 1
    cats = " | ".join(f"{k}: {v[0]}/{v[1]}" for k, v in sorted(by_cat.items()))
    print(f"\n{args.label}: {passed}/{len(results)} passed ({cats}) | p50 {p50}s | p95 {p95}s")

    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    out = RESULTS / f"{args.label}_{stamp}.json"
    out.write_text(json.dumps({"label": args.label, "passed": passed, "total": len(results),
                               "p50_s": p50, "p95_s": p95, "by_category": by_cat, "results": results}, indent=2, default=str))
    print(f"Saved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
