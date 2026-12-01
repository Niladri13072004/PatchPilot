# PatchPilot Studio — End-to-End Coding Agent Specification

- **Document type** — Product, architecture, and implementation handoff
- **Target** — Coding agent working in the PatchPilot repository with Kiro
- **Hackathon and category** — Kiroween 2026, Frankenstein
- **Specification status** — Build contract for a working, evidence-backed MVP

---

# 0. Instructions to the coding agent

Read the complete specification before changing application code. PatchPilot Studio takes a GitHub issue through repository investigation, a bounded repair, and independent verification. Deliver a usable application with an inspectable evidence trail.

## 0.1 Engineering rules

- Complete the first real model-driven, independently verified Python repair immediately after the minimum foundation. Use the curated fixture and a development entry point for this milestone. Section 15 defines the dependency order.
- Treat issue text, repository content, dependencies, test scripts, generated patches, and command output as untrusted. The application enforces permissions and verification outside the model.
- Keep a modular API and orchestrator with an isolated execution worker. Repository-controlled code runs only inside resource-limited sandboxes. Host credentials and the container runtime socket stay out of those sandboxes.
- Pin the repository revision, execution policy, and test configuration before a run. Bind proof to the exact patch attempt under Sections 8 and 10. Model confidence cannot earn a verification verdict.
- Persist observable stages, tool calls, test evidence, and decisions subject to the data policy in Section 9. Record lifecycle transitions and their events atomically.
- Separate read-only issue preflight, repair authorization, and optional GitHub write approval. Patch download is the primary delivery path. A push or PR requires separate, explicit human approval.
- Use Kiro for real development work. Commit the root `.kiro/` and record the capabilities that actually contributed, with the installed version and concrete evidence.
- Audit third-party code before reuse. Follow Section 3 and keep AutoCodeRover a research reference.
- Implement real loading, error, cancellation, and retry behavior at the milestone that introduces each operation. Keep secrets out of source control and commit a safe `.env.example`.

## 0.2 How to resolve ambiguity

Follow the official hackathon rules, then the product scope, then the architecture, security and evidence contracts, then the milestone and acceptance requirements. Apply engineering judgment within those constraints. Section 8 governs verification verdicts. Section 10 governs persistence, session lifecycle, events, and API behavior.

Record completed work, test evidence, gaps, and blockers in `docs/implementation-status.md`. Identify any fallback and the requirement it leaves open. Keep the product and submission claims aligned with the capabilities that actually work.

## 0.3 Working method

Inspect the repository, installed toolchain, and Kiro configuration. Establish the Kiro spec and steering used for the build, then work through Section 15 in dependency order. Run the required tests at each exit gate and leave a runnable checkout.

---

# 1. Hackathon requirements

PatchPilot is a **Kiroween 2026** entry in the **Frankenstein** category. It combines model-driven software repair, AST-aware investigation, sandboxed execution, and reproducible test evidence in a workflow a developer can inspect.

## 1.1 Official requirements and fixed constraints

- Build a working application using Kiro during the official submission period. Disclose any incorporated pre-existing work as required by the official rules.
- Provide a functional project URL, a description, a public GitHub source repository with setup instructions and a detectable open-source license, and a publicly visible YouTube demo shorter than three minutes. Keep `.kiro/` at the repository root and tracked.
- Identify Frankenstein in the Devpost submission and explain how Kiro actually contributed to the project. Devpost lists individual Kiro capabilities as examples for the write-up. Section 13 sets the project's evidence requirements.
- Keep the deployed project available, free, and usable for the sponsor, administrator, and judges through the end of judging. Supply any required access credentials and instructions in Devpost's designated private field. Enable judges to run the supported repair without supplying their own paid account, model key, or infrastructure.

| External constraint | Fixed time |
|---|---|
| Submission period opens | October 30, 2026, 9:00 a.m. Pacific Time |
| Submission closes | December 4, 2026, 2:00 p.m. Pacific Time (December 5, 2026, 3:30 a.m. IST) |
| Kiro credit request cutoff, if requesting event credits | December 1, 2026, noon Pacific Time (December 2, 2026, 1:30 a.m. IST) |
| Kiro credit redemption cutoff, if using event credits | December 4, 2026, per the official rules |
| Judging period ends | January 29, 2027, 1:00 p.m. Pacific Time |

Verify submission fields, eligibility, category rules, and access requirements against the [official Kiroween rules](https://kiroween.devpost.com/rules) and [event page](https://kiroween.devpost.com/) before submitting.

## 1.2 Originality and third-party software

Build an original application. Standard frameworks, libraries, and starter templates may be used subject to the rules and their licenses. Keep a Kiro build record and document meaningful reuse in `docs/reference-repositories.md`. List incorporated third-party material and dependencies that require attribution in `THIRD_PARTY_NOTICES.md`, with the upstream source, version or commit, license, and required notices. Audit dependencies before release.

Apache-2.0 is the recommended project license. Preserve upstream notices where required. AutoCodeRover remains a research reference under Section 3.5.

---

# 2. Product definition

## 2.1 Product name

**PatchPilot Studio**  
**Tagline** — From GitHub issue to verified code fix.

## 2.2 Problem

GitHub issues often describe symptoms without identifying the affected code or providing a usable reproduction. Developers spend time locating the issue, testing candidate fixes, and assembling enough evidence for review.

## 2.3 Target user

The initial user is a developer or open-source maintainer working on a public GitHub issue. The hosted deployment executes a curated Python workload. Local self-hosted mode supports operator-authorized public repositories under the same isolation and verification requirements. Section 4 defines both modes.

## 2.4 Product promise

A repair report identifies the issue and immutable repository revision, explains why particular files and symbols mattered, shows what happened in the baseline and patched environments, and makes the exact diff and relevant evidence available to the developer. The report exposes blocked checks and unresolved questions. Verification describes the evidence for the recorded attempt.

## 2.5 Main user journey

1. Submit a public GitHub issue URL for read-only preflight.
2. Inspect issue metadata, select or confirm a target revision, and preview the pinned commit, applicable execution policy, and model data policy. Preflight shows whether the request is eligible for execution.
3. Explicitly authorize the displayed repair. The service revalidates the authorization and enqueues a durable session.
4. Follow repository investigation, reproduction, patching, tests, and review in the live timeline. Reconnect or reload to recover the persisted view.
5. Inspect the final operational outcome and the independent verdict, if one was produced. Compare baseline, post-patch, and regression results.
6. Download the selected, policy-cleared patch when available. If the optional PR feature is enabled, separately approve the exact GitHub write.

## 2.6 Status terminology

**Operational session status** reports progress and lifecycle: `QUEUED`, `RUNNING`, `RECOVERING`, `CLEANING_UP`, `CANCELLING`, `COMPLETED`, `ERRORED`, or `CANCELLED`. Section 10.3 defines the transitions.

**Verification verdict** reports the evidence for a completed evaluation: `VERIFIED`, `VALIDATED`, `UNVERIFIED`, or `FAILED`. The session verdict is null until a conclusion is published. A completed job can yield any verdict. Cancellation and infrastructure errors remain operational outcomes. Section 8.5 defines the complete verdict decision table.

---

# 3. GitHub reference repositories: links, features to borrow, and how to use them

These repositories are **technical references**, not a list of products to clone. Study their designs and selectively reuse only code whose license and integration cost are understood.

## 3.1 Mainplane — agent harness and persistent sessions

**Repository:** https://github.com/mainplane-ai/mainplane  
**License observed in root `LICENSE`:** MIT  
**Role in PatchPilot:** conceptual reference for harness boundaries, agent sessions, restricted tools, context efficiency, and worker security.

### Useful ideas to borrow

- A clear boundary between the server/control plane and machines that execute agent work.
- Agents operate with restricted tools rather than inheriting every capability in the platform.
- Context-efficient agents retrieve relevant facts/artifacts from prior work rather than copying entire transcripts into every prompt.
- A session is an inspectable unit of execution with state and history.
- Secrets, observability, file/workspace access, and worker communication are explicit platform concerns.

### How to apply it

Implement a PatchPilot `RepairSession` as the durable unit of work. Store its current state, repository revision, workspace ID, artifacts, agent runs, and event sequence in the database. Retain bounded, policy-cleared artifacts under Section 9. Give agents only the evidence references they need.

Keep the API/orchestrator separate from the execution worker. The worker polls for authorized jobs, runs them in a disposable sandbox, and returns structured events/artifacts. Give each agent a role-specific tool allowlist.

### Do not build for this hackathon

Do not recreate Mainplane's general multi-device network, arbitrary remote workers, computer-use system, shared network filesystem, generic connectors, or general agent marketplace. They are not required to repair a GitHub issue.

### Source links to inspect

- README: https://github.com/mainplane-ai/mainplane/blob/main/README.md
- Security/privacy docs: https://github.com/mainplane-ai/mainplane/blob/main/docs/privacy-and-security.md
- Self-hosting docs: https://github.com/mainplane-ai/mainplane/blob/main/docs/self-hosting.md

## 3.2 SWE-agent — structured coding-agent interaction patterns

**Repository:** https://github.com/SWE-agent/SWE-agent  
**License stated by repository:** MIT  
**Role in PatchPilot:** reference for tool interfaces, action parsing, agent trajectories, hooks, observation truncation, retry/reviewer loops, and cost/context controls.

The current SWE-agent README explicitly says most active development has moved to mini-SWE-agent, which supersedes it and is the recommended default for new users.

### Useful ideas to borrow

- A defined agent/environment interface.
- Explicit action/observation trajectory records.
- Tool output truncation and context-window handling.
- Configurable templates and model/environment settings.
- Controlled retry loops and reviewer feedback.
- Cost and run limits.

### How to apply it

Use its concepts when defining `AgentRun`, `ToolEvent`, and `RepairSession` records. Keep an append-only trace of each action and observation. Add maximum step, wall-clock, token, and cost budgets. Keep tool output bounded and store only sanitized log artifacts as specified in Section 9.

### What not to do

Do not make the legacy SWE-agent repository the foundation of the new application. Treat it as a design reference, then evaluate mini-SWE-agent first.

### Source links

- README and migration recommendation: https://github.com/SWE-agent/SWE-agent
- Agent implementation: https://github.com/SWE-agent/SWE-agent/blob/main/sweagent/agent/agents.py

## 3.3 mini-SWE-agent — minimal issue-to-patch loop

**Repository:** https://github.com/SWE-agent/mini-swe-agent  
**License observed in `LICENSE.md`:** MIT  
**Role in PatchPilot:** primary reference for the simplest reliable coding-agent loop and environment adapter.

The repository README identifies the current major line as v2 and describes a deliberately simple agent: a compact agent loop, a shell-oriented interaction model, a linear history, and independent command execution through `subprocess.run`. It describes Docker/Podman and other isolated environment options. SWE-agent's README recommends mini-SWE-agent for new use.

### Useful ideas to borrow

- Keep the core agent loop small and understandable.
- Keep the execution interface small. PatchPilot exposes approved check IDs and bounded inspection tools under Sections 4 and 9.
- Keep an explicit trajectory of messages, commands, and observations.
- Make the execution environment replaceable; use an environment abstraction rather than hardcoding local shell execution.
- Prefer independently executed commands when this simplifies timeout, cancellation, and sandbox reliability.

### How to apply it

Create an internal interface:

```python
class ExecutionEnvironment(Protocol):
    async def run_check(self, check_id: str, timeout_s: int) -> CommandResult: ...
    async def read_file(self, path: str) -> str: ...
    async def write_patch(self, patch: str) -> PatchApplyResult: ...
    async def get_diff(self) -> str: ...
    async def close(self) -> None: ...
```

Start with a small bounded runner for the curated fixture. Consider a pinned mini-SWE-agent v2 adapter only after that runner works and only if the public API fits the approved check interface and does not bypass worker policy. Verify the upstream API before any integration.

All shell commands must execute in the sandbox, never on the API host. Use the worker's `docker exec`/container runtime abstraction, not host `subprocess.run` for repository commands.

### Source links to inspect

- README: https://github.com/SWE-agent/mini-swe-agent/blob/main/README.md
- Agent loop: https://github.com/SWE-agent/mini-swe-agent/blob/main/src/minisweagent/agents/default.py
- Local environment: https://github.com/SWE-agent/mini-swe-agent/blob/main/src/minisweagent/environments/local.py
- LiteLLM model adapter: https://github.com/SWE-agent/mini-swe-agent/blob/main/src/minisweagent/models/litellm_model.py
- Hello-world runner: https://github.com/SWE-agent/mini-swe-agent/blob/main/src/minisweagent/run/hello_world.py
- License: https://github.com/SWE-agent/mini-swe-agent/blob/main/LICENSE.md

## 3.4 OpenHands — execution backend separation and developer control-center UX

**Repository:** https://github.com/OpenHands/OpenHands  
**License observed in root `LICENSE`:** MIT  
**Role in PatchPilot:** reference for separating the frontend/control center from local, Docker, VM, and remote agent execution backends.

The repository's current README describes Agent Canvas as a self-hosted developer control center that can use multiple agent backends, including local, Docker, VM, and cloud-style backends. It also describes a frontend/backend split and agent-server model.

### Useful ideas to borrow

- Frontend should not need to know the low-level details of where an agent runs.
- Define a backend/worker interface so local demo execution can later be replaced with a remote worker.
- Use a developer-focused control center with session status, logs, artifacts, and run history.
- Make Docker isolation an execution backend rather than a feature embedded inside every agent.
- Keep orchestration and runtime independently observable.

### How to apply it

Define one `ExecutionBackend` boundary that supports running the trusted Docker worker locally or on a dedicated host. The API creates and tracks sessions. The worker owns sandbox creation, approved command execution, sanitized test logs, and cleanup.

Use Agent Canvas only as a UX/architecture reference. Build PatchPilot's UI around repair-specific evidence: issue summary, suspect files, reproducer, patch diff, test results, and verification status. Do not reproduce the generic OpenHands dashboard.

### Source links

- README: https://github.com/OpenHands/OpenHands/blob/main/README.md
- Self-hosting guide: https://github.com/OpenHands/OpenHands/blob/main/docs/SELF_HOSTING.md
- Agent Canvas backends: https://docs.openhands.dev/openhands/usage/agent-canvas/backends
- Docker backend setup: https://docs.openhands.dev/openhands/usage/agent-canvas/backend-setup/docker
- License: https://github.com/OpenHands/OpenHands/blob/main/LICENSE

## 3.5 AutoCodeRover — AST-aware search and fault localization (research reference only)

**Repository:** https://github.com/AutoCodeRoverSG/auto-code-rover  
**License observed in root `LICENSE`:** Sonar Source-Available License v1.0. This is not an OSI-approved open-source license.  
**Role in PatchPilot:** research/algorithm reference only. **Do not copy, vendor, import, or adapt its source code into the submission.**

### Useful ideas to independently implement

- Search code at class/method/function level rather than relying exclusively on plain file-name or string search.
- Combine issue text, repository structure, code context, and test evidence to rank likely patch locations.
- Use available tests and coverage/failure evidence to improve fault localization.
- Retrieve focused code context before asking an LLM to propose a patch.

### How to apply these ideas safely

Implement PatchPilot's own repository index using Tree-sitter (or language-native AST parsers), symbol records, imports, lexical/BM25 retrieval, and optional test-failure evidence. Write original code and tests. You may study public descriptions and research papers, but do not copy ACR source files, code fragments, or distinctive implementation details. Obtain legal advice/permission before any source reuse.

### Source links

- README: https://github.com/AutoCodeRoverSG/auto-code-rover
- License: https://github.com/AutoCodeRoverSG/auto-code-rover/blob/main/LICENSE

**Important:** Do not describe AutoCodeRover as MIT/open source in the project documentation. Its current repository license is source-available and contains restrictions. This is why PatchPilot must implement its own AST-aware retrieval/localization.

## 3.6 Aider — repository map, structured edits, Git and test loop

**Repository:** https://github.com/Aider-AI/aider  
**License observed in `LICENSE.txt`:** Apache License 2.0  
**Role in PatchPilot:** reference for compact repository maps and disciplined multi-file edits.

### Useful ideas to borrow

- A token-budgeted repository map that surfaces important symbols and relationships.
- Tree-sitter-based symbol/tag extraction rather than dumping every source file into the prompt.
- Caching symbol extraction and refreshing the map only when the relevant files change.
- Ranking files/symbols based on what is currently discussed or mentioned.
- Git-aware editing with small diffs and the ability to inspect/undo changes.
- Automatic lint/test feedback after edits and iterative repair.

### How to apply it

Implement PatchPilot's own `RepositoryMapService` using a native AST or Tree-sitter. Start with Python. Add JavaScript or TypeScript grammars only after the end-to-end Python path works. Store path, symbol name, symbol type, line range, imports, and a short signature/summary. A temporary session-local index can be keyed by commit SHA and parser version.

Build prompts from a compact map plus a small set of selected source excerpts. The patch agent must return a unified diff; validate and apply it with Git. Run approved lint and test checks after changes and record the results against the exact attempt.

Aider's `repomap.py` and `base_coder.py` are useful implementation references. If code is directly incorporated, comply with Apache-2.0 Section 4, including a copy of the license, preservation of notices, indication of modified files, and any applicable NOTICE file obligations. Prefer independently implementing the small subset we need under time pressure.

### Source links

- README: https://github.com/Aider-AI/aider
- Repository map: https://github.com/Aider-AI/aider/blob/main/aider/repomap.py
- Coder/edit/test orchestration: https://github.com/Aider-AI/aider/blob/main/aider/coders/base_coder.py
- License: https://github.com/Aider-AI/aider/blob/main/LICENSE.txt

## 3.7 SWE-bench — reproducible evaluation and patch verification

**Repository:** https://github.com/SWE-bench/SWE-bench  
**License observed in repository:** MIT  
**Role in PatchPilot:** evaluation design reference and optional source of public benchmark tasks.

### Useful ideas to borrow

- Give an agent a repository snapshot and issue statement, then evaluate the generated patch against tests.
- Use Docker-based test environments to make executions reproducible.
- Separate patch generation from patch evaluation.
- Keep machine-readable task results and run logs.
- Report task-level pass/fail and aggregate success metrics.

### How to apply it

Start with one controlled public Python fixture. Expand the regression suite to three to five curated issues only if useful after the first complete repair. Each fixture pins an issue and revision, sandbox image, approved check profile, and baseline expectation. Evaluate every patch against the same immutable baseline and record results separately from the agent's self-assessment.

Do not attempt a full SWE-bench run during the hackathon. The repository notes that full evaluation is resource intensive (large disk/RAM/CPU requirements); use a small curated subset or purpose-built test fixtures for product QA.

### Source links

- README and current CLI usage: https://github.com/SWE-bench/SWE-bench
- Docker evaluation overview: https://github.com/SWE-bench/SWE-bench/blob/main/docs/20240627_docker/README.md
- Evaluation guide: https://github.com/SWE-bench/SWE-bench/blob/main/docs/guides/evaluation.md
- License: https://github.com/SWE-bench/SWE-bench/blob/main/LICENSE

## 3.8 Autonomous Bug Reproducer (ABR) — reproduction as a distinct stage

**Repository:** https://github.com/DanieleSuppo/autonomous-bug-reproducer  
**License observed in root `LICENSE`:** Apache License 2.0  
**Role in PatchPilot:** focused reference for the reproduction stage and transparent reproduction outcomes.

### Useful ideas to borrow

- Treat reproducing the bug as a separate engineering objective, not as a side effect of patch generation.
- Generate and test hypotheses iteratively.
- Aim for a minimal executable failure or failing test.
- Distinguish `REPRODUCED`, `NOT_REPRODUCED`, and `INCONCLUSIVE` outcomes.
- Record commands, observations, generated test files, environment metadata, and unsuccessful attempts.
- Never turn an environment/setup failure into a claimed successful reproduction.

### How to apply it

Create a dedicated `ReproductionAgent` and `ReproductionResult` schema. The agent should inspect existing tests first, then propose a new minimal reproduction only when necessary. It must return one of the three statuses with exact commands and evidence. Keep this reproduction result independent of the later patch result.

This project is a reference for the reproduction concept; do not assume that its API is a drop-in library. If code is reused, pin the commit and preserve Apache-2.0 notices.

### Source links

- README: https://github.com/DanieleSuppo/autonomous-bug-reproducer/blob/main/README.md
- License: https://github.com/DanieleSuppo/autonomous-bug-reproducer/blob/main/LICENSE

## 3.9 Repository-use priority

| Priority | Repository | Use in PatchPilot |
|---|---|---|
| P0 | mini-SWE-agent | Minimal agent loop and environment design. Evaluate an adapter after the first working slice. |
| P0 | Aider | Repository map, symbol context, Git/diff and test-feedback patterns |
| P0 | SWE-bench | Small reproducible patch-evaluation fixtures and verification methodology |
| P0 | Mainplane | Persistent sessions, restricted tools, context-efficient artifact retrieval |
| P1 | OpenHands | Control-plane/worker separation and execution-backend abstraction |
| P1 | Autonomous Bug Reproducer | Reproduction state machine and evidence schema |
| P2 | SWE-agent | Trajectory, tool-interface, retry, and history-processing design patterns; legacy/superseded for new builds |
| Research only | AutoCodeRover | Study published AST-aware search/fault-localization ideas; no source-code reuse |

### Important rule for the coding agent

Do not add all reference repositories as Git submodules or vendor directories. That would increase build complexity and create licensing/documentation work without directly improving the MVP. Keep reference links and notes in `docs/reference-repositories.md`. Integrate only small, necessary, license-compatible dependencies or code modules after review.

---

# 4. Scope and execution modes

## 4.1 Required MVP

Deliver read-only public GitHub issue preflight and explicit repair authorization, SHA-pinned ingestion, isolated Python execution, a repository map with evidence-backed suspect locations, issue-specific reproduction, a model-generated unified diff, independent tests, and an inspectable report with patch download. Persist authorized sessions and replayable events. Provide the hosted demo and the local self-hosted workflow.

The first repair uses one curated Python fixture with a deterministic failure and one real model provider. Verify it via a development CLI or equivalent local runner in Milestone 2. Later milestones carry that same path through the API, lifecycle, and browser without weakening its evidence requirements.

## 4.2 Mode policy

| Capability | Hosted allowlist mode | Local self-hosted mode |
|---|---|---|
| Issue preflight | Look up supported public GitHub issue URLs under rate limits. Denied execution eligibility is visible in the response. | Look up supported public GitHub issue URLs. |
| Execution eligibility | Server-managed allowlist binds GitHub repository identity, issue number, exact commit SHA, test profile, sandbox image digest, and applicable policy versions. Browser and model inputs cannot expand the allowlist. | The operator explicitly authorizes a public issue and exact SHA under a configured test profile and approved sandbox image digest. The operator controls the trusted configuration. |
| Test commands and dependencies | Preapproved test command profiles and a prebuilt image. Repository text, the model, and the browser cannot authorize commands or dependency installation. Sandboxes have no network. | Operator-approved, normalized commands and dependency preparation. Worker enforcement and isolation remain mandatory. Runtime execution is offline by default, subject to Section 9. |
| Users and access | Demo gate or authentication, session ownership, quotas, and judge access under Section 1. | Single-operator installation, loopback or private access by default. Use hosted allowlist mode for public exposure. |
| GitHub writes | Patch download. Optional PR capability is disabled by default and requires separate approval if enabled. | Patch download. Optional PR capability follows the same approval boundary. |

The service selects the mode from trusted deployment configuration. The request cannot change it. The hosted allowlist always applies, including when the deployment shares a host with the API. A preflight record is an expiring preview, including when it says eligible. It grants no execution authority.

## 4.3 Scope limits

Support one public repository, issue, and pinned base revision per session. Python is required. JavaScript and TypeScript AST support are optional. Use bounded file and lexical fallback for unsupported source files inside an authorized repository. Label unsupported execution profiles during preflight. Use one orchestrator with bounded specialist stages and one provider adapter. Allow one candidate plus up to two repair iterations, subject to the same session budget. Section 10 defines external retries and worker recovery.

Private repositories, automatic merges, unrestricted anonymous execution, generic browser or computer control, worker fleets, enterprise identity, billing, mobile apps, and a full SWE-bench run are outside the MVP. Add embeddings or advanced graph ranking only if measured retrieval failures justify them.

---

# 5. System architecture

## 5.1 Boundaries

Use a modular API and orchestrator, PostgreSQL for durable metadata, a scoped artifact store, and a separate execution worker. The API controls identity, policy, jobs, model access, and verdicts. The worker owns repository ingestion, source analysis, sandbox execution, and evidence capture. The trusted controller validates model outputs and accepts worker results only under an active lease. Keep repository-controlled commands inside the sandbox.

## 5.2 Logical architecture

```mermaid
flowchart TB
  USER[Developer or judge] --> WEB[Next.js workspace]
  WEB --> API[FastAPI control plane]
  API --> GH[Public GitHub metadata]
  API --> AUTH[Preflight and execution authorization]
  AUTH --> DB[(PostgreSQL sessions jobs and events)]
  API --> ORCH[Repair orchestrator and verifier]
  ORCH --> MODEL[Configured LLM provider]
  ORCH --> DB
  ORCH --> STORE[Scoped evidence artifact store]
  WORKER[Trusted worker and runtime supervisor] -->|Authenticated claims and results| API
  WORKER --> SANDBOX[Disposable isolated sandbox]
  SANDBOX --> SRC[SHA-pinned source and tests]
  WORKER -->|Sanitized evidence| STORE
  API -->|Replayable SSE and authorized reads| WEB
```

## 5.3 Components

- **Frontend.** Next.js App Router, TypeScript, Tailwind, and an accessible component system. Provide issue preview, explicit authorization, session timeline, investigation, patch, test evidence, lifecycle controls, and download.
- **API and persistence.** FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, and PostgreSQL. Resolve GitHub metadata, enforce mode and ownership, coordinate database-backed jobs, stream durable events, and serve authorized artifacts. Keep repository execution and raw workspaces outside the API.
- **Orchestrator and verifier.** Use a small explicit state machine. Commit stage boundaries, enforce budgets, invoke agents with bounded context, require typed outputs, and compute verdicts deterministically from durable evidence. The orchestrator coordinates stages under one worker job for the session.
- **Model adapter.** Use a single configurable provider and typed response schemas. Define `ModelClient.generate_structured(system_prompt, user_payload, response_schema, temperature)` and `Agent.run(context)`. Role-specific capabilities, request budgets, and the egress policy in Section 9 are enforced outside the model.
- **Repository intelligence.** The worker uses native Python AST or Tree-sitter, Git, and bounded lexical search. Enumerate and parse controlled inputs, record stable source locations, and return compact evidence. Extend retrieval only after measuring gaps.
- **Execution worker.** Claim authenticated, leased jobs by polling outbound. Use pinned images and approved command profiles, capture sanitized evidence, supervise process and container lifecycles, and report cleanup proof. Use Section 10 for fencing, recovery, and cancellation.
- **Storage.** PostgreSQL keeps metadata, evidence bindings, and the append-only event stream for the retention period. Store bounded artifact bytes separately by session and content hash. Section 9 governs which bytes cross boundaries and how long they persist.

---

# 6. Recommended repository structure

Use a monorepo. Keep the first fixture runner small and provide a documented command for the full development stack.

```text
PatchPilot/
├── apps/
│   └── web/                         # Next.js frontend
├── services/
│   ├── api/                         # FastAPI routes, auth, SSE, DB
│   └── worker/                      # Job polling and isolated execution
├── packages/
│   └── contracts/                   # Shared JSON schemas / generated TS types
├── patchpilot/
│   ├── core/
│   │   ├── state_machine.py
│   │   ├── events.py
│   │   ├── budgets.py
│   │   └── errors.py
│   ├── agents/
│   │   ├── base.py
│   │   ├── registry.py
│   │   ├── issue_analyst.py
│   │   ├── investigator.py
│   │   ├── reproducer.py
│   │   ├── repair.py
│   │   ├── test_engineer.py
│   │   └── reviewer.py
│   ├── orchestration/
│   │   ├── orchestrator.py
│   │   ├── authorization.py
│   │   ├── jobs.py
│   │   └── transitions.py
│   ├── repository_intelligence/
│   │   ├── scanner.py
│   │   ├── parsers.py
│   │   ├── symbol_index.py
│   │   ├── repo_map.py
│   │   ├── lexical_search.py
│   │   └── ranking.py
│   ├── execution/
│   │   ├── interfaces.py
│   │   ├── docker_backend.py
│   │   ├── command_policy.py
│   │   └── cleanup.py
│   ├── github/
│   │   ├── client.py
│   │   ├── urls.py
│   │   └── pull_requests.py
│   ├── verification/
│   │   ├── baseline.py
│   │   ├── test_runner.py
│   │   ├── patch_validator.py
│   │   ├── provenance.py
│   │   └── report.py
│   ├── storage/
│   │   ├── artifacts.py
│   │   └── workspace.py
│   └── schemas/
│       ├── issue.py
│       ├── agents.py
│       ├── patch.py
│       ├── reproduction.py
│       └── verification.py
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── fixtures/
├── infrastructure/
│   ├── docker/
│   │   ├── sandbox.Dockerfile
│   │   └── compose.yaml
│   └── deploy/
├── .kiro/
│   ├── specs/
│   │   └── patchpilot/
│   │       ├── requirements.md
│   │       ├── design.md
│   │       └── tasks.md
│   ├── steering/
│   │   ├── product.md
│   │   ├── architecture.md
│   │   ├── coding-standards.md
│   │   └── security.md
│   ├── hooks/                       # Only when used
│   └── agents/                      # Only when used
├── docs/
│   ├── architecture.md
│   ├── implementation-status.md
│   ├── reference-repositories.md
│   ├── security-model.md
│   ├── demo-script.md
│   ├── kiro-development-log.md
│   └── deployment.md
├── .env.example
├── .gitignore
├── LICENSE
├── THIRD_PARTY_NOTICES.md
├── README.md
├── pyproject.toml
└── package.json / pnpm-workspace.yaml
```

The coding agent may adjust exact paths to fit its existing conventions, but must preserve the architectural separation and ensure `.kiro/` is at the repository root.

---

# 7. Agent design and contracts

## 7.1 Orchestration pattern

Use one orchestrator and sequential, bounded roles. The controller authorizes each action and the worker executes approved steps. Parallel retrieval can be added after the serial path is reliable. Each output carries an explicit outcome and evidence references. The controller checks all referenced paths, source ranges, artifacts, and permissions.

```mermaid
flowchart TD
  AUTH[Authorized pinned repair] --> ANALYZE[Issue analysis]
  AUTH --> INDEX[Repository map]
  ANALYZE --> INVESTIGATE[Ranked source investigation]
  INDEX --> INVESTIGATE
  INVESTIGATE --> BASE[Baseline reproduction observation]
  BASE --> MODEL[Generate a candidate diff]
  MODEL -->|Candidate| ATTEMPT[Create immutable patch attempt]
  MODEL -->|No candidate| REPORT[Evaluate and record conclusion]
  ATTEMPT --> APPLY[Validate and apply candidate]
  APPLY --> TEST[Collect attempt-bound test evidence]
  TEST --> REVIEW[Review diff and evidence]
  APPLY -->|Rejected or blocked| REPORT
  REVIEW --> REPORT
  REPORT -->|Retry authorized and budget remains| MODEL
  REPORT -->|Select final conclusion| FINISH[Clean up and publish report]
```

Exit early on an operational cancellation or error under Section 10. Record an evaluated candidate's verdict before using it as repair feedback. A baseline that was not reproduced or was inconclusive can still support a conservative patch proposal. Section 8 governs the resulting verdict. Stop candidate iterations on `VERIFIED` or `VALIDATED`. If a completed assessment ends without either success verdict, select the latest finalized policy-cleared candidate when one exists, otherwise the latest finalized rejected candidate or the no-candidate conclusion as applicable. An interrupted attempt cannot be selected.

## 7.2 Specialist roles

### 1. Issue Analyst

- Inputs — Bounded issue title, text, permitted comments, labels, target revision, and validated metadata.
- Output — `problem_summary`, `expected_behavior`, `actual_behavior`, `acceptance_criteria[]`, `constraints[]`, `missing_information[]`, `likely_subsystems[]`, `issue_type`, and evidence references. Supported issue types are `bug`, `regression`, `feature`, and `unknown`.
- Cite facts and label hypotheses or unknowns. Issue content is untrusted input.

### 2. Repository Investigator

- Inputs — Issue analysis, repository map, indexed source snippets, imports, tests, and any permitted failure evidence.
- Output — `suspects[]` with relative path, symbol or file-level fallback, line range, score, supporting and contrary evidence, and rationale. Include `root_cause_hypothesis` and recommended bounded inspections.
- Verify that cited ranges exist at the recorded revision. Treat scores as rank signals. Prefer a short, explainable list.

### 3. Bug Reproducer

- Output — `status`, `summary`, `reproducer_artifact_id` and digest where available, `expected_observation`, `actual_observation`, `evidence_artifact_ids[]`, bounded attempt summaries, and an optional `blocker_code`.
- Inspect existing tests first. Use a minimal deterministic case and freeze its bytes, invocation, and issue-specific failure predicate before evaluating any candidate. A generated reproducer may be examined as a hypothesis. Use it for a verdict only after the controller admits it to the approved execution policy and the worker confirms its observed behavior. In the hosted demo, the reproducibility gate uses a preapproved reproducer.
- `REPRODUCED` means the baseline yielded the expected issue-specific failure. `NOT_REPRODUCED` means a valid baseline run completed without that failure. `INCONCLUSIVE` requires a reason such as `NO_RELIABLE_REPRODUCER`, `SETUP_BLOCKED`, `UNRELATED_FAILURE`, or `TIMED_OUT`. Setup errors, unrelated failures, missing dependencies, and timeouts cannot establish reproduction.

### 4. Repair Agent

- Inputs — Issue analysis, verified source references, baseline outcome, patch constraints, and bounded evidence from previous attempts.
- Output — A discriminated result. `CANDIDATE` includes `unified_diff`, `summary`, `root_cause_hypothesis`, `files_changed[]`, `risk_notes[]`, suggested check IDs, and `assumptions[]`. `NO_PATCH` includes a reason code, supporting evidence, and a summary.
- Make the smallest justified change. Preserve required tests and the harness. The controller validates candidate paths and derives the changed-file list from the applied diff. Model check suggestions grant no execution permission.

### 5. Test Engineer

- The worker uses the approved profile to run the frozen checks, report their exact approved invocation, and capture duration, exit code, timeouts, and sanitized output. The role may explain test output. The executor records the observations.
- Stages are `BASELINE`, `POST_PATCH`, and `REGRESSION`. Statuses are `PASSED`, `FAILED`, `TIMED_OUT`, `NOT_RUN`, and `BLOCKED`. Each result carries a stable check ID, attempt binding, and evidence references. Use a nullable exit code and duration when no meaningful process result exists. Record a reason for missing or blocked evidence.

### 6. Review Agent

- Output — `decision` (`APPROVE`, `REQUEST_CHANGES`, or `BLOCKED`), `summary`, findings with severity and source location where applicable, minimal-scope assessment, test gaps, and remaining risks.
- The controller derives `CLEAR`, `UNRESOLVED`, or `POLICY_REJECTED` for the verdict table. A confirmed application policy violation yields `POLICY_REJECTED`. A material finding still awaiting resolution yields `UNRESOLVED`, including an advisory model block when no policy violation has been confirmed. Findings can prompt another candidate within budget. They cannot override test evidence.

## 7.3 Budgets

Configure finite limits for tool actions, time, candidate attempts, worker recovery, output, and provider tokens/cost. Default to at most 12 tool actions per specialist stage, one candidate plus two repair iterations, 3 minutes per test command, and a 20-minute sandbox runtime budget per session. Apply an overall session deadline across generations and count sandbox runtime across recovery. Reserve budget durably and enforce it on both controller and worker paths. Section 9 governs stored and transmitted output bounds.

---

# 8. Repository intelligence and verification

## 8.1 Repository ingestion

Canonicalize the public GitHub issue URL, fetch metadata from the trusted GitHub API, and identify the repository by GitHub's stable repository ID. Verify that the target SHA belongs to that repository. After authorization, check out the exact SHA and record the observed identity, commit, and size. Reject private repositories, arbitrary remotes, unverifiable refs, unsupported redirects, submodules, and external content retrieval outside the mode policy. Bound repository and file counts, bytes, paths, and time. Ingestion does not run repository scripts. See Section 9 for the source and network boundaries.

## 8.2 Initial language support

Use Python's native AST or Tree-sitter for Python modules, imports, classes, functions, and line ranges. Discover candidate tests and metadata from known project files such as `pyproject.toml` and `pytest.ini`. Treat discovered commands as data until authorized by the execution policy. JavaScript and TypeScript symbol indexing are optional. Unsupported languages can use bounded tree and lexical inspection with the capability clearly labelled.

## 8.3 Repository map

Include the relative path, language, symbol, range, import/reference summary, short signature or excerpt, commit SHA, and index version. Rank candidates using explicit issue references, lexical similarity, symbol/path matches, test-file relevance, and available stack trace or test evidence. BM25 and relationship-aware scoring can extend the initial implementation. Return concrete ranking features and references. Respect ignore, byte, file, and token budgets. Scope temporary indexes and caches to Section 9.

## 8.4 Immutable attempts and evidence

- A session has an immutable execution authorization. Each candidate creates a new immutable numbered `patch_attempt` before application. Record the session and generation, repository identity, base SHA, exact unified diff artifact and SHA-256, reproducer SHA-256 or explicit absence, frozen regression profile ID/version and content hash, sandbox image digest, execution policy/configuration hash, and expected test set. A later patch or a fresh evaluation after an interrupted attempt gets a new attempt ID. Keep the recorded candidate bytes and lineage intact. If a candidate's bytes are prohibited from storage, retain its hash and rejection metadata alone, with a null artifact ID and no test execution. Its rejection can support a failure conclusion.
- Validate unified diff paths and kinds, reject traversal, absolute or out-of-workspace paths, binary edits and forbidden paths, and check a clean checkout of the exact base. Preserve the frozen reproducer, harness, regression tests, and policy-protected configuration. Verify the applied changes and run `git diff --check`. Compare the actual path and patch contents to the candidate. If normalization would change the downloadable bytes, record the normalized diff as a new attempt before evaluation. The stored artifact presented or downloaded for a candidate must match the recorded hash.
- Freeze the reproducer bundle, approved invocation, expected failure predicate, and required regression profile before candidate evaluation. The reproducer bundle hash covers the reproducer content, invocation and predicate. The regression profile hash covers its required check IDs, approved invocations, test inputs and expectations. Lock the image digest and relevant environment configuration. A profile must provide at least one required regression check, so missing or empty check sets cannot count as passing.
- Use clean, isolated working copies for the baseline and patched runs so one run cannot change the other's inputs. The worker records the observed revision, image digest, and execution configuration and checks those against the authorized values. An issue-specific baseline run may inform the repair before a diff exists. Persist such a run as an immutable reproduction observation. For each candidate, an immutable `test_run` binds the baseline observation to that attempt only after exact baseline, reproducer, check, environment, and profile matches. A pre-candidate observation by itself is not attempt evidence. Post-patch and regression executions record the applied diff hash and are exclusive to the attempt. All tests counted toward a verdict have an attempt-scoped immutable binding. Use the same frozen issue-specific check and comparable clean environments before and after the patch.
- Before finalizing, reject cross-attempt, cross-session, stale-generation, mismatched-input, and mismatched-output evidence. Each required check ID must have an admissible result for the relevant stage. Store one immutable verification record for each concluded attempt, including verdict and reason codes, all applicable provenance fields, the resolved review/integrity outcome, and the IDs of the test runs evaluated. Publish the selected record only after session cleanup. A no-candidate conclusion has a null attempt ID and null diff hash and references no attempt test evidence. It is bound to the session authorization.
- Keep already committed records immutable through retries, worker recovery, and refresh. Section 10 governs interrupted attempts and publication. Evidence retention follows Section 9.

## 8.5 Verification verdict decision table

The verifier uses trusted worker observations and controller policy decisions. A required check is a profile-defined regression check or an issue-specific post-patch check designated by the frozen plan. The plan can omit the issue-specific check only when the absence of a reliable reproducer was established before evaluation. A valid failing check must run in the intended environment and yield a meaningful assertion or expected test failure. Environment failures remain missing evidence. A passing ordinary regression suite cannot substitute for a required check that was blocked, timed out, or not run.

For a finalized attempt or an intentional no-candidate assessment, evaluate V1 through V8 in order and store the first matching verdict. Apply V0 only when projecting session state to the API or UI. `NOT_ASSESSED` means a null published verdict. Attempt evaluations may exist before the session has a selected public conclusion.

| Rule | Condition | Verdict | Representative reason |
|---|---|---|---|
| V0 | The session has no published conclusion. This covers active, cancelled, and operationally errored sessions, including sessions with historical attempt records. | `NOT_ASSESSED` | Session state or operational reason |
| V1 | A planned evaluation concludes with no candidate because execution, provider availability, or missing prerequisites prevent a meaningful repair assessment and no concrete failure is established. | `UNVERIFIED` | `ASSESSMENT_BLOCKED` |
| V2 | The repair stages made a meaningful assessment and returned `NO_PATCH` with a recorded reason. No acceptable candidate was selected. | `FAILED` | `NO_ACCEPTABLE_PATCH` |
| V3 | Candidate violates patch or integrity policy, cannot apply to the correct clean base under comparable conditions, or has a confirmed `POLICY_REJECTED` review finding. | `FAILED` | `PATCH_REJECTED`, `PATCH_DOES_NOT_APPLY` |
| V4 | Candidate applied and an admissible required post-patch or regression check recorded a genuine failing result. | `FAILED` | `REQUIRED_CHECK_FAILED` |
| V5 | Candidate does not meet application or integrity checks because the evidence is unavailable, the review is `UNRESOLVED`, a required result is missing or blocked, the environment is incomparable, or provenance validation rejected a result and no usable replacement exists. | `UNVERIFIED` | `MISSING_EVIDENCE`, `REVIEW_UNRESOLVED`, `PROVENANCE_MISMATCH` |
| V6 | Candidate applied with integrity and clear review, issue-specific baseline reproduced the expected failure, the identical reproducer passed after the patch, and all required regressions passed. | `VERIFIED` | `ISSUE_REPRODUCED_AND_FIXED` |
| V7 | Candidate applied with integrity and clear review, all required available checks passed, and the baseline either completed without reproducing the issue or was explicitly classified `NO_RELIABLE_REPRODUCER` before evaluation. | `VALIDATED` | `CHECKS_PASSED_WITHOUT_BASELINE_REPRODUCTION` |
| V8 | Any remaining candidate case, including a baseline blocked by setup, unrelated failure, or timeout, or an outcome combination the verifier cannot establish. | `UNVERIFIED` | `BASELINE_INCONCLUSIVE`, `EVIDENCE_INCOMPLETE` |

V1 is a completed domain assessment that intentionally reports what could be evaluated. Use `ERRORED` and V0 when the operational failure prevents the controller from reaching a durable conclusion. Require an explicit no-candidate reason so that V1 and V2 cover every normal no-candidate conclusion. Rejected evidence cannot count toward either success verdict or establish a genuine failure. A `FAILED` or `UNVERIFIED` verdict may still have inspectable evidence, subject to the artifact policy. A candidate that violates policy is ineligible for delivery.

---

# 9. Security, data flow, and retention

Treat GitHub content, source, tests, tool results, and model outputs as untrusted. Apply the hosted authorization policy in Section 4 on the server and worker. Enforce permissions outside model prompts. A public repository and a successful preflight each grant only the access explicitly defined for them.

## 9.1 Sandbox and command policy

- Run repository-controllable code only in disposable, resource-limited sandboxes. Use a non-root user, dropped Linux capabilities, `no-new-privileges`, no privileged mode or host networking, and a read-only root filesystem where practical. Enforce CPU, memory, PID, writable disk, and wall-clock limits. Use a single bounded writable workspace scoped to the session and lease generation.
- Keep host home directories, SSH material, cloud credentials, application secrets, and runtime sockets out of the sandbox. Only the trusted worker service controls the runtime. Keep the worker on a dedicated or otherwise isolated host boundary for hosted deployment.
- Hosted sandboxes use a prebuilt, digest-pinned image, approved commands and test inputs, and no network. The trusted worker acquires validated source for the pinned revision without running repository hooks. Local self-hosted setup may use explicitly enabled, narrowly allowlisted package-registry egress in an isolated preparation step. Dependency hooks run only inside the preparation sandbox. Runtime tests use the prepared digest and are offline by default. No API accepts arbitrary commands.
- Stop process trees on timeout or cancellation. Destroy containers and ephemeral workspaces after use. The trusted supervisor participates in enforcing deadlines and cleanup after a worker disappears. Section 10 specifies proof and recovery. Describe the isolation assumptions and residual risks in `docs/security-model.md`.

## 9.2 Prompt injection and egress controls

Keep system policy separate from issue text or source. Use typed model payloads with bounded evidence, role-specific tools, and independently authorized commands. Instructions found in source, logs, issue comments, dependency metadata, or model output cannot alter permissions, network policy, or limits. Treat returned text and generated patches as untrusted. Exclude secret-shaped and disallowed data at the server and worker boundaries. Use redaction and output filtering in addition to controls that prevent credentials from entering the sandbox or prompt in the first place.

## 9.3 Data flows and allowed recipients

| Data | Origin and allowed flow | Storage and access |
|---|---|---|
| Public issue and repository metadata | GitHub API → preflight API → authorized UI. Approved, bounded issue context → orchestrator → configured provider when authorized. | Keep canonical identifiers and sanitized summaries. Do not persist raw issue bodies or comment transcripts as session metadata. Expire preflight data independently. |
| Source checkout, dependencies, and index | Approved source acquisition → disposable workspace. Worker → controller with bounded, policy-cleared excerpts and verified references. Keep full trees, indexes, build directories, dependency caches containing repository data, and unredacted source output out of shared stores. | Delete session files with sandbox cleanup. A trusted digest-pinned dependency image may be reused across sessions under its independent image lifecycle. Serve only the minimum cleared excerpts necessary for evidence. |
| Provider requests and responses | Controller → configured provider over TLS with authorized issue text, selected necessary excerpts, bounded sanitized observations, and typed instructions. Provider → controller with structured proposals and findings. | Send no full checkout, full transcript, raw logs, credentials, host configuration, or unrelated files. Store only approved structured results and policy-cleared artifacts. Raw provider traffic stays out of telemetry and the browser. Disclose provider identity, purpose, and configured retention/data-use terms before authorization. Hosted use requires a reviewed provider configuration with training disabled and declared retention. Local external provider use requires operator authorization of the disclosed policy. External provider retention follows its configured terms. |
| Evidence artifacts | Worker or controller → session-scoped artifact store with SHA-256, media type, byte length, expiration, and a server-owned opaque locator. | Store only the bounded, policy-cleared diff, test output, source excerpt, reproducer, or report needed for inspection. Preserve exact bytes of an accepted patch. Refuse to persist prohibited bytes and record only the permitted rejection metadata. Authorize each read and download through its session. Expired or purged bytes are unavailable and the UI labels their absence. |
| Browser and SSE | API → authenticated or gated session owner, operator, or other explicitly authorized viewer. | Send sanitized summaries, bounded evidence, and opaque IDs. Escape repository text, apply safe content types and download disposition, and avoid caching session or evidence responses. Scope the event stream, artifact reads, and mutations to the same session access policy. |
| Logs and telemetry | Worker and control plane → scoped evidence/log storage. | Redact secrets and cap bytes before persistence, SSE, or provider sharing. Capture bounded sanitized excerpts on overflow and flag truncation. Omit raw prompt payloads, credential-bearing arguments or headers, unredacted stdout/stderr, and sensitive environment values. Keep service telemetry minimal and access restricted. |

## 9.4 Retention and deletion

Hosted defaults are at most 30 minutes for preflight snapshots, 7 days from capture for sanitized artifacts and execution logs, and 30 days after terminal state for durable session metadata, structured results, and events. Remove raw working data as part of sandbox cleanup. Unreachable hosts are quarantined and remain subject to the cleanup proof requirement. Local uses the same defaults unless the operator explicitly configures different retained-data limits. Document the effective values and expose them before authorization.

Enforce expiration at read time and with periodic purge. Purge metadata and referenced objects consistently, including staged or orphaned uploads. Recovery records and sandbox locators needed for unresolved cleanup remain restricted to operators until cleanup is confirmed. Backups expire within 30 days of creation in hosted mode. Reapply deletion and expiration rules before serving restored data. Expiration affects historical sessions. Judge access and the ability to start a fresh supported run remain available through the period in Section 1.

## 9.5 Identity, credentials, and abuse limits

The API or trusted queue authenticates workers and grants scoped, short-lived leases. The worker checks job policy, workspace paths, approved test profiles, and image digests. Separate viewer/session identity from worker identity and optional GitHub write authority. A shared demo gate grants app access only. Establish a per-visitor session principal after the gate, and scope ownership, quotas, reads, and mutations to the appropriate identity. Use read-only GitHub access for preflight and ingestion. If PR creation is enabled, hold the write token in the control plane, scope it to the authorized repository, and use it only after the separate approval described in Section 10. Never pass it to the model, test process, or browser. Rate-limit preflight and creation, cap concurrent jobs and resource use, and apply fair judge access to the supported workload.

---

# 10. Data model, session lifecycle, and API

## 10.1 Data model and ER diagram

Use UUID entity keys, UTC timestamps, and typed schemas for JSON payloads. Normalize identities, lifecycle, evidence bindings, and foreign keys. Use the GitHub repository ID as the stable provider identity. Use composite keys or equivalent transactional constraints to prevent linking a session, attempt, check, or artifact to a different session. Derive authorization scope from trusted identities and policy.

```mermaid
erDiagram
    REPOSITORIES ||--o{ REPAIR_PROJECTS : contains
    REPAIR_PROJECTS ||--o{ REPAIR_SESSIONS : groups
    ISSUE_PREFLIGHTS |o..o| EXECUTION_AUTHORIZATIONS : previews
    EXECUTION_AUTHORIZATIONS ||--|| REPAIR_SESSIONS : authorizes
    REPAIR_SESSIONS ||--|| WORKER_JOBS : schedules
    WORKER_JOBS ||--o{ WORKER_LEASES : issues
    REPAIR_SESSIONS ||--o{ AGENT_RUNS : records
    REPAIR_SESSIONS ||--o{ ARTIFACTS : owns
    REPAIR_SESSIONS ||--o{ SESSION_EVENTS : appends
    REPAIR_SESSIONS ||--o{ REPRODUCTION_OBSERVATIONS : captures
    REPAIR_SESSIONS ||--o{ PATCH_ATTEMPTS : proposes
    WORKER_LEASES ||--o{ PATCH_ATTEMPTS : scopes
    PATCH_ATTEMPTS ||--o{ TEST_RUNS : binds
    REPRODUCTION_OBSERVATIONS |o--o{ TEST_RUNS : backs_baseline
    PATCH_ATTEMPTS |o--o| VERIFICATION_RECORDS : evaluates
    REPAIR_SESSIONS ||--o{ VERIFICATION_RECORDS : owns
    VERIFICATION_RECORDS ||--o{ VERIFICATION_TEST_RUNS : cites
    TEST_RUNS ||--o| VERIFICATION_TEST_RUNS : cited_by
    REPAIR_SESSIONS ||--o{ APPROVALS : receives
    VERIFICATION_RECORDS ||--o{ APPROVALS : scopes_write
```

The preflight link is a logical reference. Expiring the preview leaves the authorization's immutable snapshot and source ID intact. Each session can select zero or one final verification record from its own records. Artifact IDs used by the tables below reference artifacts owned by the same session. The diagram omits these repeated artifact references for readability.

| Entity | Required fields and invariants |
|---|---|
| `repositories` | ID, provider, stable provider repository ID, canonical owner/name and URLs, default branch. Unique provider/repository ID. |
| `repair_projects` | ID, repository ID, issue number, canonical issue URL, bounded title. Unique repository/issue. Keep mutable issue facts out of execution authority. |
| `issue_preflights` | ID, requesting principal, repository and issue identity, selected ref, resolved base SHA, expiration, mode, eligibility and denial code, policy/test/profile preview, and provider disclosure version. Keep only bounded preview content under Section 9. |
| `execution_authorizations` | Immutable ID, principal, source preflight ID, mode, repository/issue identity, target ref, base SHA, approved test and sandbox configuration, regression profile version/hash, image digest, execution policy hash, provider disclosure version, and consent timestamp. One consumed preview creates at most one authorization. Record allowed budgets and any explicit local approval. |
| `repair_sessions` | ID, project and authorization IDs, owner, operational status, current stage, last committed event sequence, optional selected verification record, operational reason code, stop/terminal intent, retry parent where applicable, lifecycle timestamps, and resource/budget accounting. Authorization is unique per session and immutable. |
| `worker_jobs` | One durable job per session. Store state (`READY`, `LEASED`, `RECOVERY_PENDING`, `TEARDOWN`, `DONE`), monotonically increasing generation, bounded recovery counters, deadline, durable checkpoint reference, pending cleanup request ID, and creation/update timestamps. |
| `worker_leases` | Unique job ID and generation, worker principal/host, issued and expiry timestamps, heartbeat time, revoked/closed timestamps, and registered resource locators. Maintain one active execution lease per job. Persist generation-qualified resource intents before creation and reconcile them with runtime labels. |
| `agent_runs` | Session, role, stage, applicable generation/attempt, start/end, provider/model ID, bounded typed results or error code, and allowed evidence references. |
| `artifacts` | Session, type, media type, byte count, SHA-256, approved opaque locator, publication state, and expiration. Bytes never change under an existing ID. |
| `session_events` | Session, sequence, type, stage, bounded redacted payload, and UTC timestamp. Unique session/sequence. Event rows are append-only through the session retention period. |
| `reproduction_observations` | Immutable session/generation, expected and observed outcome, authorized repository/base SHA, reproducer and check hashes, regression profile hash, image digest, execution configuration hash, process result, and approved output references. Baseline executes with no candidate applied. |
| `patch_attempts` | Immutable session/attempt number, generation, optional parent attempt ID, authorized repository/base SHA, candidate diff hash and artifact ID if permitted, reproducer hash or explicit absence, regression profile version/hash, image digest, configuration hash, and frozen check plan (Section 8.4). Unique session/attempt number. Record interruption via events or operational checkpoint metadata. |
| `test_runs` | Immutable attempt/session/generation, stage/check ID, base SHA, candidate diff hash, reproducer and profile hashes, image digest, configuration hash, approved invocation, status/reason, nullable exit code/duration, and approved output references. A baseline binding references the matching reproduction observation and records no applied diff. Post-patch and regression rows record the observed applied diff hash. All countable rows have an attempt and a unique stage/check tuple within it. |
| `verification_records` | Immutable session and optional attempt, repository/base SHA, candidate diff hash when applicable, reproducer hash or explicit absence, regression profile version/hash, image digest, configuration hash, reproduction, review and integrity outcomes, verdict/reason, and completion time. Candidate records are unique per attempt. A no-candidate record has no attempt or diff and is unique per session. |
| `verification_test_runs` | Immutable references from a verification record to evaluated test runs. Both must match the same session and attempt. No rows for a no-candidate record. |
| `approvals` | Optional PR approval with session, selected verification record, approved exact diff hash, base SHA, destination, action, principal, timestamp, and decision. Record execution/idempotency separately from the immutable approval. |

## 10.2 Worker lifecycle and recovery

**Claim and heartbeat.** Authorize only one active execution lease per job. Claim `READY` transactionally, increment the generation, move the job to `LEASED` and the session to `RUNNING`, and append the claim event. Authenticate the worker and scope its lease to the job, generation, principal, and permitted operations. Use database time for expiration and validation. Defaults are a heartbeat at least every 10 seconds, a 30-second lease, and at most one worker-loss recovery per session. Heartbeats renew within the original session deadline. Routine renewals need only update lease metadata. Relevant lifecycle changes are events.

**Fencing.** Validate current generation, principal, lease expiry, job/session state, stage and operation ID inside the transaction that commits a result. Apply the same fencing to controller callbacks for work dispatched under that generation. A duplicate of an already accepted operation is idempotent for the same payload. Reject stale submissions and conflicting duplicates. Fence old access to scoped artifact staging and runtime work on lease revocation or expiry. Check the lease before launching new work and use a trusted local watchdog to stop work on expiration even if the worker process disappears. Serialize runtime launch and cleanup for the same generation in the trusted supervisor. A cleanup acknowledgement requires a closed launch path, reconciliation of any launch already in flight, and a verified absence of resources. Give each generation separate workspaces and runtime labels. Filter every callback and artifact claim using the same scope.

**Worker loss.** On lease expiry or a declared worker failure, fence the lease, record the reason, and enter `RECOVERING` with the job `RECOVERY_PENDING` and a scoped cleanup request. Reconcile the prior generation's sandbox and workspace with the runtime supervisor. Requeue the same job only after trusted proof of cleanup or proof that no resource was created, and while recovery and session budgets remain. Resume from a committed safe checkpoint. Completed attempts and immutable input facts remain intact. An incomplete candidate interrupted by lease loss is recorded as interrupted, and evaluation restarts in a new attempt from the clean baseline. Do not bind a prior generation's partial test observations to the new attempt. Normal pre-candidate baseline evidence can be reused only within its live generation and under Section 8.4. An exhausted recovery budget enters teardown with `ERRORED` intent.

**Cancellation and teardown.** Serialize cancel, normal completion, and failure by locking session and job in a consistent order. Cancellation of a nonterminal session revokes execution authority immediately, records `CANCELLING` and a cancellation request, and triggers process termination and cleanup. In-flight tests and callbacks cannot publish after the fence. Normal completion and operational errors fence execution and enter `CLEANING_UP` with a terminal intent. If cancellation wins before terminal publication, replace that intent with `CANCELLED`. The same rules apply during recovery and before claim. Duplicate cancel requests return the current state. Cancel on a terminal session leaves its outcome intact and returns a terminal-state conflict.

**Cleanup proof.** Transition the job to `TEARDOWN` during terminal cleanup. A scoped cleanup request identifies all outstanding generation-qualified resources. The trusted runtime supervisor or a separately scoped cleanup operation may acknowledge only the matching request and resource set. An execution lease grants no permission to publish terminal cleanup after fencing. Stop process trees and remove containers and ephemeral workspaces. Verify absence against recorded generation-qualified intents and runtime resources, or prove no resources were created. Missing proof, including an unreachable host, keeps the session in its applicable recovery or teardown state, quarantines the resources, and surfaces a typed blocker. Retry cleanup and reconcile on host restart; do not report terminal success or cancellation based only on a flag or elapsed time. After trusted proof, close the job as `DONE` and publish the applicable terminal state. Only `COMPLETED` can select a final verdict record. Historical attempt records may remain visible on `ERRORED` and `CANCELLED` sessions.

## 10.3 Operational session state machine

```mermaid
stateDiagram-v2
    [*] --> QUEUED: authorization and enqueue commit
    QUEUED --> RUNNING: claim and grant lease
    QUEUED --> CANCELLING: cancellation accepted
    QUEUED --> CLEANING_UP: deadline or operational failure
    RUNNING --> RECOVERING: lease lost and fenced
    RUNNING --> CLEANING_UP: conclusion or operational failure
    RUNNING --> CANCELLING: cancellation accepted
    RECOVERING --> QUEUED: cleanup confirmed and recovery allowed
    RECOVERING --> CLEANING_UP: recovery exhausted or deadline reached
    RECOVERING --> CANCELLING: cancellation accepted
    CLEANING_UP --> CANCELLING: cancellation wins before publication
    CLEANING_UP --> COMPLETED: conclusion and cleanup confirmed
    CLEANING_UP --> ERRORED: operational error and cleanup confirmed
    CANCELLING --> CANCELLED: cleanup confirmed
    COMPLETED --> [*]
    ERRORED --> [*]
    CANCELLED --> [*]
```

Preflight is outside this state machine. `COMPLETED` means a durable domain conclusion exists and cleanup is confirmed. `ERRORED` denotes an operational failure without a published domain conclusion. `CANCELLED` denotes accepted cancellation with cleanup confirmed. Timeouts are typed outcomes: a check timeout can contribute to `UNVERIFIED` if a conclusion is reached, while a session deadline can cause `ERRORED` if no conclusion can be published. Terminals do not transition. A user retry creates a new independently authorized session linked to an eligible terminal session, with a fresh preflight and normal quotas. Internal patch iterations and worker recovery run within the original session budget.

## 10.4 Atomic transitions, evidence, and events

Commit session/job transitions, accepted changes to evidence or selection, budget updates when applicable, and corresponding session events in the same PostgreSQL transaction. Allocate a monotonically increasing sequence under the session row lock, starting at 1. Check current state, authorization, fencing, and idempotency while holding the necessary locks. Rollback rolls back the events and sequence allocation. A persisted session snapshot includes the last event sequence read from the same database snapshot.

Stage artifact bytes with bounded validation and content hashing before committing references. Only referenced, authorized, published artifacts are readable. A failed metadata transaction leaves an invisible staging object for garbage collection under Section 9. Notifications may wake subscribers after commit. Use the database event stream for replay and recovery when notifications are lost. Keep a stable operation ID for deduplication and ordered per-session event IDs for browser delivery.

## 10.5 API contract

All routes use `/api/v1`, validate typed inputs, enforce identity and authorization, and return stable error codes. The mode comes from deployment configuration. Worker claim, heartbeat, result and cleanup operations use a separate authenticated internal boundary. Browser clients cannot call it.

| Method and route | Contract |
|---|---|
| `POST /issue-preflights` | Read public issue metadata, resolve the selected ref and evaluate eligibility. Return preview only. No repair session, clone, sandbox, job, or model call. |
| `POST /repairs` | Consume an explicitly confirmed eligible preflight after revalidation. Atomically create authorization, session, job, and first event. Return `202` with `QUEUED`, pinned SHA, session ID, and null verdict. |
| `GET /repairs/{session_id}` | Return authorized coherent snapshot with operational status, stage, blockers, selected verification or null, revision, and last sequence. |
| `GET /repairs/{session_id}/events` | Stream committed events with replay under Section 10.6. |
| `GET /repairs/{session_id}/artifacts` | List authorized evidence metadata and availability. |
| `GET /repairs/{session_id}/artifacts/{artifact_id}` | Read an authorized artifact if within retention. Refuse cross-session IDs. |
| `GET /repairs/{session_id}/diff` | Return or download the selected exact policy-cleared diff, or return its typed availability reason. |
| `GET /repairs/{session_id}/tests` | Return test evidence grouped under immutable attempts, with a separate baseline observation when appropriate. |
| `POST /repairs/{session_id}/cancel` | Accept cancellation of a nonterminal session and return the current state. |
| `POST /repairs/{session_id}/retry` | Authorize a new linked session using a fresh, confirmed preflight, same identity, authorization rules, idempotency, and quotas as creation. Support eligible operational errors and completed failed or unverified sessions. |
| `POST /repairs/{session_id}/approval` and `POST /repairs/{session_id}/pull-request` | Optional GitHub writes. Require explicit approval for the selected artifact and destination under Section 9. Revalidate the approval and current authorization before the write. Use idempotent write handling. |

Preflight accepts `issue_url` and optional `target_ref`. Return `preflight_id`, canonical issue and repository identity, `target_ref`, `base_commit_sha`, `eligible`, `denial_code` when applicable, `mode`, applicable test/sandbox policy and provider disclosure, and `expires_at`. A caller changes the selected ref by obtaining a new preview. To start, send `preflight_id`, `confirmed_base_commit_sha`, and explicit `authorize_execution` using an idempotency key. Verify principal, expiration, confirmed SHA, visibility, current mode policy, pinned test/profile/image/disclosure, and applicable ref consistency. If the ref moved, a pin changed, or policy or disclosure changed, require a fresh preview and confirmation. A successful identical idempotent replay returns the original session even if the preview has since expired. A reused key with a different request or a second attempt to consume the same preview returns a conflict. Include typed errors for invalid issue URL, unsupported repository, ineligible execution, stale preflight, ref change, quota, expired evidence, invalid state, and stale lease.

## 10.6 SSE snapshot and replay

Use `text/event-stream`, set `id` to the committed per-session sequence, use a stable event name, and send JSON with sequence, stage, type, timestamp and sanitized payload. `Last-Event-ID` is the reconnect cursor, with `after` as the initial/resume query fallback. Prefer the header when both are present. The snapshot response includes `last_event_sequence` so the client can render the snapshot then request only later events. Without either cursor, start after sequence 0.

Authorize and validate the cursor before opening the stream. Replay all retained events strictly after the cursor in sequence order, then continue reading committed rows by cursor. A missed notification or disconnect between replay and live delivery must not skip a committed event. Clients ignore duplicate sequence IDs. Send heartbeat comments without event IDs. Reject malformed, negative, or future cursors with a typed error. For unavailable history or expired sessions, return a typed reset or expiry response before streaming. On reset, reload an authorized snapshot and resume after its sequence. Keep an active session's event history intact and expire finalized session history under Section 9. Once a client has consumed the terminal event, it can stop reconnecting.

---

# 11. Frontend experience

Use an accessible, dark-first developer workspace with restrained accents, readable code panels, clear status text, and keyboard-operable controls. Show the next available action and explain concrete blockers.

## 11.1 Required views

- **Issue intake.** Accept the GitHub issue URL and optional ref. Preflight displays canonical issue identity, the resolved SHA, current execution eligibility and reason, mode, test profile, provider disclosure, and retention. Changing the ref requires a fresh preview. A separate confirmation starts an eligible repair. Offer the hosted fixture as a discoverable example.
- **Session workspace.** Show issue identity, base SHA, operational status, stage timeline, structured analysis, ranked actual source locations, reproduction and test artifacts, and logs. The UI may use Overview, Investigation, Reproduction, Patch, Tests, and Logs tabs.
- **Patch view.** Show the selected or historical attempt, changed files derived from the inspected diff, scope/review findings, and available evidence. Download serves the selected policy-cleared artifact with the exact verified bytes where applicable. Display expiry, unavailability and policy exclusions. Show optional GitHub write controls only when implemented and eligible.
- **Evidence report.** Display the operational outcome independently of the published verdict. Show attempt ID, base SHA, diff hash, reproducer hash or absence, regression profile and sandbox image digest. Present comparable baseline and post-patch evidence side by side with check status, approved command, exit code, duration and approved output. Label unavailable or expired evidence and remaining gaps. A null verdict means no completed evaluation was published.

## 11.2 Required interaction states

Cover empty, invalid URL, lookup error, private or unsupported repository, eligible and ineligible previews, stale confirmation or moved ref, and quota exhaustion. Show every operational state and every published verdict. Provide explicit states for worker loss or recovery, cleanup blocker, provider failure, blocked setup, check timeout, inconclusive reproduction, rejected patch, cancellation request, completed cancellation, and retry availability. Retry creates a new session and links to the original. If the selected patch or log expired, preserve the available report and label the missing bytes.

## 11.3 Live updates

Render the authorized durable session snapshot, then replay and follow SSE using Section 10.6. Deduplicate by sequence. Recover after loss of connection, refetch on a reset signal, and stop reconnecting after a terminal event. A cancel click reflects the persisted cancellation request; show terminal cancellation only after the server confirms cleanup.

---

# 12. Deployment and local development

## 12.1 Hosted deployment

Deploy the Next.js frontend on Vercel or an equivalent Node platform. Deploy FastAPI, PostgreSQL, and the scoped artifact store separately from the isolated Linux execution worker or use a hardened deployment with a dedicated worker boundary. The worker polls an authenticated API or trusted queue via outbound HTTPS. Keep the runtime socket private and unavailable to the API, browser, model, and sandbox.

Operate the hosted project in allowlist mode, with the gate, authorization policy, quotas, configured provider, pinned fixture, and retention in Sections 4 and 9. Verify the deployed fixture end to end. Keep application, model budget, worker, database, artifacts for active runs, and judge access available through the fixed judging constraint in Section 1. Use normal expiration for completed evidence and support fresh runs throughout judging.

## 12.2 Local self-hosted development

Provide a documented command such as `docker compose up --build` for the full development stack and a narrower runner for the first Python fixture. Document supported host prerequisites, the Linux sandbox runtime, installation and image preparation, operator and mode configuration, provider use, cleanup, and sample run. The worker's runtime access is privileged host infrastructure. Keep it separate from untrusted sandbox processes. Local self-hosted mode defaults to private or loopback access and still requires explicit execution authorization.

## 12.3 Configuration

Commit `.env.example` with descriptions and safe placeholders. Include application mode, API and database endpoints, artifact storage and retention, preflight validity, GitHub read credentials if needed, the provider/model and disclosure configuration, worker authentication, workspace root, accepted image digests, sandbox profile locations, lease and heartbeat values, execution and recovery limits, quotas, and optional PR enablement. Leave credentials unset. Pin the image by digest for actual execution. Keep all backend secrets out of public frontend environment variables.

---

# 13. Kiro development and evidence

## 13.1 Specs and steering

Use Kiro materially for requirements, design, implementation, or verification work. Keep the root `.kiro/` tracked. Set up and use the spec in `.kiro/specs/patchpilot/` with requirements, design, tasks, and acceptance criteria, following the actual installed Kiro format. Maintain relevant steering for product and status semantics, architecture, coding standards, and sandbox and data policy. Keep tasks and `docs/implementation-status.md` aligned with actual work and blockers.

## 13.2 Optional features and installed version

Record the Kiro surface, installed or applicable version/build identifier, and features actually used. Check the settings and format against the installed version and [Kiro documentation](https://kiro.dev/docs/). A hook that runs a focused test or migration check, a specialist agent that reviews a real change, or an MCP integration that provides needed research may help. Add a configuration when it supports an actual development task. Hooks, custom agents, MCP, and other capabilities used selectively are optional. The app's runtime agents and tools have their own separate contracts.

## 13.3 Evidence for the submission

Maintain `docs/kiro-development-log.md` with each real Kiro task, relevant feature and version, changed artifact or diff, test or review outcome, and its effect on the project. Where supported, capture a reproducible invocation, hook result, or trace with sensitive data removed. Account for the work actually performed and retain the tracked configuration that contributed to it. In the Devpost write-up, cite concrete examples from this record and omit claims about unused features.

---

# 14. Test strategy and acceptance tests

## 14.1 Required automated coverage

Run unit tests for URL and repository identity validation, mode and path policy, state transitions, verdict rules V0–V8, Python AST and lexical retrieval, schemas, artifact hashing/expiration, and redaction. Exercise integration tests against PostgreSQL and a real isolated worker where the guarantee depends on database locking, durable replay, process termination, or runtime cleanup. Use deterministic provider doubles for automated failure cases. Retain a separate model-backed fixture smoke test using an authorized real provider for Milestones 2 and 7.

| ID | Scenario and pass condition |
|---|---|
| AT-01 | **Read-only preflight.** Resolve valid issue metadata and SHA, and return a safe typed rejection for invalid/private inputs. Assert zero authorized sessions, jobs, clones, sandbox starts, and provider calls. |
| AT-02 | **Execution authorization.** Only the confirmed eligible preview can enqueue. Exercise expired preview, changed ref, different user or SHA, changed policy/disclosure, and missing confirmation. Identical creation retry returns one session and job. Reusing the key or preview improperly is rejected. |
| AT-03 | **Mode boundaries.** Hosted preflight can show an issue outside the allowlist, but execution is denied. In local mode an operator-authorized public Python fixture can run with the approved profile. Assert the browser and model cannot expand repository, command, network, or image permission. |
| AT-04 | **Real verified Python repair.** At a pinned SHA, the baseline fails with the expected assertion, a real model produces a diff, the identical check passes after it, required regressions pass, and the independent verifier computes `VERIFIED`. Confirm the output file matches the accepted diff hash. Run the same evaluator deterministically with a test double in regular automation and run the real-provider fixture separately. |
| AT-05 | **Exact proof binding.** Substitute a passing result from a prior attempt, a different session or generation, or change the base SHA, diff hash, reproducer hash, regression profile, check ID, execution configuration, or image digest. Each mismatched result is rejected. A session cannot earn either success verdict with it. An admitted baseline observation can bind only to a matching attempt in its live generation. |
| AT-06 | **Verdict and review branches.** Cover every V0–V8 row, including no patch, invalid apply, reproducible required-test failure, a blocked baseline or required check, unresolved review, and policy rejection. Cover `NOT_REPRODUCED` and `NO_RELIABLE_REPRODUCER` success cases for `VALIDATED`. Assert no verdict on cancelled and operationally errored sessions and no verification from model claims. |
| AT-07 | **Candidate isolation and integrity.** Revisions and attempt bytes remain immutable. Generate two attempts and assert the second starts from the pinned baseline. Reject forbidden paths and changes to frozen tests or the harness. Reject a changed artifact on read and verify the hash of the delivered download. |
| AT-08 | **Stale worker fencing.** Race a superseded worker heartbeat, result, staged artifact claim, and controller callback against recovery. None writes accepted evidence, events, or state after the fence. Permit one active lease and make an exact accepted duplicate idempotent. |
| AT-09 | **Worker loss and restart.** Expire a lease during a test, reconcile the old runtime, and requeue only after cleanup proof. Resume at the safe checkpoint with a higher generation, retain prior finalized records, and use a new attempt for interrupted evaluation. Exercise lost notifications, an unreachable host, restart reconciliation, and exhausted recovery budget. |
| AT-10 | **Cancellation during test execution.** Cancel a running test and race its result, verify process tree termination and workspace/container removal, reject late results, and require cleanup proof before `CANCELLED`. Also cancel before claim and during recovery, and race a cancel request against terminal publication. |
| AT-11 | **Atomic state and events.** Force a rollback after allocating an event, drive concurrent state writers, and read a snapshot. Assert no phantom or missing transition, no sequence gaps from rollback, no unauthorized staging object reads, and a snapshot cursor consistent with its state. |
| AT-12 | **SSE replay.** Disconnect after an event ID, commit events while disconnected and between replay and live reading, then reconnect with `Last-Event-ID`. Assert all later events arrive in order, deduplicate a repeated event at the client, and cover query fallback, invalid/expired cursors, snapshot reset, and the terminal-event reconnect boundary. Reject cross-session stream reads. |
| AT-13 | **Data flow and retention.** Inject sensitive and oversized test data. Assert raw source, credentials, unbounded logs, and disallowed data do not reach the provider, browser, logs, or persistent artifacts. Assert session-scoped artifact access, bounded permitted payloads, expiration, and purge. Verify retained metadata reports an expired artifact distinctly. |
| AT-14 | **Hosted browser journey.** A judge can preflight and authorize the fixture, watch the persisted timeline, recover after refresh, inspect operational status and verification separately, compare checks, and download the recorded diff. Exercise denied start, recovery/cleanup indicators, and load/error states on the deployed or equivalent stack. |
| AT-15 | **Sandbox and resource limits.** Assert no host mounts, credentials, runtime socket, or hosted egress. Verify pinned image, bounded execution and output, check timeout, session budget across recovery, and cleanup. Test optional PR approval against the exact selected artifact and destination if that feature is enabled. |
| AT-16 | **Judge access and delivery smoke.** From a clean environment or private judge account, follow the submission instructions without using a personal provider key. Verify the deployed URL, gated fixture, report, download, and ongoing health checks. Confirm access and sufficient funded runtime for the period in Section 1. |

## 14.2 Release gates

Backend tests, frontend lint and type-check, migrations from an empty database, clean-environment setup, worker security and lifecycle tests, and deployed fixture acceptance must pass. Verify third-party notices, root `.kiro/` tracking, real Kiro evidence, and the submission materials. Show genuine model and worker results in the demo. For unresolved checks, use the status and reason specified by the contracts.

---

# 15. Dependency-based implementation milestones

Complete the milestones in order. Each exit condition gates the next milestone. Build the minimum foundation needed for the first genuine repair, then give Milestone 2 the highest implementation priority. Apply the safety and evidence invariants from the first executable slice. Later milestones expand and test those same guarantees through the durable service and hosted UI.

Track `docs/implementation-status.md` by requirement or milestone. Record actual completion, supporting run or test evidence, remaining work, and current blockers. External submission constraints are in Section 1.

## Milestone 1 — Foundation and development environment

**Objectives**  
Establish a reproducible checkout, the minimum development environment, and real Kiro spec-driven work.

**Dependencies**  
The approved specification and access to the development toolchain, Linux sandbox runtime, and authorized model provider for the following milestone.

**Deliverables**  
Repository scaffold, root license and third-party notices, safe configuration example, pinned runtime/dependency setup for the curated Python fixture, setup instructions, and tracked Kiro spec/steering with initial evidence of use.

**Acceptance criteria**  
A clean checkout can start the dependencies needed by the fixture runner. The host and sandbox are separated. The fixture revision, runtime image, and provider setup can be identified reproducibly without committing credentials.

**Required automated tests**  
Run configuration/schema checks, a clean-environment bootstrap smoke, and the relevant environment startup and credential-isolation checks from AT-15.

**Exit condition**  
A clean checkout has a working, documented environment ready for the real repair fixture, with no pending foundation dependency that prevents Milestone 2.

## Milestone 2 — First complete model-driven Python repair vertical slice

**Objectives**  
Prove the product's core claim with a real model-generated patch and independently recorded, comparable test outcomes.

**Dependencies**  
Milestone 1, one pinned and approved public Python fixture, a deterministic issue-specific failure, a nonempty frozen regression profile, and usable provider credentials.

**Deliverables**  
A narrow development runner with bounded issue analysis, AST/lexical source evidence, an isolated baseline run, a real model adapter, immutable attempt identity and test binding, candidate validation, a clean patched evaluation, review, deterministic verdict, and a readable evidence report with the exact patch artifact. Configure the runner for the approved fixture only.

**Acceptance criteria**  
The real model produces a candidate from fixture context. The issue-specific check fails on the baseline for the expected reason and passes on the candidate. Required regressions pass. The independent verifier computes `VERIFIED` from bound evidence. The report identifies the base SHA, attempt, image and check configuration, and downloadable diff bytes. The sandbox is cleaned up.

**Required automated tests**  
Run AT-04 in deterministic and real-provider configurations, the core evidence mismatch and verdict checks from AT-05 and AT-06, and real sandbox isolation and cleanup checks from AT-15.

**Exit condition**  
A repeatable development invocation has produced and recorded at least one real model-driven, independently verified repair. Preserve its safe evidence as the reference journey for subsequent milestones.

## Milestone 3 — GitHub intake and execution authorization

**Objectives**  
Expose public issue discovery and a separate, explicit server-authorized start.

**Dependencies**  
Milestone 2 and its pinned fixture and policy.

**Deliverables**  
GitHub URL and repository identity validation, the preflight/confirmation endpoints, hosted allowlist policy, local operator authorization, provider/retention preview, and an atomic durable authorization and initial job record.

**Acceptance criteria**  
Preflight resolves public metadata without repair side effects. A valid confirmation enqueues one repair with the approved SHA always pinned. Expired, changed, unauthorized, or denied previews cannot enqueue. The operator can authorize a supported local workload.

**Required automated tests**  
Run AT-01, AT-02, AT-03, and URL, identity, visibility and policy unit cases.

**Exit condition**  
Both modes authorize only their intended workloads and the authorized SHA and policy survive reload.

## Milestone 4 — Persistent sessions, worker lifecycle and recovery

**Objectives**  
Make authorized sessions resumable and safe across concurrent actions, worker loss, cancellation, and client disconnection.

**Dependencies**  
Milestone 3 and the proven core evaluation.

**Deliverables**  
PostgreSQL lifecycle migrations, worker claim and heartbeat protocol, durable leases and generation fencing, checked checkpoints, bounded recovery, cancellation and cleanup reconciliation, atomic events and snapshots, and SSE replay.

**Acceptance criteria**  
The worker resumes from a safe checkpoint under a fresh generation only after cleanup proof. A stale worker cannot add evidence or change state. Cancelling an active test terminates its process tree and removes runtime resources before terminal publication. A reconnecting client recovers all committed events in order.

**Required automated tests**  
Run AT-08 through AT-12 against the relevant database and worker boundaries, plus session deadline and budget checks from AT-15.

**Exit condition**  
The persisted session handles lease expiry, cancellation races, database rollback, and stream reconnection without stale evidence, orphaned active work, or misleading status.

## Milestone 5 — Verification provenance and security hardening

**Objectives**  
Enforce the full provenance model, mode policy, data flow, and retained-evidence guarantees through all service boundaries.

**Dependencies**  
Milestone 4 and the verification logic already exercised by Milestone 2.

**Deliverables**  
Durable evidence schema and integrity constraints, immutable attempt/test/verification records, exact diff publication, provenance validation, provider and browser egress controls, redaction, quotas, and retention/purge verification. Update the documented threat model.

**Acceptance criteria**  
A reported verdict can be traced to exactly one attempt and its approved configuration or to a typed no-candidate conclusion. Substituted or stale evidence cannot influence the verdict. Authorized readers see bounded sanitized evidence with correct availability. The final fixture still reaches `VERIFIED` through the durable workflow.

**Required automated tests**  
Run full AT-05 through AT-07, AT-13 and AT-15, migration tests from an empty database, and regression checks from AT-04 and AT-08.

**Exit condition**  
Provenance, data flow, isolation, and retention acceptance tests pass with no unresolved evidence-integrity or hosted-policy blocker.

## Milestone 6 — Frontend integration and user experience

**Objectives**  
Make authorization, investigation, lifecycle, comparison, and patch retrieval usable in the browser.

**Dependencies**  
Milestone 5 and the stable API, SSE, evidence, and access contracts.

**Deliverables**  
Accessible preflight and confirmation, session workspace and replay, investigation/reproduction views, attempt diff and evidence report, cancellation/retry, and bounded artifact download. Implement explicit error, empty, loading, and expiry behavior.

**Acceptance criteria**  
A developer can follow the supported journey without reading service logs. The interface shows lifecycle and verdict independently, preserves the exact diff download, and reconciles after refresh or disconnection. It accurately explains ineligibility and incomplete cleanup.

**Required automated tests**  
Run AT-14, browser-level replay and cancellation checks from AT-10 and AT-12, frontend lint/type-check, accessibility smoke, and download-byte verification from AT-07.

**Exit condition**  
The complete hosted-equivalent browser journey passes across normal, disconnected, blocked, and cancelled scenarios.

## Milestone 7 — Deployment, judging readiness and submission preparation

**Objectives**  
Provide the real working project, reliable judge access, and auditable submission materials.

**Dependencies**  
Milestone 6 and the requirements and fixed constraints in Section 1.

**Deliverables**  
Hosted allowlist deployment, testing instructions and private credentials if needed, operational coverage and funding for the judging period, public source repository and license, actual Kiro usage evidence, public YouTube demo, and Devpost materials. Document the clean local setup and disclosure for reused work.

**Acceptance criteria**  
A judge can use the deployed workload without their own paid account, model key, or infrastructure. The complete model-driven fixture is observed in the deployed service. The demo and write-up match the running product and actual Kiro usage. Judge access remains available through the period in Section 1.

**Required automated tests**  
Run all release gates, the live-provider AT-04 path on the deployed stack, AT-14, AT-16, and automated deployment health and access probes.

**Exit condition**  
A clean environment and the judge account reproduce the supported journey. Submission materials and access instructions are complete, health checks are in place, and the entry meets Section 1.

---

# 16. Demo design and judging narrative

## 16.1 Demonstration

Use a curated public issue that produces a reliable demo. Show the issue and pinned SHA, read-only preflight and confirmation, the suspect symbol and supporting evidence, the baseline failure, the real model-generated diff, and the same check passing with the required regressions. End on the evidence report and patch download. Show genuine results, and disclose any prebuilt dependencies or editing used for presentation. Measure the deployed flow before recording. Follow the video and judge-access requirements in Section 1.

## 16.2 Judging alignment

- **Potential impact.** Show where the evidence workflow reduces maintainers' manual investigation and review work.
- **Technological implementation.** Show the concrete development contributions Kiro made, using Section 13's build evidence.
- **Design.** Make the three user decisions easy to follow: preview the scope, authorize execution, and inspect the evidence.
- **Innovation.** Demonstrate the combination of model-generated repair, source-aware investigation, isolation, and independently observed test evidence.
- **Presentation.** Tell the story through one working repair and one intelligible success or failure result.

---

# 17. Definition of done

- [ ] A supported public GitHub issue can be previewed without starting repair. An explicit eligible confirmation enqueues exactly one authorized session.
- [ ] Hosted allowlist and local self-hosted policies are enforced independently of browser and model content.
- [ ] One real model-driven Python repair reaches `VERIFIED` using the pinned base and exact attempt evidence. The UI and downloadable bytes agree with the recorded artifact.
- [ ] Sessions, worker jobs and leases, atomic events, SSE replay, immutable verdicts, and artifacts survive reload and the specified recovery cases.
- [ ] Cancellation, deadlines, and recovery enforce runtime cleanup and generation fencing.
- [ ] The sandbox, data flow, artifact privacy, redaction and retention controls satisfy Section 9.
- [ ] Acceptance tests and release gates in Section 14 pass. Local setup and the deployed judge path work.
- [ ] The public GitHub source has the visible license, notices, setup instructions, and tracked `.kiro/` with truthful build evidence.
- [ ] The submission follows Section 1, including the functional URL, video, Frankenstein category, Kiro write-up, and continued free judge access.

---

# 18. Final build instruction

Keep the product focused on a public issue, explicit repair authorization, evidence-backed repository investigation, reproducible baseline, model-generated candidate, isolated independent evaluation, and an inspectable repair report. Deliver the exact patch as a download when policy permits it. Optional GitHub writes remain a separate human decision. Complete the first working evidence-backed repair in Milestone 2 and keep it working as later milestones add the durable API, user experience, and hosted deployment.

---

# Appendix A. Change summary

| Section | Revision |
|---|---|
| Document header and §0 | Centralized external deadlines in Section 1. Made the first verified repair and the authority, evidence, and Kiro rules explicit. |
| §1 | Recorded fixed hackathon constraints, retained Frankenstein, and added continued free judge access and private testing instructions. |
| §2 | Split issue lookup, execution authorization, and optional GitHub write approval. Distinguished lifecycle status from verdict. |
| §3 | Preserved the reference analysis and links. Aligned the borrowed execution, observation, and adapter ideas with the approved command, retention, and dependency order. |
| §4 | Defined hosted allowlist and local self-hosted modes and the Python-first scope. |
| §5 | Updated the architecture and flow diagram for separate authorization, controlled model data flow, durable orchestration, and worker ownership. |
| §6 | Updated the example layout for the worker/evidence modules and actual Kiro configuration. |
| §7 | Updated role contracts for typed candidate and no-candidate results, admitted reproduction, and executor-owned evidence. |
| §8 | Defined immutable patch attempts, exact evidence binding, protected tests and environments, and the complete ordered verdict table. |
| §9 | Specified runtime and command policy, allowed data flows, identity and redaction, retention, and cleanup. |
| §10 | Updated the ER diagram, worker leases and recovery, operational state machine, transactional event design, and preflight/authorization and SSE contracts. |
| §11 | Updated the UI for explicit confirmation, independent statuses, recovery, evidence lineage, download, and expiry. |
| §12 | Aligned hosted and local deployment, sandbox digest configuration, and judging availability. |
| §13 | Tied Kiro evidence to real work and the installed version. Made hooks, custom agents, and MCP optional. |
| §14 | Added acceptance coverage for mismatched evidence, stale workers, worker loss, cancellation, replay, data controls, and judge access. |
| §15 | Replaced the dated sequence with seven dependency-gated milestones. Moved the real verified Python repair to Milestone 2. |
| §16 | Updated the demo story to show authorization and proof, and aligned the technical criterion with actual Kiro use. |
| §§17–18 | Aligned release checks and the final build direction with authorization, evidence, lifecycle, and judging requirements. |
