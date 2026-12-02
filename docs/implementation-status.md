# Implementation status

## Review-only patch generation for Issue 2364

The local API now queues versioned proposals from completed, matching reproduction and AST localization evidence. Each version requires consent to the current model and data policy. The reproduction worker retrieves the public issue and verifies its description digest, checks source excerpts against the pinned AST hashes, and sends the relevant symbols, source context, case results and any available rejected diff to OpenRouter. It compiles the model's exact whole-line replacements into a unified diff in memory. Scope checks reject stale or ambiguous source lines, unapproved paths, broad edits and unmatched evidence.

The retained proposal records the exact byte SHA-256, issue and revision binding, session, reproduction generation, evidence hashes, affected lines, provider response ID and root-cause explanation. Download verifies the stored hash. Rejection preserves the bytes for the normal retention window. Regeneration creates a new version, up to three per session, and refuses duplicate patch bytes. An expired worker token cannot commit a result. Proposals are labeled `UNVERIFIED` and are kept separate from the carton fixture verification pipeline.

The live acceptance reused the independently validated Linux AST and six-case reproduction for the pinned GitHub commit, rechecked the actual source blob from GitHub, and created a new authorized session in a disposable SQLite database. OpenRouter returned proposal 1 for session `58f466fb-f5c4-4fd7-a0e1-961c0bf9ed5b`, generation 1, through model `openai/gpt-6.2-sol` with response ID `gen-1796239645-D3F74kKAobSI57K12pKs`. It proposed requiring a fresh affirmative Bridge status before automatic Retry in `extension/content.js`. The API download was byte-identical to SHA-256 `4ef638670929f4120665f1397677327ce15242480bb62801fb50b32c66e33d41`. A read-only `git apply --check` passed against the exact pinned file for the retained diff and for the same model edits replayed through the final renderer. The source hash stayed unchanged. A second live attempt after the renderer change recorded `MODEL_QUOTA_UNAVAILABLE` from OpenRouter. Its session contains no diff.

The focused tests cover exact download bytes, blocked source substitution and stale edits, version lineage, rejection, idempotent queueing, scoped API access, expired worker writes and a synthetic two-file diff. The full local SQLite suite ran 135 tests with 120 passing and 15 skips. Migration `0010_patch_proposals` applied to a new PostgreSQL 17.10 cluster, where 123 of 135 tests passed with 12 skips. Platform and physical Docker checks account for the remaining PostgreSQL skips. The live authorization covers one JavaScript file. The renderer supports up to three evidence-scoped existing files, with one contiguous replacement per file. Multi-file generation has synthetic coverage only. Patch proposal review is API-only, and model reasoning remains a hypothesis pending independent execution validation. The retained proposal flags a possible later failed refresh that could leave still-fresh cached state outside the localized function.

## AST v1 Linux acceptance

Commit `f32503c9a13f67c09d30d142db960757f92ef88c` was published to the dedicated `ci/ast-v1` branch. Validation fixes corrected quoting in the PostgreSQL container health check, rejected Linux parser budgets below its current address space, included the missing preflight test dependency, and normalized analysis timestamps across the two session API responses.

[Actions run 46939132510](https://github.com/Niladri13072004/PatchPilot/actions/runs/46939132510) passed on Ubuntu 24.04.5, ext4, and Python 3.12.3. The filesystem, AST, and inventory command ran 27 tests with 25 passed and two Windows-only skips. The SQLite lifecycle command passed all 15 tests. Alembic upgraded the disposable PostgreSQL 17 database to head, and PostgreSQL ran 39 targeted tests with 38 passed and one physical Docker runtime skip. Coverage included symlink and hard-link rejection, actual concurrent directory replacement, directory-entry bounds, workspace root confinement, parser time and memory limits, lease expiry, cancellation, and stale-generation rejection.

Live session `11156a63-e4be-49dd-9522-101a96929111`, lease generation 1, parsed 2,510 symbols from `extension/content.js` at `7b1bfad61cb6c8a7ca173fc4af1ce9be221530ec`. The worker persisted a `COMPLETED` AST report with Git blob `2e39222638dedaa144c40c9c0badef7ec780dee5` and source SHA-256 `b4df4212a6fbca2684da163ba9a29cd76be281c0e3b8d56c591784d6b6fe5aa6`. The analysis route and the session snapshot returned the same report and rejected a mismatched target ID. The worker validated the prior independent six-scenario execution against the same source hash and stored `REPRODUCED`. This verifies the authorized pinned-file profile on Linux. Full-repository acceptance and native Windows workspace analysis remain outside this profile.

Daybreak setup reported `access: denied` and `isEligibleWorkspace: false`. No Daybreak scan or results were available. The Linux and PostgreSQL evidence came from the dedicated disposable GitHub runner.

## Evidence-based defect localization for Issue 2364

The authorized reproduction worker reads the persisted AST, verifies the independent reproduction artifact, and retrieves the public issue description. The terminal transaction stores the localization report with the reproduction evidence under the same session and lease generation. It checks that the parsed source, verified workspace, and reproduction share the approved Git blob and source SHA-256. Missing, mismatched, partial, or inconclusive evidence yields an explicit insufficient-evidence reason. The report is available as `analysis.result.defect_localization` in both session API responses. It retains the issue-description digest and derives ranking terms from prose.

The ranker uses direct boolean guards and later member calls in the same statement block. It reports exact source lines, related declarations, any resolved relative modules in the analyzed file, confidence, and observed cases. This is a bounded static heuristic. It does not resolve dynamic calls, infer runtime reachability or prove a root cause. The Issue 2364 authorization still covers the single pinned file.

[Actions run 46947815514](https://github.com/Niladri13072004/PatchPilot/actions/runs/46947815514) passed at `054a82f8e045473dabbcbc15cf295b00d439b941`. Session `5d76d2de-3392-496c-bcaa-243dc0d3fc13` saved a `RANKED` report. The top candidate was `appAllowsHistoryRetry` at `extension/content.js:13083` with medium confidence. The report linked the guard in `recoverConversationLoad` at line 13188 to `retry.click()` at line 13193, and cited the freshness calculation at line 13088 and conditional return at line 13095. Its three failing cases each clicked once when zero clicks were expected. All three controls matched. The source hash matched the artifact from [independent six-case reproduction run 46906548141](https://github.com/Niladri13072004/PatchPilot/actions/runs/46906548141).

Final results on the GitHub runner were 25 passed and two Windows-only skips for filesystem, AST, and inventory. All 16 SQLite tests passed. The disposable PostgreSQL run migrated to head and passed 39 tests with one isolated Docker runtime skip. The full local Windows and SQLite backend discovery ran 132 tests with 117 passed and 15 platform or infrastructure skips. The existing VM, database, and Docker storage were outside these runs.

The successful Ubuntu job recorded its environment and ran these commands with the database variables set only for its disposable PostgreSQL service.

```sh
PYTHONPATH=tests .venv/bin/python -B -m unittest test_secure_workspace test_ast_engine test_repository_inventory -v
PYTHONPATH=tests .venv/bin/python -B -m unittest test_analysis_store test_issue_2364_ci -v
DATABASE_URL="$PATCHPILOT_TEST_DATABASE_URL" .venv/bin/python -B -m alembic upgrade head
PYTHONPATH=tests .venv/bin/python -B -m unittest test_analysis_store test_issue_2364_ci test_repair_intake test_worker_lifecycle -v
PYTHONPATH=. .venv/bin/python -B scripts/accept_ast_2364.py
```

## Historical local VM diagnosis and repository intelligence notes

Linux validation remains blocked: the existing QEMU process and forwarded port are present, but SSH resets before the server banner. The host has reported low free physical memory during checks; causation is unproven. QEMU's prior serial log does not establish whether the guest, SSH daemon, networking, Docker, or WHPX is responsible. Shared-read QCOW2 metadata is not an integrity check. `python -m scripts.check_fixture_vm` reports bounded read-only host, disk, SSH and Docker diagnostics; `python -m scripts.run_ast_linux_security` uses two bounded health attempts and a timed isolated test container, and refuses to run when the runtime is unavailable. These checks do not automatically restart or repair the VM, and do not establish a permanent fix. Expanded final Linux security tests remain unverified. AST v1 remains incomplete.

Follow-up diagnosis observed QEMU PID 30576 with unchanged process read/write counters over five seconds, continued CPU accounting, and SSH resetting before the banner. Three short host samples showed approximately 923–982 MiB available memory and 825–918 pages input per second; QEMU's sampled working set was approximately 11–13 MiB, with approximately 2.4 GiB page-file usage. These observations justify investigating paging but do not establish causation or guest health. The active QEMU command has no monitor and its serial output is a file, so it provides no guest management input. The disk metadata's clear corruption flag is not an integrity verification. No restart or storage operation was performed in this diagnostic pass.

An experimental bounded QMP protocol client was tested against a disposable paused QEMU with no disk attached; it is not integrated with the existing launcher and cannot control the currently running VM. The current VM has no QMP endpoint. Enabling one requires a future controlled restart; an unclean stop risks guest filesystem and Docker data. No safe non-SSH control channel has been verified for the running instance, the root cause is still unknown, and automatic recovery remains unimplemented. Do not claim the observability or recovery milestone is complete.

A further QMP check used a separate paused QEMU process with a newly created 16 MiB disposable QCOW2 disk. QMP reported the scratch disk and accepted an ACPI power-down request. The disposable guest had no operating system, so this does not verify guest shutdown, serial diagnostics, recovery, SSH, Docker, or data preservation. The test did not attach to the existing VM or its disk. The managed launcher remains unimplemented; a secure local control transport and a bootable disposable guest are still needed.

The latest PostgreSQL suite ran 75 tests with nine Linux-only tests skipped and two Docker lifecycle errors because the VM was unreachable. A later focused QMP run passed three protocol tests; the real diskless QEMU check returned `prelaunch`. The Linux security runner could not proceed past SSH health checks. None of these checks proves preservation of the currently inaccessible Docker data.

The latest PostgreSQL suite with physical runtime checks enabled ran 73 tests and reported two physical lifecycle errors (cancellation and worker loss) because Docker could not be reached, with nine Linux-only tests skipped on Windows. All other tests passed. The bounded Linux security runner performed two health checks and correctly reported SSH unavailable without starting a test container. No VM, disk, Docker volume, or existing container was removed or reset during diagnosis.

The experimental Tree-sitter analyzer parses JavaScript and TypeScript in separate processes with a parent timeout and OS memory cap, and resolves basic relative paths. Parser subprocesses use Python isolated mode, a trusted working directory and explicit package roots. It is disconnected from the worker. Repository analysis requires Linux openat2 with no-symlink, beneath-root and no-mount-crossing resolution; it fails closed on Windows and unsupported kernels. Synthetic Linux tests cover ancestor replacement, symlinks and hard links, but the expanded Linux security tests could not be rerun after the VM became unreachable. Native Windows reparse-point confinement has not been implemented or verified. Inventory now defaults to confined access; its explicit `secure=False` legacy mode is unsafe for hostile workspaces. The operator must protect the controller's Python environment and prevent concurrent modification of the snapshot; these filesystem controls do not establish immutable source contents or provide a sandbox against a privileged attacker capable of changing mounts. Export and syntax support remain partial. The AST milestone is not complete.

The unconnected inventory classifies eligible files and enforces per-file, total-byte, file-count, directory-entry, depth, and time limits. It skips common generated directories, links, binary content and common credential filenames, and accepts a lease-check callback. The Windows fail-closed behavior and isolated parser startup were tested; Linux race tests passed before the audit changes, but the expanded tests and root restriction need a fresh Linux run. Instruction scope and conflict analysis, dependency and test graphs, issue ranking, fenced artifact persistence and API access remain outstanding. Do not treat the prototype as an authorized repository intelligence report.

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

## Managed launcher continuation — incomplete (2026-12-02)

The actual launcher now routes explicit configurations through `scripts.managed_vm`. QMP uses anonymous subprocess pipes. A private operator control directory carries lifecycle requests; startup checks configured memory reserve, disk free space, enrolled disk identity and SSH port. ACPI shutdown is bounded and never escalates to force-stop. Failed shutdown prevents replacement startup. The separate preparation utility extracts a distribution archive into a new directory; it never adopts or copies the original live disk.

Windows ACL validation exposed a Windows PowerShell module-loading failure. The check now prefers installed PowerShell 7 and accepts operator-owned protected ACLs granting access only to the operator, OWNER RIGHTS, SYSTEM and administrators. Administrators remain within the trusted host boundary. One configuration check succeeded; later checks under host pressure still failed, so reliable ACL diagnostics need further work.

A separate Fedora CoreOS disk was prepared at `.patchpilot/managed-validation-01/guest.qcow2` from the cached compressed distribution archive. The original VM and disk were not accessed or changed. Startup was refused with `Insufficient available host RAM for guest plus reserve`; a transient 1.8 GiB available-memory reading fell below the required 1.5 GiB at startup. No bootable guest validation succeeded. Three QMP unit tests passed. New lifecycle unit tests are not a substitute for physical validation.

Remaining gates: reliable management checks, bootable guest startup, serial and SSH/Docker health, graceful restart and preservation evidence, failure/recovery exercises, expanded Linux security tests, and the full PostgreSQL-backed physical Docker suite. No original-environment transition attempted. AST v1 remains incomplete. The launcher is work in progress and must not be used to recover the original VM.

## Managed VM verification follow-up — incomplete

Implemented: launcher uses QMP private pipes and serial logs, host/guest health, bounded startup and graceful ACPI shutdown; timed-out queued requests now expire before execution. Configuration requires at least 1536 MiB for guest plus reserve. These paths remain experimental and are not proven safe for the original VM. A supervisor crash still requires manual ownership investigation. Guest telemetry recovery is diagnostic only; there is no automatic guest repair.

Unit-tested: six VM/health tests and three QMP tests passed; syntax parsing of four launcher modules passed. These tests use mocks where applicable. Physical Windows filesystem ACL test failed: owner read/write worked but an `icacls` command reported success adding an Everyone ACE while the subsequent ACL query did not show it. Consequently denial to a separate unprivileged identity and rejection of a genuinely broad ACE have not been verified. ACL reliability is an open security blocker; no exception or relaxed acceptance was added. Inspect actual Windows permissions outside this restricted execution environment before using the launcher.

Physically verified this follow-up: no guest boot. Latest host sample had approximately 653 MiB available, below the 1536 MiB admission requirement. Existing VM, disk and Docker storage were not accessed. Separate Fedora image remains prepared; it is not evidence of a functioning guest. Boot, QMP/serial, SSH/Docker, clean restart and recovery, original Docker preservation, expanded Linux AST tests and full PostgreSQL plus physical Docker suite remain blocked. See `managed-vm-validation.md` for the required evidence. AST v1 and managed launcher remain incomplete.

## Windows control boundary redesign — incomplete

The filesystem request/response spool was removed from the launcher. The foreground supervisor accepts a fixed command set only on its own standard input; QMP still uses anonymous child-process pipes. EOF leaves a live guest owned and does not request shutdown. This eliminates the untrusted spool as a control endpoint. Remaining disk, keys, state and logs still require protected storage. Windows creation, launch and recovery are deliberately disabled until native SID-based descriptors, effective-access checks, and an independent unprivileged-account denial test are implemented and verified. Existing local state is not adopted or altered.

The earlier `icacls` tests showed a reported successful Everyone grant followed by an ACL without that grant; the mechanism behind this discrepancy is not established. No conclusion about real access denial is justified. The old ACL test was replaced by a Windows fail-closed test, not represented as a denial test. The existing negative-test failure and evidence remain documented above.

Current automated checks: six managed launcher unit tests, three QMP tests and one Windows fail-closed test passed. AST tests: 11 run, eight passed, three Linux-only skipped. These are not physical VM evidence. Last host sample was approximately 655 MiB available, under the 1536 MiB admission requirement. No guest or existing VM interaction occurred. All physical checks and PostgreSQL/physical-Docker acceptance remain blocked.

Repository references inspected: Tavotto identifies as AGPL-3.0-only and tapid as Apache-2.0; their listed project purposes do not establish the claimed reusable Windows patterns. No code copied. The UnoDOS license and relevant QMP source have not been established from the accessible pages. Microsoft documents AccessCheck as evaluating a descriptor against a client token; descriptor verification and a real second account remain required before enabling Windows.

## Repository analysis priority — incomplete

Implemented and integrated: `python -m patchpilot analyze-repository <absolute-snapshot-path>` invokes the AST analyzer and bounded inventory, emits a JSON report, and returns a nonzero exit for partial/error results. This is a local read-only analysis entry point; it is not connected to session APIs, persisted artifacts or the repair worker. Existing repair admission and fixture workflow remain unchanged. The analyzer explicitly requests confined inventory with no insecure fallback. Import extraction now records default, named and namespace bindings, and relative resolution no longer treats unsupported inventory extensions as supported modules. Parser and export handling remain partial; no production-readiness claim is made.

Validation: the SQLite-backed suite ran 86 tests, passing with 12 skips; this was followed by a focused 13-test AST run after a resolution fix, passing with three Linux-only skips. Two analysis command tests passed (including a real Windows fail-closed subprocess). Linux openat2 security tests were not run: Windows fails closed, WSL is not installed, and the existing VM is off-limits. A PostgreSQL-backed run started with the test server stopped; after starting the existing PostgreSQL test server without reset, a direct local connection timed out. The run was interrupted and provides no PostgreSQL result. Physical Docker tests remain blocked.

Remaining: prove expanded Linux race, symlink, hard-link, root, entry-count and resource limits; establish reliable PostgreSQL-backed and physical Docker results; complete source extraction/resolution edge cases and integrate reports with authorized session workflow if needed. Managed VM SID descriptor verification, effective access, separate unprivileged-account denial, disposable Fedora lifecycle and full PostgreSQL physical-Docker tests remain blocked. No existing VM or its storage was accessed.

## AST session integration follow-up — incomplete

Implemented and unit-tested: three additional synthetic extraction cases exercise aliased imports, duplicate symbols, dynamic imports, nested and circular relative imports, directory indexes, missing modules, unsupported extensions and malformed syntax. The focused AST run executed 16 tests: 13 passed and three Linux-only tests skipped. Added a concurrent ancestor replacement security test; on Windows the eight-test security module ran one Windows fail-closed test and skipped seven Linux cases. Mocked inventory in extraction tests does not validate filesystem confinement.

Added `.github/workflows/ast-linux-security.yml`, which requests a disposable Ubuntu 24.04 runner, records kernel, Python and filesystem information, and runs actual security and parser tests. It has not been committed, pushed or executed. GitHub CLI reports the existing authentication invalid, so no independent runner evidence exists. Existing VM, disk and Docker storage were untouched.

Integration remains incomplete: there is no lease-fenced persisted repository-intelligence record, authorized session API, session report integration or worker defect-localization consumer. The real worker still rejects unsupported repository repair. No mocked analysis was promoted to a session report. These are required before the milestone can be complete.

PostgreSQL investigation: the existing test server is not currently running (`pg_ctl status`); connecting to 127.0.0.1:55473 returned Windows error 10061. Prior log records a ready state on December 2 after recovery from an interrupted shutdown, but this does not prove the current server is healthy. No server reset, database recreation or data modification was performed during this follow-up; the PostgreSQL-backed suite was not run. Managed VM recovery remains blocked.

## AST session integration continuation — incomplete

Implemented: migration `0008_repository_analyses` adds generation/session/workspace-bound records. The store checks the active worker lease, authorized repository identity, ref and SHA, and an IN_USE workspace before starting analysis; completion is lease-fenced and partial/error results become FAILED. Duplicate begin on the same generation/workspace is idempotent, and terminal writes are rejected. Expiration purge removes analysis before associated workspace and lease records. A session-scoped GET `/api/v1/repairs/{session_id}/analysis` uses existing principal/target checks and no-store headers. Authorized non-fixture worker stages now run read-only analysis before retaining the existing unsupported-repair outcome. Empty supported-language results fail rather than claim success. The bundled fixture path is unchanged.

Unit-tested on Windows/SQLite: full suite `python -B -m unittest discover -s tests -v` ran 125 tests, passed with 17 skips; this count includes inherited worker tests run again by the analysis-store test class. A subsequently added focused worker failure/unsupported test passed separately. Analysis-store tests cover duplicate begin, wrong worker, terminal overwrite, partial failure and wrong principal. These do not establish PostgreSQL locking or Linux filesystem security. Migration has not been applied to the existing database.

Still missing: PENDING lifecycle, recovery/cancellation handling for abandoned RUNNING records, complete duplicate completion semantics, report integration and actual localization consuming persisted intelligence, comprehensive session API and cross-target tests, Linux CI execution and PostgreSQL-backed validation. The new integration is incomplete and should not be treated as production-ready. The PostgreSQL server was not running during the prior audit; no reset or data modification was performed. Git CLI authentication cannot be evaluated because `git ls-remote` failed DNS resolution for github.com; GitHub CLI earlier reported invalid authentication. The local Ubuntu workflow is uncommitted and has not been dispatched. No existing VM, QCOW2 or Docker storage was touched.

## AST lifecycle follow-up — incomplete

The analysis store now distinguishes PARTIAL from FAILED. Session cancellation marks current pending/running analysis CANCELLED in the cancellation transaction; expired lease processing marks it ABANDONED in the recovery transaction. These updates retain the job-row lock and stale lease fence. Three focused existing SQLite analysis tests and one new cancellation/fencing case passed (four distinct tests); no PostgreSQL concurrency or Linux filesystem validation was performed. No migration was applied.

Still required: analysis pending creation and full retry semantics; persisted session report integration; real worker localization using persisted evidence; exception cleanup; PostgreSQL migration and full suite; real Linux security run. Git transport failed DNS resolution for github.com; GitHub CLI separately reported invalid authentication. No GitHub workflow ran, and no VM/disk/Docker storage was touched. AST v1 remains incomplete.

## Issue intake and reproduction — incomplete

GitHub connector retrieved issue 2364, three comments, target commit metadata, and bounded source excerpts. `docs/issue-2364-intake.md` records the author's reported six-case outcomes and static findings; no reproduction has run. `GitHubClient.issue_details` adds bounded issue and comments retrieval with conservative classification, with three passing mocked unit tests. It is not yet integrated into authorized preflight/session reports or a general reproduction worker. The bundled fixture policy and sandbox are unchanged. Git transport failed DNS, and no policy-approved isolated Node environment is available. No existing VM, disk, Docker storage or database was changed. AST work remains deferred.

## Issue 2364 reproduction follow-up — blocked

The Vercel Sandbox connector was checked as a possible disposable Linux environment, but repeated project-list requests returned an authentication-required response; no sandbox was created. Existing local Git transport remains unavailable. No isolated execution occurred. `patchpilot.reproduction` adds a profile-specific report classifier with strict pinned target and six-case completeness checks; unit tests cover mismatches and incomplete evidence. This helper is not an execution attestation, a session API, or an authorization mechanism and must only consume independently verified executor evidence. `docs/issue-2364-blocked.json` records a local BLOCKED assessment; it is not an authorized session record. Intake persistence, isolated Node execution, actual click counts, and session-bound evidence remain incomplete. No existing VM, database, disk, or Docker storage was touched.

## Issue 2364 reproduction continuation — blocked

Implemented local code for a lease-fenced BLOCKED reproduction record, target identity check, idempotent duplicate handling, session-scoped no-store read endpoint, retention purge, and migration `0009_reproduction_reports`. Two focused SQLite tests passed; the module invocation also ran 16 imported worker tests, 14 passed and two skipped. This is storage groundwork only: no worker invokes it, it does not persist issue body/comments, and it cannot accept REPRODUCED or NOT_REPRODUCED evidence. No migration was applied to the user's database. The target does not have an authorized session under the current fixture-only policy, so no session report exists for it.

The connected GitHub app retrieved the issue and exact-commit file excerpts, but no pinned source checkout or isolated Linux Node execution was obtained. The Vercel connector lists no PatchPilot project. The six scenario counts were not independently observed; the existing `docs/issue-2364-intake.md` is a BLOCKED investigation note, not a session report. No changes to the fixture authorization policy, VM, disk, Docker storage, database, upstream repo or PRs occurred.

## Issue 2364 workflow and worker follow-up — incomplete

A manually triggered Ubuntu workflow and offline six-case harness now exist at `.github/workflows/reproduce-issue-2364.yml` and `scripts/reproduce_issue_2364.cjs`. The workflow checks the exact target SHA, records host, source/harness hashes and actual Docker image ID, and runs Node in a read-only, networkless, CPU/memory/PID/time-limited container with cleanup. The harness compares each observed click count against expected behavior and emits JSON; it does not use the issue author's observed counts as assertions. It is not yet published or run and no actual counts exist. The Node tag is resolved on the runner and the actual image ID recorded; the image is not supply-chain pinned in advance.

The worker now records a lease-fenced BLOCKED report for an already-authorized exact target when no reproduction runner is configured. It cannot create authorization, dispatch or ingest CI results, and existing admission remains fixture-only; no target session report exists. The session read API and database migration from previous work remain local and unapplied. Three scoped/fencing/worker tests passed, intake suite ran eight with one PostgreSQL skip, and `node --check` passed. These are not physical reproduction evidence.

Git CLI fails to resolve github.com and GitHub CLI reports invalid authentication. The connected GitHub app can read the PatchPilot repository, but its available workflow tools do not expose a workflow-dispatch operation. No remote file was changed and no workflow was run. No existing VM, disk, Docker storage or database was accessed. A validated import of workflow artifacts into the correct leased session remains to be implemented; artifact origin and session/run binding must be verified before accepting any reproduced verdict.

## Issue 2364 independent reproduction and session evidence

After the operator granted GitHub workflow permission, the two CI files were published to `ci/issue-2364` at `09c3ac5237db30d269d3a67b0a0a705efee98406`. [Actions run 46906548141](https://github.com/Niladri13072004/PatchPilot/actions/runs/46906548141) completed successfully on Ubuntu 24.04. Its isolated Node v22.23.5 process ran all six cases at target commit `7b1bfad61cb6c8a7ca173fc4af1ce9be221530ec`. Observed clicks were `0, 1, 1, 1, 1, 0` against `0, 0, 0, 0, 1, 0` expected. The API persisted and served `REPRODUCED` for session `4f460173-eab7-43d5-84c1-31868a3cb184` in the disposable SQLite acceptance database. The retained evidence includes the verified artifact digest, exact source and harness hashes, exit status, logs, kernel, architecture and image ID. See [issue 2364 evidence](issue-2364-intake.md).

The local-operator reproduction endpoint uses the existing authorization, session and job tables with an explicit test profile. Its approved run ID and controller commit are part of the authorization. The separate worker consumes only that profile and performs bounded, read-only artifact retrieval. It matches run metadata, verifies archive size and digest, and recomputes the verdict from every case and its controls. Publication and the terminal session event share a lease-fenced transaction. Duplicate requests replay the session. The tests cover concurrent submission and claim, renewal, cancellation, expiry and recovery, blocked-session retry, stale publication, transaction rollback, and report target scoping.

In a second live acceptance on a new migrated PostgreSQL 17.10 cluster, the actual `python -B -m patchpilot.worker --reproduction` process claimed job `5cda8cea-d70f-4bcb-821e-9da35e1a05dd`, validated the GitHub artifact, and published `REPRODUCED` for session `fe5df287-17db-4fee-a268-20311832acb1`. Both API reads matched. The export and worker log are in `.patchpilot/issue2364-pg-acceptance-46906548141/`.

`python -B -m unittest discover -s tests -v` passed with 140 passed and 19 skipped on SQLite and 145 passed and 14 skipped on a new PostgreSQL 17.10 cluster. Both runs discovered 159 invocations representing 111 unique test methods, due to pre-existing discovery of imported and inherited worker tests. The PostgreSQL run applied `python -B -m alembic upgrade head` to its separate database first. A later targeted SQLite run of `test_issue_2364_ci test_reproduction test_worker_lifecycle` passed 24 with two skips after queue-maintenance scoping changes. Skips include integration tests that require the existing physical Docker environment and Linux-only tests from the separate AST milestone. The backend integration remains a local workspace change. The publication contained only the workflow and harness. No migration ran against the user's database, and the existing VM and Docker storage remained untouched.

## AST v1 focused completion pass

An authorized repository workspace now gets a generation-bound `PENDING` analysis row. It transitions to `RUNNING` and then `COMPLETED`, `PARTIAL`, or `FAILED`. Cancellation and lease expiry mark unfinished rows `CANCELLED` or `ABANDONED` in the job transaction. A replacement lease gets a new row. The worker reloads the stored report under the active lease, verifies the workspace and revision, and persists up to twelve symbol candidates for defect localization. The existing analysis endpoint checks session ownership and target and the terminal session snapshot includes the same scoped evidence.

The parser adds bounded syntax diagnostics, preserves literal dynamic-import references with an unresolved status, and resolves static relative paths only against the confined inventory. Its output and per-process parsing remain bounded. Import resolution is syntactic and does not interpret package exports, TypeScript aliases, CommonJS or runtime values. Candidate ranking matches issue-title terms against symbols in successfully parsed files. It is a localization aid, not a diagnosis or permission to repair.

For the approved Issue 2364 reproduction profile, an operator can request `authorize_static_analysis: true` with `PATCHPILOT_2364_STATIC_ANALYSIS=1` on the local API and worker. The request freezes that consent in its authorization. The worker downloads only `extension/content.js` at `7b1bfad61cb6c8a7ca173fc4af1ce9be221530ec`, checks Git blob `2e39222638dedaa144c40c9c0badef7ec780dee5`, and reads the scratch workspace through Linux confinement. The acceptance scope is one file rather than the full upstream tree. The opt-in has no effect on existing reproduction requests or fixture jobs.

Independent source probe on Windows: fetched the 845,341-byte pinned public blob and passed its decoded text to the resource-limited parser as data. The AST reported 2,510 symbols and `parse_status=ok`, including `appAllowsHistoryRetry` at line 13,083 and `recoverConversationLoad` at line 13,138. The first function ranked in the localization candidates when the same persisted-report data shape was passed to the ranker. This probe did not touch an untrusted workspace or run repository code. Windows workspace analysis still fails closed.

Final regression commands and results: `python -B -m unittest discover -s tests -v` ran 131 invocations on SQLite with 116 passed and 15 skipped, and 131 invocations on disposable PostgreSQL 17.10 with 119 passed and 12 skipped. Also passed the SQLite AST migration upgrade/downgrade round trip in isolation and `python -B -m alembic upgrade head` on the new PostgreSQL database. The suite tested concurrent duplicate submissions and lease claims, partial and failed analysis, pending lease recovery, stale localization, cancellation, and report scoping. Platform and physical Docker skips remain visible in the logs. A successful reproduction with a partial AST report can be resubmitted as a new authorized session. The existing session-linked retry eligibility still follows the terminal repair or reproduction outcome.

Before the successful Linux CI acceptance above, automatic approval review rejected publishing the disposable Ubuntu workflow because it interpreted the upstream restriction as applying to PatchPilot's validation branch. WSL was absent, Docker and Podman were unavailable, and the host sample had 769 MiB available under the 1.5 GiB disposable VM floor.
