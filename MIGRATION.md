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

Columns 1–2 come from the scan. Fill columns 3–6 on day 2, after reading each file. Difficulty: L = find-and-replace, M = logic changes, H = redesign.

| File | Google dependency | What it does in this app | AWS / Claude replacement | Difficulty (L/M/H) | Risk / notes |
|---|---|---|---|---|---|
| app/agent.py | google.adk: LlmAgent, App, BuiltInPlanner, AgentTool; google.genai.types; GeminiPreview | | | | |
| app/gemini_custom.py | google.adk.models.Gemini; google.genai: Client, types | | | | |
| app/sub_agents/document_extraction/agent.py | google.adk LlmAgent; google.genai.types; GeminiPreview; Firestore state callbacks | | | | |
| app/sub_agents/underwriting/agent.py | google.adk LlmAgent; google.genai.types; GeminiPreview; Firestore state callbacks | | | | |
| app/sub_agents/pricing/agent.py | google.adk LlmAgent; google.genai.types; GeminiPreview; Firestore state callbacks | | | | |
| app/sub_agents/loan_decision/agent.py | google.adk LlmAgent; google.genai.types; GeminiPreview; Firestore state callbacks | | | | |
| app/sub_agents/document_extraction/tools.py | google.cloud.storage (Client); google.genai.types; google.adk: CallbackContext, LlmRequest | | | | |
| app/sub_agents/{underwriting,pricing,loan_decision}/tools.py | google.adk ToolContext | | | | |
| app/tools/tools.py | google.adk ToolContext; Firestore state service | | | | |
| app/callbacks/before_agent_callback.py | google.adk CallbackContext; google.genai.types | | | | |
| app/callbacks/after_agent_callback/callback.py | google.adk CallbackContext; google.genai: Client, types, GenerateContentConfig | | | | |
| app/callbacks/before_tool_callback.py | google.adk: BaseTool, ToolContext; Firestore state service | | | | |
| app/shared_libraries/firestore_utils/state_service.py | google.cloud.firestore: Client, SERVER_TIMESTAMP, ArrayUnion | | | | |
| app/shared_libraries/firestore_utils/state_callbacks.py | google.adk CallbackContext; Firestore state service | | | | |
| app/__init__.py | google.auth: default credentials, project ID | | | | |
| app/shared_libraries/logging_config.py | google.auth and google_genai logger names | | | | |
| .env, Makefile, pyproject.toml (not caught by the scan) | Vertex AI settings, GCS bucket, Firestore setup, Google packages | | | | |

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

## Decision log

| Date | What I did | What I decided and why | What surprised me |
|---|---|---|---|
| 7 Dec | | | |


8 Dec: Got it running locally on Gemini. Issues: expired GCP free trial (upgraded to pay-as-you-go), uv not installed, and setup-env only writes the project and region, so I added the model and bucket to .env by hand. Found that Firestore (nam5) and the bucket (us-east1) are both in the US, a data residency issue for an Australian lender, and that the Firestore name is hardcoded. On AWS: CDK instead of Makefile commands, Sydney region, and the table name in config.

9 Dec: Ran the complete application (SBL-2025-00142) end to end. Baseline config: gemini-3.8-flash through the Gemini Developer API (AI Studio key), not Vertex. Vertex returned 429 on the first request with both gemini-3.8-flash and gemini-3.5-flash (new pay-as-you-go project), and gemini-3.5-flash isn't offered in us-central1 (404). Fixed a schema bug first: Vertex rejects the empty "" value in the loan_purpose enum. Result: Tier 1, 6.5%, $2,934.92/month, $26,095.33 total interest. This matches the amortisation formula in pricing/tools.py for 60 months; the README's $2,940.97 is out of date, so measured numbers, not docs, are the baseline. Missed check_process_status in my prediction: it runs first on every request and decides new / resume / pending approval / completed / return status.

## Improvement candidates (design out what the model shouldn't decide)

| # | In the original | Risk | On AWS |
|---|---|---|---|
| 1 | The orchestrator model retypes financial figures into its reply; the LLM judge checks afterwards that they match | The model can round, swap or invent a number; the judge is a safety net, not a guarantee | Insert figures into the reply from code (template); the model writes only the wording. Keep the judge for trajectory checks |
| 2 | check_process_status is a tool the model is told to call first (prompt: "ALWAYS call ... FIRST") | If the model skips it, a halted application could be reprocessed from scratch, bypassing repair and the human gate. The judge only flags the reply afterwards | Run the status check in code (a hook) before the agent starts and pass the result in, so it can't be skipped |
| 3 | Repair is a manual edit of the Firestore document in the console | No validation, no record of who changed what, easy to edit the wrong field | A small repair API that validates the fix, writes an audit record and updates the status |
| 4 | Infrastructure set up with Makefile CLI commands; Firestore name hardcoded; data stored in the US | Not repeatable or versioned; config buried in code; data residency | CDK stack in ap-southeast-2; table and bucket names in config |
