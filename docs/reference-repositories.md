# GitHub reference repositories

Section 3 of the specification sets the reference and license boundaries. PatchPilot's fixture runner, repository lookup, and verification logic are original implementations.

| Reference | How it informs PatchPilot |
|---|---|
| [Mainplane](https://github.com/mainplane-ai/mainplane) | Separate trusted coordination from execution and carry explicit run state. Durable session ownership is still pending. |
| [SWE-agent](https://github.com/SWE-agent/SWE-agent) | Use explicit steps and recorded observations. The fixture report captures separate baseline, candidate, and regression results. |
| [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) | Keep the first issue-to-patch loop small. PatchPilot runs one approved fixture with a bounded structured model request. |
| [OpenHands](https://github.com/OpenHands/OpenHands) | Put execution behind a runtime boundary. PatchPilot keeps provider calls and verdict computation in the controller and evaluates checks in Docker. |
| [AutoCodeRover](https://github.com/AutoCodeRoverSG/auto-code-rover) | Research reference for source-aware localization. PatchPilot's Python AST inspection is independently implemented. |
| [Aider](https://github.com/Aider-AI/aider) | Give the model compact, relevant source context. The first fixture report includes the located Python symbol and source range. |
| [SWE-bench](https://github.com/SWE-bench/SWE-bench) | Evaluate a patch against a pinned base and preserve the evidence. The runner verifies the same issue-specific check before and after the candidate. |
| [Autonomous Bug Reproducer](https://github.com/DanieleSuppo/autonomous-bug-reproducer) | Keep reproduction distinct from repair. The fixture captures the baseline observation before asking OpenRouter for a candidate. |

No source code or benchmark dataset from these repositories is incorporated.
