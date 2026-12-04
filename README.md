# PatchPilot Studio

PatchPilot proposes a code patch and evaluates it against independently recorded tests. The first development runner handles the bundled carton-counting Python fixture. It sends the fixture excerpt and the observed baseline result to OpenRouter and runs each check in a fresh, offline Linux container.

## Development setup

Requirements are Python 3.12 or newer, Git, a running Linux Docker engine, and an OpenRouter key. Set `OPENROUTER_API_KEY` in the process environment, or create an ignored `.env.local` from `.env.example` and configure it locally. `OPENROUTER_MODEL` overrides the default router. The adapter requests structured output and zero-data-retention routing. [OpenRouter API documentation](https://openrouter.ai/docs/api/reference/overview)

Build the Git-enabled fixture runtime on the trusted Linux Docker host, then set `PATCHPILOT_SANDBOX_IMAGE` to the built image's immutable ID. Example for PowerShell:

```powershell
docker build -f Dockerfile.fixture -t patchpilot-fixture:git-v1 .
$env:PATCHPILOT_SANDBOX_IMAGE = docker image inspect --format '{{.Id}}' patchpilot-fixture:git-v1
python -m patchpilot doctor
python -m patchpilot repair --authorize-openrouter
```

The runner reads its baseline from the approved Git commit and records the commit SHA, exact candidate diff hash, frozen check hashes, and container image in `.patchpilot/runs/<attempt-id>/report.json`. Run `python -m patchpilot fixture-bundle` to export the commit locally under `.patchpilot/fixtures/`. The bundle contains only the test fixture and its approved check profile. Follow the [demo runbook](docs/demo-runbook.md) for the durable API workflow and offline replay of the exact download. The [security model](docs/security-model.md) documents provider data flow, sandbox limits, and retention.

The local [GitHub Actions workflow](.github/workflows/verify-fixture.yml) defines a manual Linux Docker verification run for a future repository setup. It requires a separately configured repository secret. Only the candidate and report are selected for artifact upload when the workflow runs.

## GitHub issue preflight and repair queue

Start the local API:

```powershell
python -m pip install -r requirements-api.txt
python -m uvicorn patchpilot.api:app --host 127.0.0.1 --no-proxy-headers
```

Open [local API docs](http://127.0.0.1:8000/docs). Submit a full HTTPS GitHub issue URL to `POST /api/v1/issue-preflights`. You can specify a `target_ref`. The default is the repository's default branch. The response includes the stable repository ID, exact commit SHA, eligibility, and OpenRouter disclosure. The API uses public GitHub metadata requests and asks for the SHA directly. [GitHub REST documentation](https://docs.github.com/en/rest/commits/commits#get-a-commit)

Policy comes from the API process environment. `PATCHPILOT_MODE` defaults to `LOCAL_SELF_HOSTED`. `PATCHPILOT_APPROVED_FIXTURE` optionally specifies a JSON object with `repository_id`, `issue_number`, `base_commit_sha`, and `sandbox_image_digest`. GitHub execution requires the configured carton issue and its pinned Git commit. The API binds to loopback for local development in both policy modes.

Set `DATABASE_URL` in the API process environment to a dedicated PostgreSQL database and run `python -m alembic upgrade head` before restarting the API. Without that setting, the API offers read-only preflight. With it, each preview is stored for 30 minutes, and an eligible preview reports `authorization_available: true`.

To queue a repair, send the `preflight_id`, the displayed SHA as `confirmed_base_commit_sha`, and `authorize_execution: true` to `POST /api/v1/repairs`. Send a unique `Idempotency-Key` header. The API revalidates GitHub and returns a persisted `QUEUED` receipt. Reuse the key for an identical request. Read the session with `GET /api/v1/repairs/{session_id}`. Follow its event stream with `GET /api/v1/repairs/{session_id}/events`.

## Local Studio and worker

On a Linux Docker host, set `POSTGRES_PASSWORD`, `DATABASE_URL` pointing to `127.0.0.1:5432`, `PATCHPILOT_SANDBOX_IMAGE`, and `OPENROUTER_API_KEY` in the operator environment. Build and pin the fixture runtime as above, then run `docker compose up --build`. The Compose services use Linux host networking. The API, database, and browser entry point bind to loopback, and the trusted worker alone mounts the Docker socket.

For manual development, start a dedicated PostgreSQL instance, set `DATABASE_URL`, and apply the migrations above. Start the API and launch the worker in a separate process with access to the approved Linux Docker engine.

```powershell
python -m patchpilot.worker
```

Supply the same immutable fixture image ID to the worker and API, and the OpenRouter key to the worker. A digest-pinned registry reference to the built fixture image also works. Keep the API and web processes separate from the Docker socket. For a trusted Docker engine in a private Linux VM, the worker can use `PATCHPILOT_DOCKER_SSH_CONFIG` with the SSH alias `patchpilot-worker` and an account permitted to run Docker with `sudo -n`.

Set `PATCHPILOT_LOCAL_FIXTURE=1` and the same image pin in the local API's environment to expose the bundled development fixture. This preview uses the built-in Git commit and asks for the same execution and provider confirmation. The GitHub preflight endpoint keeps its own GitHub identity checks.

Repository preparation uses `PATCHPILOT_WORKSPACE_ROOT` for an absolute worker-host path. The Windows development VM launcher uses the independent `PATCHPILOT_VM_STORAGE_ROOT` setting. The storage audit and relocation procedure are in [storage management](docs/storage-management.md).

Hosted mode additionally requires the approved public GitHub fixture, HTTPS for the browser endpoint, `PATCHPILOT_JUDGE_CODE`, and a separate `PATCHPILOT_VISITOR_SIGNING_KEY`. Keep FastAPI on loopback behind the frontend proxy. The judge gate issues a signed, private visitor cookie and applies per-visitor ownership to previews, receipts, streams, and artifacts.

```powershell
Set-Location studio
$env:NEXT_TELEMETRY_DISABLED = "1"
npm ci
npm run dev
```

Open [PatchPilot Studio](http://127.0.0.1:3000). Preview the bundled development fixture, confirm the exact commit and OpenRouter disclosure, then follow the session through the evidence panel. Opening a GitHub preview selects that issue. Open a previous repair under **Session history** to see evidence for its original target. Refreshing an issue preview re-runs the read-only preflight for the selected URL and ref.

`GET /api/v1/repairs` lists the current visitor's retained sessions. Each session contains its original repository ID and name, issue number and canonical URL, target ref, and pinned commit in `target`. The web app sends the returned `target_id` on session and evidence requests. A mismatched target returns `REPAIR_TARGET_MISMATCH`.

Use `npm run lint`, `npm run typecheck`, and `npm run build` to check the frontend. After installing the Python API dependencies and running `npx playwright install chromium`, run `npm run test:browser` in `studio`. The browser tests start their own local services and use deterministic GitHub and sandbox data.

Run controller and API tests with `python -B -m unittest discover -s tests -v` after installing the API dependencies. Set `PATCHPILOT_TEST_DATABASE_URL` to run the concurrency test against a dedicated PostgreSQL test database. The test creates and removes its own uniquely named schema.

## Review-only proposals for Issue 2364

Set `PATCHPILOT_2364_PATCH_PROPOSALS=1` for the local API and reproduction worker after applying the database migrations. Run `python -m patchpilot.worker --reproduction` with the approved CI configuration and the existing `OPENROUTER_API_KEY` available to the worker. The session must already contain authorized, matching reproduction and Linux localization evidence for the pinned issue.

1. Read `GET /api/v1/patch-proposal-policy` for the model, permitted data, and policy ID.
2. Send `{"authorize_provider":true,"policy_id":"<policy_id>"}` to `POST /api/v1/repairs/{session_id}/proposals`. The worker generates the proposal from that session's evidence.
3. Poll `GET /api/v1/repairs/{session_id}/proposals` and download a version from `GET /api/v1/repairs/{session_id}/proposals/{version}/diff`. The response includes its SHA-256 and `UNVERIFIED` status.
4. To reject a version, call `POST /api/v1/repairs/{session_id}/proposals/{version}/reject`. To request another version after a rejection or blocker, repeat the consent request with `"previous_version": <version>`. An identical request for the same version is idempotent.

The worker sends bounded public excerpts and observations through OpenRouter with zero-data-retention and data-collection restrictions. Proposal metadata expires with the session. Downloadable bytes expire seven days after generation. Proposal review happens through these API routes. [OpenRouter provider policy options](https://openrouter.ai/docs/guides/routing/provider-selection)

See [implementation status](docs/implementation-status.md) for actual progress and blockers and the [specification](PATCHPILOT_STUDIO_CODING_AGENT_SPEC.md) for the full design.

## Repository analysis and coverage

On Linux with `openat2` support and the pinned API requirements installed, run `python -m patchpilot analyze-repository /absolute/path/to/authorized/snapshot`. The command writes a deterministic JSON report to stdout, with exit code 0 for `ok` and 1 for `partial` or `error`. The caller is responsible for authorization and for preventing changes to the snapshot during analysis. Standalone analysis reads files as data. The leased worker is the entry point for session persistence. Windows and unsupported kernels fail closed for workspace access.

Repository Intelligence reports have `schema_version: 2`. RI-2 adds the optional `project_intelligence` field to the existing response wrapper. Each inventory entry has an `analysis_status` of `parsed`, `skipped`, `unsupported`, `failed`, or `truncated`, plus an `analysis_reason`. The report exposes those counts under `coverage`. Coverage is `complete` only when at least one file was parsed and the supported scope has no known coverage gaps. `partial`, `empty`, `unsupported`, and `failed` describe the remaining outcomes. A depth-limited subtree counts as one truncated inventory entry. The report cannot count files the reader did not visit. Coverage describes the snapshot or the authorized pinned file and does not imply that all module references resolved.

The JavaScript and TypeScript parsers retain names, locations, normalized dependency paths, and identifier-only signature and guard terms. A resolution status represents unresolved, dynamic, external, and CommonJS references. Their raw module strings are kept out of the report. Source excerpts for a review-only proposal still follow the separately authorized provider disclosure and verified-source lookup.

The child applies its OS memory limit before loading Tree-sitter or reading the request. The same child processes Python source and approved metadata. The controller caps stdout at 4 MiB and stderr at 16 KiB and terminates the child on overflow. The analyzer also caps the report at 4 MiB. When details cannot fit, it retains a partial summary. Persisted reports include a checksum and the exact session, target, commit, workspace attempt, job, and lease generation binding. Legacy reports expose structural metadata with `coverage.status: "unknown"` and without old source excerpts. New localization and retained-report replay require a v2 analysis. Existing legacy database rows expire under the normal retention policy.

### RI-2 capability matrix

| Capability | Supported evidence | Limits |
| --- | --- | --- |
| Project and package discovery | Nearest approved manifest, Python `__init__.py`, npm/Yarn `workspaces` and `tool.uv.workspace` declarations | Workspace members must have observed manifests. Exact paths and one whole-segment `*` are supported. Other globs and overlapping ownership are unresolved. |
| Approved metadata | Strict JSON `package.json`, JSON with comments and trailing commas for `tsconfig.json`, TOML `pyproject.toml` | At most 128 metadata files and 32 entry/workspace references per declaration under the existing analysis deadline. No config inheritance, recursive workspace globbing, or dynamic metadata evaluation. |
| Language, framework, and tool detection | Source extensions, recognized dependency fields, and approved test tool configuration | Claims describe observed declarations. Dependencies are neither installed nor imported. |
| Python syntax | Functions, async functions, classes, methods, assignments, import bindings, and locations via stdlib AST | Relative imports resolve for unambiguous explicit modules in regular packages. Absolute, dynamic, ambiguous, and namespace-package imports remain unresolved. Python export semantics are outside this extraction. |
| Entry points, scripts, build targets, and test conventions | Observed source entry files, common named package scripts, recognized Python backends, direct TS compilation settings, and test naming | Entry paths are static declarations. Commands, custom script names, arbitrary values, and configuration contents stay out of the report. No test discovery through execution. |

`project_intelligence.status` is `complete`, `partial`, or `unresolved`. It describes the admitted metadata and project evidence independently of AST coverage. A manifest-only workspace can have complete metadata detection and empty AST coverage. An authorized single-file snapshot can have complete AST coverage and unresolved project boundaries. Project, framework, build-target, and workspace claims include an evidence file and field. The worker validates parsed metadata digests and source evidence against the pinned workspace before persistence. Missing features or ambiguous metadata produce finite reason codes without storing the input values.
