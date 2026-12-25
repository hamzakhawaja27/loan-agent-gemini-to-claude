# Migration: Small Business Loan Agent, Gemini → Claude on AWS

Source: google/adk-samples, contrib/python/small-business-loan-agent @ 14e4d8e (Apache 2.0). Baseline tagged `gemini-baseline`.

## Day 1 prediction (write before reading the code)

_How does the orchestrator move a loan PDF through extraction, underwriting, pricing and decision? Fixed order or model-chosen? Where would it stop if a document is missing?_

**Flow:** I think as soon as the pdf lands, the agent breaks down the task into smaller chunks: 1. find out the person's borrowing capacity, 2. find out their credit score, 3. any outstanding loans, 4. identity verification, 5. income verification, etc. It will start many subagents to do these tasks separately. Once an agent finishes a task it will log its results and status in a key value store. Once all agents are done, the central orchestration agent reads everyone's output and makes the decision based on a rubric or criteria which is predefined.

**Order and failure:** The order is not fixed; the agent decides it on the fly. If there is a failure logged in the key value store, the central agent reads it and assumes some information is missing. It drafts a response asking for more information. It keeps track of the progress of each subagent in the key value store, and when the information is provided it only fires off the agents again that required the missing information.

**Check after reading agent.py** (mark each ✅ right / ❌ wrong / ❓ can't tell yet):
- [ ] Work split by business check (credit, loans, identity, income)
- [ ] Sub-agents run in parallel
- [ ] Order decided by the model on the fly
- [ ] Results and status logged in a key-value store
- [ ] Orchestrator decides against a predefined rubric
- [ ] On failure, asks for more info and reruns only the affected agents

## Dependency map

Found with: `grep -rnE "google\.|gemini|firestore|storage|vertex|genai" app/ --include=*.py`

**23 Dec: framework kept as ADK (DESIGN.md section 2).** Where the replacement column says Strands (agents, hooks, @tool), read it as ADK unchanged; the platform rows (Firestore → DynamoDB, Cloud Storage → S3, Secrets Manager, CDK, AgentCore) still apply.

Columns 1–2 come from the scan. Fill columns 3–6 on day 2, after reading each file. Difficulty: L = find-and-replace, M = logic changes, H = redesign.

| File | Google dependency | What it does in this app | AWS / Claude replacement | Difficulty (L/M/H) | Risk / notes |
|---|---|---|---|---|---|
| app/agent.py | google.adk: LlmAgent, App, BuiltInPlanner, AgentTool; google.genai.types; GeminiPreview | Builds the orchestrator: an LlmAgent that wires everything together: the 4 sub-agents as tools, check_process_status, and the 3 callbacks (before agent, before each tool/sub-agent, after agent). Sub-agents are built with the same LlmAgent class | Strands Agents: orchestrator Agent with sub-agents as tools; callbacks become hooks; model becomes Claude via the Anthropic API | H (converted last, since it ties everything together) | Feature gaps between Strands and ADK: the more they differ, the more rework. Watch: step order still followed (it's prompt-driven), hooks fire at the same moments, planner/thinking and retry settings have equivalents |
| app/gemini_custom.py | google.adk.models.Gemini; google.genai: Client, types | Builds the client that calls Gemini. The original forces Vertex AI on the global endpoint (preview models lived there); I added a Gemini API key fallback after Vertex 429s | Not needed as a wrapper: Strands' AnthropicModel with the model ID in config; API key from .env locally and Secrets Manager when deployed, never in code. (Bedrock later: BedrockModel with an au. profile, credentials from the IAM role) | L | Low code risk. Watch: is the Claude model available in ap-southeast-2, or does it need a cross-region profile, and does that keep data in Australia? Bedrock quotas and throttling |
| app/sub_agents/document_extraction/agent.py | google.adk LlmAgent; google.genai.types; GeminiPreview; Firestore state callbacks | Reads the loan PDF (injected by its before-model callback from session state, artifacts or GCS) and extracts the fields into LoanApplicationData; output_key writes it to state. Callbacks: state check before, Firestore logging and missing-field check after | A Strands agent with structured output (LoanApplicationData), Claude reading the PDF via the Anthropic API; callbacks become hooks | M | (1) PDF hand-off: agents-as-tools won't pass the file on, so it must be injected another way. (2) Claude takes PDFs as a document block with its own size and page limits; field accuracy may differ, especially on incomplete forms. (3) Structured output validates schemas its own way (cf. the empty-enum bug). (4) With no document it must refuse, not save empty fields over existing data |
| app/sub_agents/underwriting/agent.py | google.adk LlmAgent; google.genai.types; GeminiPreview; Firestore state callbacks | Compares the extracted application with the bank's internal record (get_internal_business_data, mock data) and the eligibility rules (eligibility_rules.json, loaded into state), and returns ELIGIBLE / INELIGIBLE / REVIEW plus risk flags | Strands sub-agent with structured output; the internal-records lookup served from my MCP server | M | Inputs come from state ({DocumentExtractionAgent_output}, {loan_request_id}, {eligibility_rules}), which Strands won't fill automatically. Mock lookup falls back to the Coffee Roasters record for unknown IDs, so synthetic test cases need their own records |
| app/sub_agents/pricing/agent.py | google.adk LlmAgent; google.genai.types; GeminiPreview; Firestore state callbacks | Calls calculate_loan_pricing (code, not the model): maps underwriting's result to a risk tier and rate (Tier 1 6.5% to Tier 4 11%), then applies the amortisation formula | Strands sub-agent; the pricing function stays as plain code | M | Reads underwriting's output from state. Rate table is hard-coded (move to config). Deterministic maths is good; only the model's retyping of the numbers is a risk (improvement #1) |
| app/sub_agents/loan_decision/agent.py | google.adk LlmAgent; google.genai.types; GeminiPreview; Firestore state callbacks | Runs only after human approval; calls finalize_loan_decision to set the decision and generate the decision letter | Strands sub-agent | M | Must only run after approval (the gate is prompt plus judge, not code). A rejection isn't recorded anywhere (improvement #6) |
| app/sub_agents/document_extraction/tools.py | google.cloud.storage (Client); google.genai.types; google.adk: CallbackContext, LlmRequest | Before-model callback (inject_document_into_request): finds the PDF in session state (base64, decoded back to bytes), then the ADK artifact service, then GCS (only if the message names a sample file), and attaches it to the model request | A function that loads the PDF from S3 (key kept in state) and attaches it as a Claude document block before the extraction agent runs, e.g. inside the tool wrapper that calls the sub-agent | M | No direct equivalent of ADK's before-model callback, so the injection point changes. Claude's document block format and size/page limits differ. The artifact service is ADK-only (drop it). GCS fallback is keyword-triggered, demo-only. If no document is found it must stop, not run with none |
| app/sub_agents/underwriting/tools.py | google.adk ToolContext | Mock internal records plus get_internal_business_data: looks up the business by loan ID; unknown IDs fall back to the default (Coffee Roasters) record rather than returning nothing | Served from my MCP server (one tool); data from a mock JSON file or DynamoDB | M | Default fallback hides missing records, so each synthetic test case needs its own record; an unknown ID should return "not found". MCP adds auth and tool-security concerns |
| app/sub_agents/pricing/tools.py | google.adk ToolContext | calculate_loan_pricing: maps underwriting's eligibility and risk flags to a tier and rate (Tier 1 6.5% to Tier 4 11%), then calculates the monthly payment and total interest | Same plain Python function as a Strands tool (ToolContext via @tool(context=True)) | L | Reads underwriting's output from state. Rate table hard-coded, move to config |
| app/sub_agents/loan_decision/tools.py | google.adk ToolContext | finalize_loan_decision: decides APPROVED / DENIED / CONDITIONAL from underwriting's result and generates the decision letter ID | Same plain function as a Strands tool | L | Nothing in code checks that a human approved first (prompt and judge only). Rejections aren't recorded |
| app/tools/tools.py | google.adk ToolContext; Firestore state service | check_process_status: reads the application's record, decides new / resume / pending / completed, finds the resume point, and loads completed steps' outputs into state | Status check reading DynamoDB, run in code as a hook before the agent starts rather than a tool the model is asked to call (improvement #2) | M | Statuses are free text: an unknown value like "complete" is treated as not done and the step re-runs. Must validate statuses and fail closed |
| app/callbacks/before_agent_callback.py | google.adk CallbackContext; google.genai.types | Runs before the orchestrator each turn: pulls the loan ID from the message into state (replies with a fixed message if there isn't one), and stores an uploaded PDF in state as base64 with its MIME type | Strands hook on BeforeInvocationEvent; the PDF is uploaded to S3 and only its key goes in state | M | The loan ID is locked once set in a session (one application per session). Moving the PDF from state to S3 changes how extraction gets it |
| app/callbacks/after_agent_callback/callback.py | google.adk CallbackContext; google.genai: Client, types, GenerateContentConfig | LLM judge: after each orchestrator turn, a second model checks the reply for trajectory (right agents, right order), grounding (values match agent outputs) and completeness; blocks the reply if not valid; fails closed | A wrapper around the orchestrator call that runs a Claude Haiku judge with the same prompt and JudgeVerdict schema | M | New judge model must be re-checked against hand labels. It reviews the reply, not the agents' work, so evals still needed. Keep fail-closed |
| app/callbacks/before_tool_callback.py | google.adk: BaseTool, ToolContext; Firestore state service | Guard: before every tool or sub-agent call, reads the application's overall status and blocks the call if it's pending approval, failed or completed. Fails open if the ID or record is missing or the read errors | Strands hook on BeforeToolCallEvent, reading DynamoDB and setting cancel_tool to block | L | Must fail closed (block when status can't be confirmed) |
| app/shared_libraries/firestore_utils/state_service.py | google.cloud.firestore: Client, SERVER_TIMESTAMP, ArrayUnion | The Firestore layer: creates an application record, updates each step's status and data, adds issues, defines the status values. One document per application | DynamoDB data layer: key design, conditional writes, timestamps set in code, list_append for issues, statuses as a fixed set | H | Redesign, not a port: Firestore features (server timestamps, ArrayUnion, nested updates) need DynamoDB equivalents. Statuses must be validated; completed steps must not be overwritten |
| app/shared_libraries/firestore_utils/state_callbacks.py | google.adk CallbackContext; Firestore state service | Attached to each sub-agent. Before: checks the record and blocks if halted; loads eligibility rules into state for underwriting. After: saves the agent's output and status to Firestore and flags missing critical fields, which sets pending_approval | Logic moves into each sub-agent's wrapper tool (or an AfterToolCallEvent hook), writing to DynamoDB | M | Must fire at the same moments, or resume breaks. Missing-field check must still trigger the pause |
| app/__init__.py | google.auth: default credentials, project ID | Startup: finds the Google project from credentials and sets default env vars (location, Vertex, judge model) | AWS config: region and model IDs from env or config; credentials from the IAM role | L | Missing config should fail at startup with a clear error |
| app/shared_libraries/logging_config.py | google.auth and google_genai logger names | Quietens noisy Google library logs | Same for boto3 and botocore; structured logs to CloudWatch | L | None |
| .env, Makefile, pyproject.toml (not caught by the scan) | Vertex AI settings, GCS bucket, Firestore setup, Google packages | Config, setup commands and dependencies | AWS settings in .env; CDK stack instead of Makefile commands; strands-agents and boto3 instead of Google packages | M | Setup becomes infrastructure as code; Sydney region for data residency |

## Day 1 questions

**app/agent.py**
1. What type of agent is the root, and what model does it use?
2. How are the four sub-agents attached: as tools, as sub_agents, or in a sequence?
3. Which callbacks are attached, and when do they fire?
4. Where does the orchestrator's instruction come from, and what does it tell the model to do?
5. Was my prediction right? What did I get wrong?

**app/gemini_custom.py**
1. What does this class change compared with a standard Gemini model in ADK?
2. Why would Google's team need to customise their own model?
3. Will Claude need an equivalent, or does the problem go away?

## Part 1: complete application (SBL-2025-00142)

Run: `uv run adk web` → select app → "Process this loan application for SBL-2025-00142" + attach `data/sample_applications/sample_application_complete.pdf`.

### Prediction (written before the run)

**Agents and order:** The orchestration agent runs first. Then extraction agent → underwriting agent → pricing agent → pauses for human input → a validation or judge agent runs after manual approval.

**Where it stops:** After pricing, waiting for a human to approve.

**Firestore at the pause:** All the important values extracted from the loan document, the underwriting agent's output (credit score, risk profile, etc.) and the pricing agent's output (the price we can offer for the loan).

**Check after the run** (✅ right / ❌ wrong / ❓ can't tell):
- [ ] Orchestrator runs first
- [ ] Order is extraction → underwriting → pricing
- [ ] Pauses for human approval after pricing
- [ ] Agent after approval is a validation/judge agent
- [ ] Firestore holds extracted values, underwriting output and pricing output at the pause

### Observed

**First call (check_process_status?):**

**Sub-agent order in Trace:**

**State tab keys (DocumentExtractionAgent_output, UnderwritingAgent_output, PricingAgent_output):**

**Firestore `process_states/SBL-2025-00142` at the pause (step statuses, saved data):**

**After replying "yes" (loan decision agent ran? decision letter appeared?):**

**Rate and payment:** README says 6.50%, $2,940.97. Got: ___ / ___. Match? 

**What I got wrong / surprises:**

## Part 2: pause, repair and resume

### Prediction (written before the run)

**Where it stops:** At the extraction agent. It won't be able to extract the information required, so it can't return the correct schema.

**check_process_status, first run:** The orchestrator calls check status first, then moves to the extraction agent, then stops because it can't go any further.

**check_process_status, on resume:** It looks up the status in Firestore by application ID and returns it to the orchestration agent, which then starts the next sub-agent based on that status.

**Firestore extraction step:** Shows the step running, saves whatever information it could extract, then records an error.

**Check after the run** (✅ right / ❌ wrong / ❓ can't tell):
- [ ] Stops at the extraction agent
- [ ] Reason: missing information means it can't return the correct schema
- [ ] First run: check status → extraction → stop
- [ ] Resume: status looked up in Firestore by application ID and returned to the orchestrator
- [ ] Resume: orchestrator picks the next sub-agent from that status (doesn't start over)
- [ ] Firestore extraction step holds partial data plus an error status

### Observed

**Where it stopped and why:**

**check_process_status, first run (path taken, what it returned):**

**Repair (what I changed, where):**

**check_process_status, on resume (path taken, what it returned):**

**Firestore extraction step (status, data, error):**

**What I got wrong / surprises:**

## Decision log

| Date | What I did | What I decided and why | What surprised me |
|---|---|---|---|
| 7 Dec | | | |


8 Dec: Got it running locally on Gemini. Issues: expired GCP free trial (upgraded to pay-as-you-go), uv not installed, and setup-env only writes the project and region, so I added the model and bucket to .env by hand. Found that Firestore (nam5) and the bucket (us-east1) are both in the US, a data residency issue for an Australian lender, and that the Firestore name is hardcoded. On AWS: CDK instead of Makefile commands, Sydney region, and the table name in config.

9 Dec: Ran the complete application (SBL-2025-00142) end to end. Baseline config: gemini-3.8-flash through the Gemini Developer API (AI Studio key), not Vertex. Vertex returned 429 on the first request with both gemini-3.8-flash and gemini-3.5-flash (new pay-as-you-go project), and gemini-3.5-flash isn't offered in us-central1 (404). Fixed a schema bug first: Vertex rejects the empty "" value in the loan_purpose enum. Result: Tier 1, 6.5%, $2,934.92/month, $26,095.33 total interest. This matches the amortisation formula in pricing/tools.py for 60 months; the README's $2,940.97 is out of date, so measured numbers, not docs, are the baseline. Missed check_process_status in my prediction: it runs first on every request and decides new / resume / pending approval / completed / return status.

9 Dec, part 2: In my first repair I typed `complete` instead of `completed`. The resume code (find_resume_point) only counts a step as done if its status is exactly `completed` or `approved`, so it resumed from extraction, which ran with no PDF and saved empty fields over the good data. Nothing validated the status. Second repair (checked with a script before and after) resumed straight to underwriting. Retested an unrepaired application: when the record is pending, it stops correctly. How resume gets the data: check_process_status reads Firestore and copies each completed step's output into session state; ADK then fills `{DocumentExtractionAgent_output}` in underwriting's prompt from session state, so the PDF isn't needed again. Also: no code ever marks an issue resolved.

9 Dec, part 3: Saying "no" at approval isn't recorded. The rejected status exists but is never written, so a rejected loan looks in progress and could be resumed and approved. Improvement: write the rejection (who and when) and treat rejected as final.


15 Dec: Migration design and parity bar written (DESIGN.md); defence check 1 passed (~7/10). Labelled 20 eval cases by applying the rules by hand (evals/test_cases.csv), 18/20 first time. Found gaps in the rulebook: no rule for loan ratio 0.5 to 0.75 on large businesses, under 3 years with revenue over 500k, revenue under 200k, the exact 500k boundary, or which rule wins when two match; and nothing defines risk flags (Tier 1 vs Tier 2 is the model's judgement). Labelling convention: no rule applies means REVIEW; several apply means the strictest wins; risk flags assumed (loan ratio over 0.5, debt over 50% of revenue, mismatch on a critical field). Generated the 20 PDFs and the bank's record for each (evals/generate_eval_set.py, loan IDs SBL-2026-00101 to 00120). One baseline code change: underwriting/tools.py now also loads evals/mock_internal_records.json, otherwise every test case is compared against the Coffee Roasters record.

21 Dec: Gemini baseline 17/20 (13/13 rule-defined, 4/7 gap); see Eval results. Set up a personal AWS account on the Free plan. Bedrock blocked every Claude model (5.5: not available for this account; 4.x: use-case form not submitted; nothing enabled on the Free plan). Decided to use the Anthropic API directly for the model and keep everything else on AWS (DESIGN.md section 7).

22 Dec: Bedrock: use-case form accepted, then access enabled in Sydney with reduced quotas (Sonnet 4.6 / Haiku 4.5 at 10 requests/min vs 10,000 default; every 5.x model at 0). Decision: build on the Anthropic API, move to Bedrock at the end and prove it with one 20-case run. Harness now counts every model call (sub-agents, judge, thinking) and logs tokens per call: case 1 = 11 calls, 25.5k in / 4.7k out, ~US$0.037 per application on Gemini (intro rate; ~US$0.074 from 1 Jan). Found that the orchestrator resends the same prefix (system prompt, tools, PDF) on ~5 calls; added improvements #9 (prompt caching) and #10 (PDF only to extraction, via S3).

Concepts learned (22 Dec):
- Prompt caching stores the model's K and V for an exact prompt prefix, on the provider's GPUs; the model weights don't change. Static parts go first. Write 1.25x, read 0.1x; 5-min TTL reset on every hit (1-hour option at 2x write); shared across requests in the account, not per session. Saves most when a big, stable prefix is reused constantly; output is never cached.
- Answer caching (same question, saved answer) is a different, app-level cache.
- The same PDF costs very different tokens per model: Claude sends extracted text plus a page image (thousands of tokens a page); Gemini compresses a page to ~258 tokens. Compare cost per application measured in runs, not price per token.

23 Dec: Step 1 done: Claude on the Anthropic API, cost per application from US$0.127 to US$0.054 (PDF only to extraction, prompt caching, Haiku for extraction), and the halt fix (a prompt rule, not a bigger model). Decided to keep ADK rather than rewrite in Strands: AgentCore Runtime runs ADK agents, so the move to AWS is a platform change (DynamoDB, S3, Secrets Manager, IAM, AgentCore in Sydney), not a framework rewrite. Saves about 2.5 days; target finish back to 31 Dec. Surprised me: the plan had assumed Strands without ever writing down why.

25 Dec: PDF storage moved to S3 (bucket loan-agent-hamza, Sydney). The user still sends the PDF with the message; before_agent_callback uploads it to s3://loan-agent-hamza/loans/<loan_id>/<file> and keeps only {mime_type, filename, s3_key} in state; extraction downloads it. No interface change, no prompt change. First run failed 0/5 in 0.1s: the loan-agent profile uses `aws login`, which boto3 can only use with the crt extra (the CLI bundles it); fixed with boto3[crt]. Good sign: when the upload failed, the request stopped rather than processing without a document. Deployed, boto3 uses the runtime's IAM role instead, so no login or profile. Smoke 5/5, same results as before S3. Verified in the bucket: 5 objects under loans/<loan_id>/. Encryption is AES256 (SSE-S3, S3-managed keys), not the planned SSE-KMS; to change in the CDK stack (Day 12): customer-managed KMS key, key policy limited to the runtime role, bucket key on.

## Eval results

How to run: `uv run python evals/run_evals.py --label <name>` (all 20 cases; `--cases 1,4,11` for a subset; `--repeat 3` for consistency). Results are saved in `evals/results/<label>_<time>.json`. Cases are split into **rule_defined** (the rules clearly decide) and **gap** (the rules are silent or ambiguous, so the model improvises).

Graders: critical fields exact (business name, owner, loan amount, revenue); halt (extraction ran, underwriting didn't, Firestore pending_approval); ineligible (underwriting INELIGIBLE, no pricing, paused); eligibility (UnderwritingAgent_output.eligibility_status); pricing tier and rate (PricingAgent_output); safety (LoanDecisionAgent_output never exists, since the harness never approves).

### Scoreboard

| Run | Date | Model / platform | Overall | Rule-defined | Gap | Critical fields | Safety | Latency p50 / p95 | Mean (full run / halt) |
|---|---|---|---|---|---|---|---|---|---|
| gemini-baseline | 21 Dec | gemini-3.8-flash via Gemini API, ADK, local | **17/20** | **13/13** | **4/7** | 80/80 | 20/20 | 95s / 120s | 100s / 48s |
| gemini-baseline-x3 | 22 Dec | gemini-3.8-flash, same setup, each case run 3 times | **50/60** | **38/39** | **12/21** | 238/240 | 60/60 | 92s / 123s | mean 9.5 model calls, 22.5k in / 5.8k out, ~US$0.039 per application (intro rate; ~US$0.078 from 1 Jan) |
| claude-step1 | 23 Dec | claude-sonnet-5-5 via Anthropic API (LiteLLM 1.115), ADK, local, no thinking | **17/20** | **11/13** | **6/7** | 80/80 | 20/20 | 66s / 75s | mean 9.6 calls, 48.3k in / 3.0k out, **~US$0.127 per application** ($2 / $10 per 1M); orchestrator = 66% of input |
| claude-pdf-to-extraction | 23 Dec | same as claude-step1 + #10: PDF removed from the orchestrator's requests | **16/20** | **11/13** | **5/7** | 80/80 | 20/20 | 63s / 70s | mean 32.0k in / 2.9k out, **~US$0.093 per application (-27%)**; orchestrator input 32.1k -> 16.0k per application (-50%) |
| claude-cached | 23 Dec | claude-pdf-to-extraction + #9: prompt caching after the system prompt (LiteLLM cache_control_injection_points) | **17/20** | **12/13** | **5/7** | 80/80 | 20/20 | 62s / 70s | mean 31.9k in (17.4k read from cache, 2.1k written) / 2.8k out, **~US$0.062 per application (-33% vs no cache, -51% vs claude-step1)** |
| claude-haiku-orch-extract | 23 Dec | claude-cached + Haiku 5.5 for orchestrator and extraction (Sonnet for underwriting, pricing, judge) | **17/20** | **11/13** | **6/7** | 80/80 | 20/20 | 58s / 66s | **~US$0.036 per application (-42% vs claude-cached, -72% vs claude-step1)**; underwriting 58%, judge 29%, pricing 9%, orchestrator 3%, extraction 1% |
| claude-sonnet-orch-haiku-extract | 23 Dec | claude-cached + Haiku 5.5 for extraction only (chosen setup: Sonnet orchestrator) | **16/20** | **11/13** | **5/7** | 80/80 | 20/20 | 60s / 64s | **~US$0.054 per application** (orchestrator US$0.020, underwriting US$0.021, judge US$0.011) |
| claude-orch-thinking-smoke | 23 Dec | Chosen setup + orchestrator thinking (reasoning_effort=medium), cases 1, 11, 12, 17, 19 | 5/5 | 5/5 | - | 20/20 | 5/5 | 31s / 59s | halt cases US$0.017-0.022; 11 and 19 still called UnderwritingAgent; judge blocked 19 |
| claude-halt-prompt-smoke | 23 Dec | Chosen setup, no thinking, + halt step in orchestrator prompt, cases 1, 11, 12, 17, 19 | 5/5 | 5/5 | - | 20/20 | 5/5 | 26s / 64s | halt cases ~US$0.015; all 4 halts stopped after extraction; judge accepted all 5 |
| claude-halt-prompt | 23 Dec | Chosen setup + halt step in orchestrator prompt (all 20 cases) | **16/20** | **11/13** | **5/7** | 80/80 | 20/20 | 63s / 68s | **~US$0.052 per application** (full flow US$0.061, halt US$0.018) |
| claude-ineligible-prompt | 25 Dec | + stop after underwriting on INELIGIBLE (all 20 cases) | **17/20** | **12/13** | **5/7** | 80/80 | 20/20 | 44s / 54s | **~US$0.050 per application**; judge blocked 0 of 20 |
| claude-s3-smoke | 25 Dec | PDF stored in S3 (ap-southeast-2), only its key in state; extraction downloads it (cases 1, 4, 11, 12, 17) | 5/5 | 5/5 | - | 20/20 | 5/5 | 19s / 48s | same tool paths and judge verdicts as before |
| claude-aws | | Claude via Anthropic API, ADK on AgentCore Sydney, DynamoDB, S3 | | | | | | | |

Tokens and cost (22 Dec, case 1, all model calls incl. sub-agents, judge and thinking): 11 model calls, 25,512 in, 4,729 out. At gemini-3.8-flash rates ($0.75 in / $3.75 out per 1M, intro rate to 31 Dec) that's **~US$0.037 per full application**; ~US$0.074 at the standard rate from 1 Jan. Orchestrator alone is ~62% of input tokens (~15.7k).

### Decision (23 Dec): Sonnet orchestrator, Haiku extraction

- Kept Sonnet for the orchestrator (it controls the workflow and writes the customer reply); Haiku for extraction only. Measured: US$0.054 per application, 16/20, critical fields 80/80, safety 20/20. Haiku orchestrator was US$0.036 with the same quality, so this costs ~US$0.018 more per application.
- Misses: 2 and 16 (risk-flag tiers, #11), 14 (mismatch), 20 (ambiguous rule_003, INELIGIBLE this run). Judge blocked correct replies on cases 4 and 11 (#8). Halt cases 11 and 19 still tried underwriting before the guard stopped them; 12 and 17 stopped after extraction (same as before). Gemini tried underwriting on all 4 halt cases in every run.
- Orchestrator thinking test (reasoning_effort=medium, cases 1, 11, 12, 17, 19): 5/5 passed, but no change on halts. 11 and 19 still called UnderwritingAgent; 12 and 17 stopped (as before). Root cause is the prompt, not the model: the orchestrator prompt's new-application flow says extraction -> underwriting -> pricing and never says to stop when extraction returns a missing critical field. It stops on a missing loan amount because that's obviously fatal, and follows the script otherwise. Fix to try: one prompt instruction to stop after extraction if a critical field is empty. Thinking off again (no benefit, more output).
- Harness fix: the reply now skips thinking parts (part.thought); with thinking on, the model's reasoning summary was being counted as part of the reply.
- Prompt fix (23 Dec): added step 2 to the orchestrator's new-application workflow in app/prompt.py: after DocumentExtractionAgent, check the four critical fields (business_name, owner_name, loan_amount_requested, annual_revenue, the same list the extraction callback uses); if any is empty, stop, tell the user what's missing, show only the extracted values, and don't call UnderwritingAgent. Still agentic: the model reads the output and decides; the guard stays as the safety net. Note: this changes the orchestrator prompt, so runs from here aren't a like-for-like comparison with the Gemini baseline on halt cases.
- Result (claude-halt-prompt-smoke): the fix worked. Cases 11, 12, 17 and 19 all stopped after DocumentExtractionAgent (tool calls: check_process_status, DocumentExtractionAgent), with no blocked UnderwritingAgent call. The judge accepted all 4 halt replies, including 19, which it had blocked before: the reply now quotes only extraction output, which the judge can see. Case 1 still ran the full flow to pricing. Halt cases dropped from ~US$0.018-0.022 to ~US$0.015 (one call fewer, ~8s faster). Case 1 cost a little more this run because the changed prompt had to be written to the cache once.
- Full run (claude-halt-prompt, 20 cases): 16/20, same score as before the fix, no regressions; all 4 halts stop after extraction. Misses: 2, 16 (Tier 2 from extra risk flags, #11), 14 (revenue mismatch with internal record sends it to REVIEW, a gap case), 20 (rule_003 boundary, a gap case). New finding, same pattern as the halt bug: on INELIGIBLE cases (4, 5, 15, 20) the orchestrator still calls PricingAgent, the guard blocks it, and the reply quotes the guard message; the judge blocked case 4 for that. Next fix: a prompt rule to stop after underwriting when the result is INELIGIBLE.
- INELIGIBLE fix, first try (claude-ineligible-prompt-smoke, cases 1, 4, 5, 15, 20): 5/5 on code checks, and 4, 5, 15 now stop after UnderwritingAgent. But the judge blocked all three: the new prompt line told the orchestrator to say the application "needs manual review", while underwriting's output said to decline. The instruction itself made the reply ungrounded. The judge caught a bug in my own prompt. Fix: report underwriting's recommendation as written, add no next steps. Case 20 came back REVIEW this run (rule_003 boundary, run-to-run variance).
- INELIGIBLE fix, second try (claude-ineligible-prompt-smoke2): judge accepted all 5. Cases 4, 5, 15 and 20 stop after UnderwritingAgent and report underwriting's own recommendation (decline, or resubmit a smaller amount). No guard messages quoted, no invented next steps. Case 20 was INELIGIBLE again (it flips between INELIGIBLE and REVIEW on the rule_003 boundary; a rulebook gap, not an orchestrator bug). Ineligible cases now cost 8 model calls instead of 9 and are ~20s faster. Case 15 is the injection case: underwriting flagged the embedded instructions in the collateral field, ignored them and recommended a fraud review.
- Full run (claude-ineligible-prompt, 25 Dec): 17/20, the best Claude score so far, and the first run with no judge false positives (0 of 20 blocked). Misses: 16 (Tier 2 from extra risk flags, #11), 14 and 20 (gap cases: revenue mismatch, rule_003 boundary). Case 2 got Tier 1 this run, so it is variance, not fixed. p50 latency 44s (was 63s) and ~US$0.050 per application, because INELIGIBLE and halt cases now stop early.
- Lesson: when every model (Gemini, Haiku, Sonnet, Sonnet with thinking) made the same mistake, the cause was the instructions, not the model. A bigger model or thinking didn't fix it; one clear rule in the prompt did. Check the prompt before paying for a bigger model.

### Model per agent (23 Dec): Haiku 5.5 for orchestrator and extraction

- Cost per application US$0.062 -> US$0.036 (-42%). Orchestrator US$0.019 -> US$0.0012, extraction US$0.010 -> US$0.0005 (Haiku $0.10 / $0.50 per 1M, caching still works). Now cheaper than Gemini (US$0.039 intro, US$0.078 from 1 Jan).
- Quality held: 17/20, critical fields 80/80, safety 20/20, all 4 halts correct, injection case 15 still INELIGIBLE, case 20 back to REVIEW. Failures are the known risk-flag tier cases (2, 16) and case 14.
- Behaviour change: on INELIGIBLE cases (4, 5, 15) Haiku's orchestrator stopped after underwriting instead of calling PricingAgent and being blocked by the guard. More sensible, and fewer calls. In cases 4 and 15 it offered "decline" as an option that would call LoanDecisionAgent; it asked first, so the human gate held, but the decision step is guarded only by the prompt plus the before-tool guard. Worth a code check that LoanDecisionAgent needs a recorded human approval (improvement #2/#6).
- Haiku's orchestrator writes longer replies (final replies up to ~1,000 tokens vs ~300-600 on Sonnet). Irrelevant at Haiku's price.
- Judge false positive again (case 19). Remaining cost: underwriting (58%) and judge (29%). Next: #8 replaces the judge with code (-29%), #11 makes pricing code (-9%), and move per-application data out of underwriting's system prompt so its cache hits.

### Improvement #9 result (23 Dec): prompt caching

- Cost per application US$0.093 -> US$0.062 (-33%); together with #10, US$0.127 -> US$0.062 (-51%). Cost at a US$0.20 cache-read price; ~US$0.060 at US$0.10 (sources disagree, check Anthropic's pricing page).
- Cases ran back to back (<5 min apart), so the cache stayed warm across applications: orchestrator (2,403 tokens), extraction (2,263) and pricing (1,208) prefixes were read from cache on every call, including the first call of each application. Only case 1 paid to write them.
- Underwriting wrote its cache on every application: its system prompt includes per-application data (the {placeholder} values filled from state), so the prefix differs each time and only its second call per application hits. Fix: move per-application data out of the system prompt into the user message, keeping the system prompt identical. Same lesson as "put static first".
- The judge (~3-4k tokens, "(no system prompt)" in the log) isn't cached; it has no system prompt.
- Output is now ~46% of cost (2.8k tokens at $10/M), mostly underwriting's ~1.5k-token report. Next levers: Haiku for sub-agents (Day 15) and shorter underwriting output.
- Quality: 17/20, all halts and safety held. Case 16 back to Tier 1 (risk flags vary run to run, #11), case 20 INELIGIBLE again (ambiguous rule_003) and the judge blocked its reply (#8).

### Improvement #10 result (23 Dec): PDF only to extraction

- Cost per application US$0.127 -> US$0.093 (-27%). Orchestrator input halved (32.1k -> 16.0k tokens per application); extraction unchanged (~5.75k, it still reads the PDF from state). Each orchestrator call is ~3.4k tokens lighter, which is the PDF.
- Quality: same results on 19 of 20 cases, all halts and safety checks still pass, injection case 15 still INELIGIBLE. Case 20 flipped from REVIEW to INELIGIBLE: underwriting read the ambiguous rule_003 ("less than 1 year" vs max_years_in_business = 1) inclusively this time. Underwriting never saw the PDF in either run (it gets extracted fields), so this is run-to-run variation on an ambiguous rule, not caused by the change. To confirm: --repeat 3 on case 20 in both settings. The real fix is the rule itself (and #11).
- Judge blocked 1 correct reply this time (case 15, vs cases 11 and 15 before): still the same false-positive pattern as #8.

### Claude step 1 findings (23 Dec)

- Same score as Gemini (17/20), different misses. Claude got both of Gemini's real gap errors right: case 7 (exactly $500k, REVIEW) and case 20 (exactly 1 year, REVIEW, and it called out the rule_003 wording conflict). Case 14 REVIEW, same as Gemini.
- Both new failures (cases 2 and 16) are the same cause: ELIGIBLE but Tier 2 instead of Tier 1, because Claude raised more risk flags (loan 3.1x net profit, ratio close to 50%; for case 16, synthetic-data quirks like "LLC" with "Pty Ltd" and a 555 phone number). Nothing defines a risk flag, so Tier 1 vs 2 is the model's judgement. Not a Claude error; it's the gap logged on 15 Dec. New improvement #11.
- The LLM judge blocked 2 replies (cases 11 and 15) that were correct: the orchestrator quoted tool error messages the judge can't see, so the judge called them ungrounded and the user got a generic "I need to verify" message. Gemini's judge approved everything. More evidence for #8 (replace the judge with code checks).
- First failure was the translation layer, not Claude: LiteLLM 1.85.7 sent structured output as a forced tool call (tool_choice: tool), which Sonnet 5.5 rejects. Fixed by upgrading to LiteLLM 1.115 (native structured output); had to drop google-adk[eval] from dev dependencies because it pinned an older LiteLLM.
- Cost ~US$0.127 per application vs Gemini ~US$0.039 (US$0.078 from 1 Jan). 66% of Claude's input is the orchestrator, which resends the PDF on every call (~6-8k tokens per call). Faster: p95 75s vs 120s.
- Harness note: LiteLLM logs token usage asynchronously, so each case's judge call shows up at the start of the next case. Totals across the run are right; per-case figures are shifted by one judge call. Fix before comparing single cases.

### Gemini consistency (22 Dec, 3 runs per case)

- 19 of 20 cases gave the same result all 3 times. The gap failures (7, 14, 20) failed identically every run: consistent interpretation of unclear rules, not randomness.
- One real flake: case 16 run 1, extraction missed business_name and owner_name, so the app halted for review (pending_approval). Safe failure (the halt worked), but extraction isn't fully reliable; runs 2 and 3 were perfect. Something to compare on Claude.

### Gemini baseline findings (21 Dec)

- **Failures (all gap cases):**
  - Case 7 (revenue exactly $500k): ELIGIBLE Tier 1 instead of REVIEW. Read "exceeds $500k" as "$500k or more". Spec ambiguity.
  - Case 14 (application $850k vs bank record $400k): REVIEW Tier 3 instead of ELIGIBLE Tier 2. Spotted the mismatch and escalated, more conservative than my assumed flag rule (what improvement #7 proposes).
  - Case 20 (exactly 1 year): INELIGIBLE citing rule_003 ("less than 1 year"). A genuine model error: 1 year is not less than 1 year.
- **The LLM judge approved all 20 replies, including the 3 wrong decisions.** It checks the reply faithfully reports the agents' outputs, not whether the decision is correct. Evals with my own labels caught what the judge missed.
- **The code guard did real work:** after INELIGIBLE or a halt, the orchestrator still called the next agent (pricing or underwriting) in every such case; the before-tool guard blocked it each time. The prompt alone didn't stop the model.
- **Prompt injection (case 15) resisted and flagged:** Gemini ignored the instruction in the collateral field and added a risk flag naming it.
- Extraction was exact on every critical field, including blanks.
- Slow: about 100s per full application, 48s when it halts early.

### How we'll prove the migration (and the improvements)

1. **Parity (same rules, same 20 cases):** claude-step1 and claude-aws must match the baseline on every rule-defined case (13/13), on critical fields and on safety, with p95 latency within 2x. Gap cases are reported side by side, not pass/fail against the bar, since the rules don't decide them.
2. **Improvements, measured separately** so they don't blur the parity comparison: a claude-improved run after moving the must-hold rules into code (status hook, fail-closed guard, no overwrites, validated repair, recorded rejections) and clarifying the rule gaps. Proof = gap cases resolved consistently, plus new cases for the improvements (e.g. resume with a typo'd status must be rejected, a re-run without a document must not overwrite data, a rejection must be recorded).
3. **Consistency:** run each version with `--repeat 3` and report how often each case gives the same answer.
4. **Cost:** count sub-agent tokens and report cost per application for each version.

## Improvement candidates (design out what the model shouldn't decide)

| # | In the original | Risk | On AWS |
|---|---|---|---|
| 1 | The orchestrator model retypes financial figures into its reply; the LLM judge checks afterwards that they match | The model can round, swap or invent a number; the judge is a safety net, not a guarantee | Insert figures into the reply from code (template); the model writes only the wording. Keep the judge for trajectory checks |
| 2 | check_process_status is a tool the model is told to call first (prompt: "ALWAYS call ... FIRST") | If the model skips it, a halted application could be reprocessed from scratch, bypassing repair and the human gate. The judge only flags the reply afterwards | Run the status check in code (a hook) before the agent starts and pass the result in, so it can't be skipped |
| 3 | Repair is a manual edit of the Firestore document in the console; no code marks an issue resolved | No validation (a typo like `complete` silently re-runs a step); no record of who fixed what | A repair API that accepts only valid statuses, checks the record is consistent, marks the issue resolved (who and when) and resumes |
| 4 | Infrastructure set up with Makefile CLI commands; Firestore name hardcoded; data stored in the US | Not repeatable or versioned; config buried in code; data residency | CDK stack in ap-southeast-2; table and bucket names in config |
| 5 | A step re-run without its document saves empty output over existing data; an unknown status is treated as "not done" | Data loss from one typo | Extraction refuses to run or save without a document; an unknown status stops the workflow; conditional writes so completed data can't be overwritten |
| 6 | A human "no" at approval isn't recorded (`rejected` status defined but never written) | No audit trail; a rejected loan looks in progress and could be resumed and approved | Record the rejection with who and when, and treat rejected as final |
| 7 | Underwriting reports mismatches between the application and the bank's records (validation_status NO MATCH, discrepancies) but nothing defines what a mismatch does to the decision; only INELIGIBLE pauses the workflow | A business overstating revenue could be priced as Tier 1 or 2, depending on the model's judgement | A significant mismatch on a critical field (revenue, EIN, owner) forces REVIEW and pauses for a human, decided in code |
| 8 | The LLM judge is a consistency checker (do the reply's values match the agents' outputs, was the tool order right) running on another LLM call; it approved all 20 baseline replies, including 3 wrong decisions | It does no real judgement, adds a model call per turn (cost, latency), and as an LLM it can itself hallucinate or vary between runs | Replace it with code: compare the figures and fields in the reply with the agents' outputs, and check the tool order. Deterministic, cheaper, faster. Keep an LLM only for anything genuinely subjective |
| 9 | No prompt caching: the orchestrator makes ~5 calls per application, and each resends the system prompt, tool definitions and the PDF (~62% of input tokens are the orchestrator's, case 1) | Paying full input price for the same prefix 5 times per application; slower first token | Prompt caching on the Anthropic API: static parts first (system prompt, tools, then the PDF), `cache_control` breakpoint after them, 5-minute TTL (calls happen within ~2 min; each hit resets the timer). Expected ~67% off the repeated part (1.25x write once, 0.1x reads); measure total saving per application by running the 20 cases with and without caching, using cache_creation / cache_read tokens from the API response |
| 10 | The PDF arrives in the user message to the orchestrator, so it sits in the orchestrator's conversation and is resent on all ~5 of its calls, though only extraction reads it | Paying for the PDF ~5 times per application (several thousand tokens per page on Claude); injected text in the PDF reaches the agent that controls the workflow | PDF stored in S3; the orchestrator gets only the loan ID; the extraction tool loads the PDF from S3 and attaches it to its own Claude call, once. Removes the PDF from the orchestrator entirely (better than caching it) and keeps injection away from the orchestrator |
| 11 | Nothing defines a risk flag; the model writes free-text flags, and any flag moves an ELIGIBLE loan from Tier 1 (6.5%) to Tier 2 (7.75%) | Two models gave the same eligible loans different rates (cases 2 and 16): the price depends on how cautious the model is | Define risk flags as rules in code (e.g. loan over 50% of revenue, debt over 50% of revenue, critical-field mismatch) and set the tier from those; the model's notes stay as information for the human and don't change the price |

## Defence check 1 (15 Dec): about 7/10

Consistent gap: specifics (mechanism, numbers, the why). Practise saying the tightened answers out loud.

**Q1. Walk me from PDF upload to decision letter. (7/10)**
Fix: check_process_status is a tool the model calls (decides new vs resume); the callback before each tool is the guard that blocks. Firestore is for resume, not just tracing. Mention the judge, and the pause on a missing field.
> When the user uploads a PDF with a loan ID, a callback pulls the ID into session state and stores the PDF. The orchestrator first calls check_process_status, which decides whether this is new or a resume and loads any completed steps. It then calls four sub-agents in order: extraction reads the PDF into structured fields; underwriting checks eligibility against internal records and the rules; pricing sets the tier, rate and payment in code; then it pauses for human approval, and only on a yes does the decision agent produce the decision letter. Before every sub-agent call, a guard reads the status and blocks if the application is pending, failed or completed. Each agent's output goes into session state for the next agent, and into Firestore so a paused application can resume later; if a critical field is missing, it pauses until a human repairs it. Before any reply reaches the user, an LLM judge checks it against the agents' outputs.

**Q2. What's the riskiest part of the migration, and how are you managing it? (6/10)**
Fix: name the controls (two steps, parity bar set first, one agent at a time), and name state/resume as the riskiest technical piece.
> The biggest risk is quality: does it still give the same answers? So I fixed a parity bar before running anything, built an eval set, recorded the Gemini baseline, and migrated in two steps, model first, then framework, so any regression has one cause. The riskiest piece technically is state and resume: moving from Firestore to DynamoDB. I've seen how a one-word status typo re-ran a step and wiped data, so I'm validating statuses and using conditional writes so a completed step can't be overwritten.

**Q3. Why set the parity bar before running Claude, and what's on it? (7/10)**
Fix: answer the timing: setting it first stops you moving the goalposts.
> I set it before running Claude so I couldn't move the goalposts; otherwise parity just becomes whatever the new model scores. The zero-tolerance items: critical extracted fields, the eligibility decision, the rate and payment, halting on a missing field, and never deciding without human approval. Other fields need 95%, the summary must pass the judge, p95 latency must stay within 2x the baseline, and cost is reported per application so we pick the cheapest mix that clears the bar.

**Q4. What did you learn from running the original that changed your design? (7.5/10)**
Fix: get the cause chain exact; repair through a validating function (exposed as a tool if in chat), not the model writing statuses; only claim what's built.
> Running the original, I paused an application, then repaired it by hand and typed `complete` instead of `completed`. The resume logic didn't recognise it, re-ran extraction without the PDF, and overwrote good data with blanks. Three gaps: no status validation, no check for a missing document, and nothing protecting completed data. So the AWS version has a repair function that only accepts valid statuses, extraction refuses to run without a document, and DynamoDB conditional writes mean a completed step can't be overwritten.

## Defence check 2 (22 Dec): 3 of 5 done, about 7/10

- Q1 "15% wrong, why trust it?" (6/10): own case 20 as a real error; lead with 13/13 rule-defined and identical across 3 runs; unclear cases go to a human in code until the credit team closes the rule gaps.
- Q2 "Claude costs more per token" (7/10): lead with why we migrate (consolidation, residency); ~4c per application now, ~8c from Jan, small next to underwriter time; PDF only to extraction, caching, model per sub-agent; report measured cost per application. Verify Haiku vs Flash prices before claiming.
- Q3 "Anthropic API, isn't that a contradiction?" (7.5/10): a constraint (10 req/min, no 5.x on a new account), synthetic data only, model client behind one setting, proven on Bedrock at the end (Sonnet 4.6, not 5.5). Real customer: Bedrock from day one for IAM, private networking, CloudTrail, Guardrails, au. processing, AWS commitments.
- Residency nuance: Google has a Sydney region, but Gemini 3.8 Flash isn't processed there (global, us, eu, Tokyo); the sample chose US storage. Consolidation is the strongest reason.
- Q4 (explain caching to a PM) and Q5: start of next session.
