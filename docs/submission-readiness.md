# Submission readiness

PatchPilot Studio is intended for the Frankenstein category. A developer previews a public GitHub issue, confirms the exact revision and model data disclosure, and inspects an independent comparison of baseline and patched tests. The example workload repairs carton-count arithmetic.

## Demo outline

1. Open the deployed Studio and preview the approved public carton issue.
2. Show the resolved commit, pinned Python image, and OpenRouter disclosure. Confirm execution.
3. Follow the session timeline, then reload it from its repair URL.
4. Compare the baseline failure, passing post-patch check, and passing regressions. Inspect the verification verdict separately from the session status.
5. Download the recorded candidate and compare its SHA-256 with the report.

Record this flow from a real hosted run. Keep the public YouTube video under three minutes. Where Kiro contributed real work, describe the specific task, tool version, and resulting change.

## Outstanding release gates

- Publish the approved fixture at the exact pinned revision and configure its public issue identity.
- Repeat the locally verified live fixture and physical teardown checks on the deployed isolated Linux engine.
- Verify the hosted judge gate, quotas, isolation, deployment health, and free access through the judging period.
- Include the documented Kiro CLI 3.8.0 regression test design and verified outcome in the submission.
- Publish the licensed project source and demo, then complete the Devpost submission with the verified links and authorized judge access instructions.
