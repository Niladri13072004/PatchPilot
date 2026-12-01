# Implementation status

## Repository preparation work in progress

The repair worker now prepares GitHub-backed authorized targets under its lease, verifies the current repository ID and pinned commit, and passes the verified snapshot to the next stage while holding its workspace lock. Workspace preparation records are tied to the job generation and attempt; the fixture repair uses the same attempt identity. Cancellation and lost leases leave interrupted downloads to generation recovery. General repository repair remains unsupported and existing admission policy is unchanged. The worker integration has been exercised with deterministic GitHub responses; a live authorized GitHub job and physical Docker fixture replay have not yet been verified.

`patchpilot.github.GitHubClient.resolve_repository` resolves public GitHub repository metadata and an immutable commit. `patchpilot.workspace.WorkspaceManager` retrieves a size-limited GitHub archive and verifies its files against the commit's Git tree. `PATCHPILOT_WORKSPACE_ROOT` selects an absolute storage directory on the controller host. The default is the user's `.patchpilot/workspaces` directory. Orphan discovery outside recorded database workspaces is available as a helper but is not integrated into worker startup.

The local Docker engine runs inside `.patchpilot/vm/fedora-pristine.qcow2` on the C: drive. Changing the workspace root does not move the VM disk or Docker's images and containers. A live preparation of `octocat/Hello-World` succeeded and was cleaned up. The requested `totec448-spec/chat-on-steroids` resolved to a commit but exceeded the default 100 MiB source-size or file-count limits. The new five controlled workspace tests passed. The current Docker runtime was unavailable during the fixture replay and two physical lifecycle test cases, so those checks need to be rerun after runtime recovery.

`PATCHPILOT_VM_STORAGE_ROOT` is supported by `scripts/start_fixture_vm.py` for an existing VM disk. No disk has been moved. The copy, boot and inventory checks in [storage management](storage-management.md) remain unverified on another drive.

After adding migration `0007_workspaces`, the PostgreSQL-backed backend suite passed with the physical Docker lifecycle test skipped because the VM was unavailable. Workspace tests and the worker's lease-expiry, lock, stale-result, target-authorization, cleanup-failure and recovery tests passed. The standalone orphan discovery helper reports untracked workspace directories without deleting them. A live interrupted repository download still needs validation.

The [remaining-work audit](remaining-work-audit.md) records the pre-change baseline and open dependencies. The [demo runbook](demo-runbook.md) defines the current live bundled-fixture acceptance and independent replay. The [security model](security-model.md) describes the fixture's data flows and execution boundary.

## Foundation

The checkout contains a Python development runner, a content-pinned fixture, local setup instructions, and Kiro spec and steering files. Kiro CLI 3.8.0 was run following the operator's sign-in. See the [Kiro development log](kiro-development-log.md).

On this Windows host, a workspace-local QEMU Fedora CoreOS VM provides the Linux Docker engine. It uses a private loopback SSH connection, with the provider key kept on the controller. PostgreSQL 17.10 runs on loopback and the Alembic migrations have been applied locally. The README documents a portable setup for a standard Linux Docker engine.

## Python repair slice

The OpenRouter-backed CLI reached `VERIFIED` for attempt `e23149691ea448d59cd9658cf389399b`. The baseline counted one carton for seven items at capacity six. The same check returned two after the patch, and both regressions passed. The selected diff bytes matched the attempt hash. The output is retained in the ignored local run directory.

The tests cover patch scope, proof binding, consistency of test labels with observed output and exit codes, failure of a required check, provider credential preflight, and exact report and patch output. The Docker adapter tests compile the exact script sent to the container and check the requested isolation options and cleanup after a test timeout. They use a simulated Docker CLI and do not confer a verification verdict on the live candidate.

The local runner reads the fixture from Git commit `15bb1b37c8ce88ddbc9b5e016ff4c79736528227` and supports exporting it as a Git bundle. Historical local repair records predate the Git-application manifest. A public fixture issue and hosted demo remain open.

## GitHub intake

Preflight validates the issue URL, reads public metadata, resolves the exact commit, and compares it with the configured fixture policy. A live lookup resolved [python/cpython issue 156233](https://github.com/python/cpython/issues/156233) to a commit on `main`. Preflight creates no repair job and calls neither the model nor the sandbox.

With PostgreSQL configured, confirmed authorization stores the preview, rechecks the GitHub ref and fixture/provider policy, and creates the authorization, session, job, and first event atomically. Session snapshots reload from the database. Expired previews, moved refs, reused requests, and quota exhaustion have distinct outcomes. The guided local journey uses a separate, explicitly enabled preflight for the bundled carton fixture. The approved public fixture issue is still required for the hosted journey.

The initial migration applied to an empty PostgreSQL 17.10 database. A configured API smoke test used synthetic GitHub metadata to preview, authorize, queue, and reload a session against that migrated schema. All 27 tests passed, including a PostgreSQL race test where two simultaneous identical requests received the same session and produced one job. Forced initial-event failure rolled back the entire authorization transaction. The Git bundle reference matches the approved commit, and the local workflow YAML, Bash, and embedded Python passed syntax checks.

## Worker lifecycle and verification

The worker claims one generation per job lease. It records heartbeat expiry, fences stale mutations, and reconciles generation-scoped containers before recovery or terminal cancellation. The API publishes session transitions with their events in the same transaction and replays events after the client's cursor. PostgreSQL integrations exercise stale-lease writes, recovery, cancellation state, atomic rollback, and event ordering.

The candidate record is inserted before patched checks run. The store independently recomputes the verdict from the exact candidate, the approved fixture and image, and worker-bound results. Downloads validate the stored bytes against the recorded SHA-256. Patch bytes expire after seven days, and finalized session records expire after 30 days.

All 34 backend tests passed against local PostgreSQL and Linux Docker. The physical lifecycle test exercised cancellation and simulated worker loss with live scoped containers, then checked that the job advanced only after resource removal. The suite also verified stale writes, exact duplicate completion, expiry and purge, and the Kiro-designed PostgreSQL lock race.

## Browser and release

The Next.js workspace supports public issue preflight, bundled fixture confirmation, session reload and replay, cancellation, retry, test evidence, and exact diff download. Lint, TypeScript, and the production build passed. The production npm advisory audit returned zero findings. The browser verified the example public issue resolves to a commit and stays outside execution eligibility. It also authorized and observed the real bundled repair `34fce852-2e6a-417d-8aa2-618d303c4408`, which completed with `VERIFIED`. The session persisted after reload, the event stream replayed IDs 4 through 7 after reconnecting from 3, and the browser download matched SHA-256 `fff3e429c15b9a29201f10ee11f7a091c8820b0b929683863d4f05eecda2a9b0`. The verified session was opened in the default browser.

The hosted judge gate is implemented locally. Public source before the current acceptance work was published at commit `38777ba43341b55cb4e1a90652cbfbd8aa27199a`. Deployment, an approved public fixture issue, the YouTube demo, and the Devpost submission remain open. The [submission checklist](submission-readiness.md) records the release requirements.

A fresh Linux Compose project initialized PostgreSQL 17.12 and ran the migrations from an empty database. PostgreSQL, FastAPI, the worker, and Next.js all passed their health checks. The worker needed a container-scoped SELinux exception to reach its dedicated runtime socket on Fedora CoreOS.

## Current bundled-fixture acceptance work

The bundled flow now stages the original model patch bytes under the worker lease before applying them. Each check starts from a Git checkout of the pinned commit. The patched checks run Git application and whitespace validation inside the offline container and bind their observed normalized diff to the attempt. The controller validates the exact candidate, unique run IDs, expected stages, source hashes, selected runtime, and bounded output before publishing the verification manifest. Historical session and artifact reads remain available under their original target identity.

The final backend suite passed all 38 tests with PostgreSQL and the real Linux Docker runtime. It exercised active-container cancellation and worker loss, staging and stale-result fencing, artifact scoping and integrity, transaction rollback and SSE replay. The latest Chrome suite passed all six tests, including preflight startup readiness, issue switching, refresh, backward and forward navigation, and manifest/download scoping. Frontend lint, type checking and the production build passed. An empty PostgreSQL schema migrated through `0006_candidate_staging`. The first migration smoke exposed that `0004_attempts` was using the live model to create a historical table. Its explicit initial table definition now allows both a clean schema and an existing deployment to migrate.

### Live acceptance evidence

`python -B -m scripts.accept_bundled_repair --authorize-openrouter` ran successfully through the normal API, PostgreSQL job queue, and worker. It separately replayed all four checks using the exact downloaded bytes in fresh offline containers. Two earlier attempts terminated without a verdict during Linux runtime recovery. The successful session used the hardware-accelerated private runtime and a bounded local Git bundle checkout.

| Evidence | Recorded value |
|---|---|
| Target | `bundled/cartons` issue `#1`, ref `bundled` |
| Session | `6aa82e7c-c601-4567-bd53-4a4502bbb428` |
| Provider / routed model | OpenRouter / `deepseek/deepseek-v4.1-flash-1017` |
| Provider response ID | `gen-1796113828-khZUVF30I1cnhi2rq2N6` |
| Pinned base commit | `15bb1b37c8ce88ddbc9b5e016ff4c79736528227` |
| Patch attempt | `3620cd99310a43829c52592c6b12d416` |
| Verification record | `b7208e8e-85a0-4a5f-80cb-4a3bc48647da` |
| Exact downloaded SHA-256 | `fff3e429c15b9a29201f10ee11f7a091c8820b0b929683863d4f05eecda2a9b0` |
| Git-applied diff SHA-256 | `3f6007961063fdf366534ddfe0fc6a027b9bbf7e21da24fc02a0e1df2d050b94` |
| Reproducer SHA-256 | `10ca073b77534c003d2af99bdd56432a81c810d0b124458e50d31cea486d945c` |
| Regression profile SHA-256 | `62ec13a70ee500ee91f7b3beca285613794278506cb75e718e7198dfa0984979` |
| Sandbox image ID | `sha256:eba27e644822c420654781b797d89525c6e6d5531a85752de45a8c0764385d12` |
| Published status / verdict | `COMPLETED` / `VERIFIED` |

| Check | Run ID | Exit | Observed |
|---|---|---:|---:|
| Baseline partial carton | `eaa13930f97542d8a7b0210273e468b4` | 1 | 1 |
| Patched partial carton | `d6f120ae9c934661a77fab9f9eed0544` | 0 | 2 |
| Exact multiple regression | `24e29f7eba5b4f8e9740a5a5ee113c6c` | 0 | 2 |
| Empty order regression | `9d4b9b6aa3df4a61b92dd6c0875e9cb2` | 0 | 0 |

The ignored `.patchpilot/api-acceptance/6aa82e7c-c601-4567-bd53-4a4502bbb428/` directory holds the exact downloaded patch and API snapshot. The headed production browser showed this session as `COMPLETED` and `VERIFIED`, with its scoped patch download. The live API replayed events `4` through `7` after `Last-Event-ID: 3`. This closes the local bundled-fixture acceptance gate. The broader evidence and lifecycle gate still includes persisted run-level relationships across interrupted attempts, full cleanup failure handling coverage, and a deployed active-stream reconnect test. A separately approved public Python target and public judging deployment remain open. The TypeScript issue continues to be preview-only.
