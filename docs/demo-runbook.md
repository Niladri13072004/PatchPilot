# Bundled Python repair runbook

## Start the local Studio

Follow [local setup](../README.md) to build the fixture image on Linux Docker, pin the finished image ID in the API and worker, start PostgreSQL, and apply the Alembic migrations. Configure the worker's OpenRouter credential locally. Set `PATCHPILOT_LOCAL_FIXTURE=1` on the API and open the [Repair Workspace](http://127.0.0.1:3000). Use the same configured image ID in a shell that can reach the private Docker engine.

Select the bundled Python fixture. Confirm base commit `15bb1b37c8ce88ddbc9b5e016ff4c79736528227` and the provider disclosure, then start repair. This authorizes one model candidate request. The fixture expects two cartons for seven items at capacity six. The pristine checkout returns one. After the exact returned candidate is applied with Git, the same check must return two. The two required regressions expect two cartons for an exact multiple and zero for an empty order. The model only supplies the candidate. The worker records the checks, and the controller recomputes the verdict before publishing evidence.

## Reproduce the full acceptance run from the API

From the repository root, with the local API at port 8000 and its real worker running:

```sh
python -m patchpilot doctor
python -m scripts.accept_bundled_repair --authorize-openrouter
```

The script creates a new authorized session through the normal API, waits for the real worker, checks the persisted verification manifest, and downloads by the selected session, target, and attempt. It checks the downloaded bytes against the manifest, then runs four fresh isolated checkouts from those bytes with no model call during the replay. The script requires the expected baseline failure, passing patched reproducer and regressions, and matching run identities, log hashes, image, and exact patch identity. It writes the candidate and API snapshot to the ignored `.patchpilot/api-acceptance/<session-id>/` directory only after those checks pass.

Use `python -m scripts.accept_bundled_repair --replay-session <session-id>` to replay an existing retained session without a new provider request. Use a separate `--output` directory when an acceptance copy already exists.

In the browser, **View verification manifest and test output** opens the selected session's structured evidence. The `X-PatchPilot-Verification-Id` and `X-PatchPilot-Diff-SHA256` download headers identify the corresponding record and exact provider diff. The recorded applied-diff hash refers to Git's explicit full-index, three-context-line representation. The downloaded candidate preserves the original provider bytes. The backend checks the observed Git diff against the expected content and changes before counting a check.

## Handle a failed run

`MODEL_UNAVAILABLE`, `MODEL_RATE_LIMITED`, and `MODEL_TIMED_OUT` reflect a provider blocker. `MODEL_RESPONSE_INVALID` and `MODEL_NO_PATCH` indicate the provider did not supply an acceptable candidate. `ISOLATED_EXECUTION_FAILED` requires checking the private Linux runtime and configured image. A historical verified session remains in history as evidence for its own run. Its result cannot satisfy the fresh acceptance check.

To check preview isolation, open an unsupported public issue after a local repair. Its evidence panel should say “No repair session exists for this issue yet.” Return to the bundled repair via Session history to retrieve its evidence.
