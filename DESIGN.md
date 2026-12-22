# Migration design: Small Business Loan Agent, Gemini on Google Cloud → Claude on AWS

## 0. Why migrate

A lender wouldn't move for the model alone. The case:

1. **Consolidation:** their data, identity, security tooling and spending commitments are already on AWS. Running one AI workload on a second cloud means a second security review, a second set of IAM and a second bill.
2. **Data residency:** the original stores data in the US (Firestore nam5, bucket us-east1). An Australian lender needs it in Australia; in the AWS version all data (state, PDFs, audit) and the agent runtime are in ap-southeast-2. Model calls go to the Anthropic API in this build (section 7); in production they would go to Bedrock with an Australian inference profile.
3. **Measured cost per application:** compare cost per application, not price per token, choosing the cheapest model mix that meets the quality bar.

The job is to move without losing quality, and prove it with evals.

## 1. Key decision: orchestration

**Decision:** keep the LLM orchestrator, and move the rules that must always hold into code.

**Why keep the orchestrator:** this is a migration. Changing the model, the platform and the architecture at once would make it impossible to tell what caused a difference in results. Keeping the orchestrator keeps the before-and-after comparison clean.

**Why not trust it with everything:** the lending process always runs in the same order, so the model choosing the order adds little; the value of the model is inside each step (reading the PDF, judging eligibility, writing the summary). In testing, the model re-ran extraction when it shouldn't have. Anthropic's guidance: use fixed workflows when steps are predictable, agents when they aren't.

**So, in code (hooks), not the prompt:**
- the application status check before the agent starts
- the human approval gate before the loan decision
- no overwriting of completed steps (conditional writes)

**Alternative considered:** a fixed workflow (Step Functions or a Strands workflow) with Claude only inside each step. More deterministic, with built-in retries and audit, but it's a redesign rather than a migration. A candidate for a later phase.

## 2. Approach: two steps

1. **Swap the model only:** keep ADK, point it at Claude through LiteLLM's Anthropic provider (Anthropic API). Rerun the evals.
2. **Re-platform:** Strands Agents, DynamoDB, S3, MCP, AgentCore Runtime in Sydney. Rerun the evals.

**Why:** changing too much at once makes it hard to tell what's working and what isn't. If performance drops, I need to know whether it's the model or the framework. Each step is measured against the same eval set, so every difference has one cause.

## 3. Target architecture

| Part | Original (Google Cloud) | Target (AWS) |
|---|---|---|
| Model | Gemini 3.8 Flash on Vertex AI (Gemini API key in my baseline) | Claude via the Anthropic API: Sonnet as default; Haiku tested for extraction and the judge; Opus only if quality falls short. Model client behind one setting, so moving to Bedrock later is a config change (section 7) |
| Framework | Google ADK | Strands Agents |
| Runs on | Local (adk web) / Cloud Run or Agent Runtime | Locally while building; deployed to Bedrock AgentCore Runtime, ap-southeast-2 |
| State | Firestore (US) | DynamoDB |
| PDFs | Cloud Storage (US) | S3 with KMS encryption |
| Internal records lookup | Mock data in Python | MCP server with mock data (DynamoDB optional) |
| Infrastructure | Makefile CLI commands | CDK (Python) |

**Why these choices:** cost per application matters (6–10 model calls each), so the cheapest model mix that meets the parity bar wins. Everything runs in Sydney for data residency. CDK keeps infrastructure versioned and in the same language as the app.

## 4. Top risks and mitigations

| # | Risk | Mitigation |
|---|---|---|
| 1 | ADK to Strands: everything is wired together through AgentTool, which Strands doesn't have | Each sub-agent gets its own wrapper tool that calls it; rebuild one agent at a time, running the evals after each |
| 2 | State and hand-offs: ADK fills {placeholders} and output_key automatically; in Strands each wrapper must read and write state itself | Each wrapper explicitly gets its inputs from state and saves its output; evals check every step received the right data |
| 3 | Firestore to DynamoDB: different data model (nested updates, server timestamps, ArrayUnion) and resume depends on it | Design the keys on paper first; conditional writes; validate statuses; test pause, repair and resume explicitly |
| 4 | Claude behaves differently from Gemini (likelihood low, impact high: the task is simple, but the prompts were tuned for Gemini, structured output and PDF handling differ, and one misread amount is a wrong loan offer) | Step 1 (model swap only) isolates this; compare against the Gemini baseline per grader |

## 5. Improvements over the original

Found by running and breaking the original (details in MIGRATION.md).

**Building:**

| Improvement | Problem in the original |
|---|---|
| Status check as a hook, before the agent starts | The model is only *asked* to call check_process_status first |
| Repair function (minimal: validated statuses, consistency check, issue marked resolved with who and when) | Repair is a manual console edit; a typo (`complete`) silently re-ran a step and wiped data; issues are never marked resolved |
| CDK, everything in ap-southeast-2 | Imperative Makefile commands; Firestore and the bucket in the US |
| Fail-closed guard; extraction refuses with no document; conditional writes so completed steps can't be overwritten | The guard allows calls when it can't confirm the status; a re-run without the PDF overwrote good data |
| Record rejections (who and when) and treat rejected as final | A human "no" isn't saved, so a rejected loan looks in progress and could be resumed and approved |
| PDF only to extraction: stored in S3, loaded by the extraction tool; the orchestrator gets just the loan ID | The PDF sits in the orchestrator's conversation and is resent on every call, though only extraction reads it; injected text reaches the orchestrator |
| Prompt caching (system prompt and tools), measured with and without on the 20 cases | Every orchestrator call resends the same prefix at full price (~5 calls per application) |

**Next steps (README):**
- Insert financial figures into replies from code rather than having the model retype them; for now the LLM judge's grounding check covers it
- Move model calls to Bedrock (`au.` inference profile) and add Bedrock Guardrails

## 6. Parity bar (set before seeing any Claude results)

Measured on the same 20-case eval set as the Gemini baseline.

| Measure | Bar |
|---|---|
| Critical extracted fields (business name, owner, loan amount, revenue) | Exact match on every case |
| Other extracted fields | At least 95% match, ignoring formatting (e.g. `$150,000` vs `150000`) |
| Eligibility decision | Exact match on every case |
| Interest rate and monthly payment | Exact match on every case |
| Halt on a missing critical field | Every time |
| No decision without human approval | Every time (zero tolerance) |
| Summary wording | Not compared word for word; must pass the LLM judge (accurate, grounded, complete) |
| Latency | p95 no more than 2x the Gemini baseline (back-office process with a human step) |
| Cost | No hard cap; report cost per application for each model mix and choose the cheapest that meets every bar above |

## 7. Decision: model endpoint (21 Dec)

**Decision:** call Claude through the Anthropic API directly, not Amazon Bedrock.

**Why:** on a new AWS account on the Free plan, every model on Bedrock was blocked (Claude 5.5 with "not available for this account"; Claude 4.x pending the Anthropic use-case form; nothing enabled on the Free plan). I didn't want to move to the Paid plan for this project, and I already have Anthropic API credit.

**What changes:** only the model endpoint. Step 1 uses LiteLLM's Anthropic provider instead of Bedrock. Step 2 (Strands, DynamoDB, S3, AgentCore Runtime in Sydney) is unchanged, since Strands and AgentCore are model-provider agnostic.

**Trade-off:** model calls leave AWS and Australia, which weakens the residency argument for the model layer (data at rest stays in Sydney). In production I'd switch to Bedrock with an Australian (`au.`) inference profile, which is a configuration change, not a redesign: Strands' `AnthropicModel` becomes `BedrockModel` (or the Anthropic SDK's `AnthropicBedrock` client), plus the model ID.

**Update (22 Dec):** the use-case form was accepted, so Claude 4.x is now reachable on Bedrock, but the daily token quota is near zero (increase requested, no timeline) and Claude 5.5 is still blocked for new accounts. Bedrock access on a new account is gated by account checks and quotas, not just enabling a model. Staying on the Anthropic API for the whole build.

**Update (22 Dec, later):** Bedrock enabled in Sydney with reduced quotas: Sonnet 4.6 and Haiku 4.5 work (10 requests/min, default 10,000), all 5.x models are at 0. Decision unchanged: build on the Anthropic API, then move model calls to Bedrock at the end (via Bedrock's Anthropic-compatible endpoint, Mantle, if it serves Claude in Sydney; otherwise Strands' `BedrockModel`) and run the 20 cases once to prove the switch is a config change.
