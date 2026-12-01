# Implementation status

## Foundation

The checkout contains a Python development runner, a content-pinned fixture, local setup instructions, and Kiro spec and steering files. Kiro CLI 3.8.0 was run following the operator's sign-in. See the [Kiro development log](kiro-development-log.md).

On this Windows host, a workspace-local QEMU Fedora CoreOS VM provides the Linux Docker engine. It uses a private loopback SSH connection, with the provider key kept on the controller. PostgreSQL 17.10 runs on loopback and the Alembic migrations have been applied locally. The README documents a portable setup for a standard Linux Docker engine.

## Python repair slice

The OpenRouter-backed CLI reached `VERIFIED` for attempt `e23149691ea448d59cd9658cf389399b`. The baseline counted one carton for seven items at capacity six. The same check returned two after the patch, and both regressions passed. The selected diff bytes matched the attempt hash. The output is retained in the ignored local run directory.

The tests cover patch scope, proof binding, consistency of test labels with observed output and exit codes, failure of a required check, provider credential preflight, and exact report and patch output. The Docker adapter tests compile the exact script sent to the container and check the requested isolation options and cleanup after a test timeout. They use a simulated Docker CLI and do not confer a verification verdict on the live candidate.

The local runner reads the fixture from Git commit `15bb1b37c8ce88ddbc9b5e016ff4c79736528227` and supports exporting it as a Git bundle. The report binds the candidate to that commit. The live Docker workflow is prepared locally and has not been dispatched. A public fixture issue and hosted demo remain open.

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

Public release remains open. The hosted judge gate is implemented locally. Deployment of the hosted services, the public GitHub fixture issue, the YouTube demo, and the Devpost submission are outstanding. The [submission checklist](submission-readiness.md) records the remaining release requirements.

A fresh Linux Compose project initialized PostgreSQL 17.12 and ran the migrations from an empty database. PostgreSQL, FastAPI, the worker, and Next.js all passed their health checks. The worker needed a container-scoped SELinux exception to reach its dedicated runtime socket on Fedora CoreOS.
