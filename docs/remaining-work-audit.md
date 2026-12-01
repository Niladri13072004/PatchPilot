# PatchPilot implementation audit

This baseline records the working source and checks before changes for the bundled-fixture acceptance gate. The root is a development directory without Git metadata. The separate sanitized release checkout has public `main` at `38777ba43341b55cb4e1a90652cbfbd8aa27199a`. Root branch and uncommitted-file status are unavailable. The canonical specification already uses dependency-based milestones and has no suggested calendar. The official Kiroween dates remain in its Hackathon Requirements section. [Official rules](https://kiroween.devpost.com/rules)

## Running architecture

```mermaid
flowchart LR
    Browser[Next.js workspace and session history] -->|same-origin API and SSE| API[FastAPI preflight, authorization and evidence]
    API -->|read-only issue and commit lookup| GitHub[GitHub API]
    API -->|transactional writes and snapshot reads| DB[(PostgreSQL sessions, lease, events and evidence)]
    Worker[Trusted Python worker] -->|claim, heartbeat, publish and cleanup fencing| DB
    Worker -->|pinned bundled fixture and AST target| Fixture[Tracked carton arithmetic fixture]
    Worker -->|bounded configured request| Model[OpenRouter]
    Worker -->|private local Docker control via SSH| Sandbox[Disposable Linux test containers]
```

The baseline uses Next.js 16.4.6, React 19, Python 3.13.9, FastAPI 0.137.1, SQLAlchemy 2.0.43, Alembic 1.18.4 and PostgreSQL 17.10. `studio/app/page.tsx`, `patchpilot.api:app`, `python -m patchpilot.worker`, `python -m patchpilot` and `compose.yaml` are the runtime entry points. Alembic head at audit start is `0005_repair_targets`. The active local API reports `LOCAL_SELF_HOSTED` with fixture and history enabled. Its history contains the previously completed bundled session `34fce852-2e6a-417d-8aa2-618d303c4408`.

Configuration names inspected without printing secret values are `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, `PATCHPILOT_SANDBOX_IMAGE`, `PATCHPILOT_MODE`, `PATCHPILOT_APPROVED_FIXTURE`, `DATABASE_URL`, `POSTGRES_PASSWORD`, `PATCHPILOT_LOCAL_FIXTURE`, `PATCHPILOT_DOCKER_SSH_CONFIG`, `PATCHPILOT_API_ORIGIN`, `PATCHPILOT_JUDGE_CODE` and `PATCHPILOT_VISITOR_SIGNING_KEY`. The existing `.kiro` spec and steering use Markdown. Installed Kiro CLI reports `3.8.0`. The development log records the earlier focused PostgreSQL concurrency test design and its use in a passing run.

## Capabilities

| Capability | Existing module/route/UI | Evidence inspected | Status | Gap / action |
|---|---|---|---|---|
| GitHub URL parsing and issue preview | `github.py`, `POST /api/v1/issue-preflights` | Parsing, API stub and browser tests | VERIFIED_IMPLEMENTED | Reuse current preflight boundary. |
| Repository metadata and commit resolution | `GitHubClient.resolve` | Ref validation and moved-ref test | VERIFIED_IMPLEMENTED | Retain repository and pinned SHA checks. |
| Hosted allowlist | `PreviewPolicy`, `confirm`, `run_job` | Denied and moved-ref cases, policy recheck | PARTIALLY_IMPLEMENTED | No configured public fixture with independently demonstrated hosted execution. |
| Repair creation and reload | `IntakeStore.enqueue`, `/api/v1/repairs` | Atomic create, replay and PostgreSQL race tests | VERIFIED_IMPLEMENTED | Preserve confirmation and idempotency. |
| Active selection and history | Workspace and `WorkerStore.history` | Five browser tests and scoped backend reads | VERIFIED_IMPLEMENTED | Browser back/forward still needs dedicated coverage. |
| Worker claim and authentication | `WorkerStore.claim`, DB advisory lock | PostgreSQL integration tests | VERIFIED_IMPLEMENTED | Authentication is private database access for the trusted worker. |
| Lease, heartbeat and recovery | `worker_store.py`, `worker.py` | Lease expiry, fencing, replay and cancellation tests | PARTIALLY_IMPLEMENTED | Physical cleanup recheck blocked during baseline. |
| Sandbox isolation and physical cleanup | `DockerSandbox` | Docker adapter tests; initial private Linux runner unreachable | BLOCKED | Restore runner and retest actual limits and lifecycle. |
| Repository checkout at base SHA | `fixture_git.load_revision` | Git bundle and commit test | PARTIALLY_IMPLEMENTED | Host materializes the built-in Git object; worker test containers received file text. No general GitHub checkout. |
| Python scanner and index | `fixture.target_symbol` | Built-in AST lookup and real symbol range | PARTIALLY_IMPLEMENTED | No general bounded scanner or persisted index. |
| Repository map and retrieval | `repair.evaluate_repair` | Model receives one approved module and symbol | PARTIALLY_IMPLEMENTED | No repository-wide map or ranking. |
| Issue analysis and localization | Fixture issue text plus AST symbol | Bounded model input and rendered evidence | PARTIALLY_IMPLEMENTED | No independent structured analyst output or general ranking. |
| Baseline reproduction | `DockerSandbox.check`, `evaluate_repair` | Frozen arithmetic input and persisted historical expected failure | PARTIALLY_IMPLEMENTED | Prove a fresh baseline from clean pinned Git checkout. |
| Live model and schema | `openrouter.propose` | Real HTTPS adapter, structured schema, prior provider evidence | PARTIALLY_IMPLEMENTED | Rerun live through the durable route. Provider failures have one generic public reason. |
| Candidate validation and application | `fixture.validate_candidate` | Bounded, fixture-only path and AST policy tests | PARTIALLY_IMPLEMENTED | Diff is applied in controller memory. Require isolated Git application, whitespace check and a recorded actual diff. |
| Immutable attempt identity | `patch_attempts`, `record_attempt` | Lease composite key, candidate hash and mismatch tests | PARTIALLY_IMPLEMENTED | Persist candidate bytes before application and add test-run identities. |
| Post-patch and regression checks | `evaluate_repair`, `Sandbox.check` | Frozen commands, check binding and regression-failure test | PARTIALLY_IMPLEMENTED | Tests must load code from the Git-applied checkout. |
| Deterministic verification | `verdict`, `validate_evaluation`, `WorkerStore.finish` | Exact-attempt, image and result consistency checks | PARTIALLY_IMPLEMENTED | Admission lacks Git application evidence and immutable test-run IDs. |
| Patch downloads and evidence | `WorkerStore.diff`, `/tests`, `/diff`, `/artifacts/{id}` | Scoped queries, wrong-target rejection and byte-hash checks | PARTIALLY_IMPLEMENTED | Publish immutable verification identity and run evidence alongside the exact artifact. |
| SSE, cancellation and retry | `/events`, `WorkerStore`, workspace | Replay, invalid cursor, atomic rollback and stale lease tests | PARTIALLY_IMPLEMENTED | Reconfirm physical cleanup and add active-stream browser disconnect coverage. |
| Refresh, selection and navigation | `studio/app/page.tsx` | Browser refresh, issue switch and explicit history tests | PARTIALLY_IMPLEMENTED | Browser history navigation needs a regression test. |
| Empty, unsupported and error states | Workspace and API policy | Browser and API denial tests | PARTIALLY_IMPLEMENTED | Provider unavailable needs a useful explicit reason. |
| Kiro | `.kiro/specs`, `.kiro/steering`, development log | Installed CLI and previous real test-design evidence | VERIFIED_IMPLEMENTED | Keep evidence tied to actual work and installed version. |
| Deployment and judging access | Compose and local judge gate | Prior clean Linux Compose smoke, source release and current local API | PARTIALLY_IMPLEMENTED | Public app, funded runner and judge smoke remain open. |

## Baseline validation

| Command | Result |
|---|---|
| `PATCHPILOT_TEST_REAL_RUNTIME=1 python -B .patchpilot/start_local.py --tests` (PowerShell environment equivalent) | 35 backend tests ran. The physical cancellation and worker-loss test errored in its two cases because the private Docker engine was unreachable. PostgreSQL tests and other backend cases passed. |
| `npm run test:browser` from `studio` with Chrome | All 5 passed. |
| `npm run lint`, `npm run typecheck`, `npm run build` from `studio` | All passed. |
| `python -m alembic upgrade head` using the local helper | Existing local PostgreSQL database reached the audit head. An empty-schema rerun is part of the follow-up validation. |

## Priority and dependencies

The highest-priority gap is the inability to prove that the sandbox applied the exact live-model diff to a clean checkout of the pinned base and used the result for every credited test. The prior stored `VERIFIED` session is historical evidence for the prior pipeline. The new gate requires fresh Git application proof, original diff bytes, comparable checks and test-run identities, and a new API-to-worker live run.

```mermaid
flowchart LR
    A[Audit and restore the private Docker runner] --> B[Bundled Git-applied repair and fresh live provider run]
    B --> C[Remaining provenance, lifecycle and replay coverage]
    C --> D[One separately approved public Python fixture]
    D --> E[Repository intelligence and UX readiness]
    E --> F[Hosted judge smoke and submission readiness]
```

The bundled gate needs changes in `fixture_git.py`, `sandbox.py`, `repair.py`, `worker_store.py`, the sandbox setup and the targeted fixture/lifecycle tests. Preserve read-only issue preflight, exact target scoping, private worker control, lease fencing, run cleanup, historical sessions, separate verification and operational statuses, and the existing UI layout. Keep the GitHub execution allowlist unchanged during this gate.
