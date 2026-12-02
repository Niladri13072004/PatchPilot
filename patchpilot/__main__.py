"""Command-line entry point for the first PatchPilot development milestone."""

import argparse
from pathlib import Path
import sys

from .fixture import PatchRejected, target_symbol
from .fixture_git import BASE_COMMIT, load_revision
from .openrouter import DEFAULT_MODEL, ProviderError, setting
from .repair import repair
from .sandbox import DockerSandbox, SandboxError


def main() -> int:
    parser = argparse.ArgumentParser(description="PatchPilot Studio curated Python repair")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Check local fixture, provider configuration and Docker")
    commands.add_parser("fixture-bundle", help="Export the pinned fixture as a local Git bundle")
    analysis = commands.add_parser("analyze-repository", help="Analyze a local snapshot with Linux filesystem confinement")
    analysis.add_argument("root", type=Path, help="Absolute path to an authorized repository snapshot")
    start = commands.add_parser("repair", help="Run the approved carton-count fixture")
    start.add_argument(
        "--authorize-openrouter", action="store_true",
        help="Allow sending the approved fixture excerpt and baseline observation to OpenRouter",
    )
    args = parser.parse_args()
    state = Path(__file__).resolve().parents[1] / ".patchpilot"
    try:
        if args.command == "analyze-repository":
            import json
            from .ast_engine import analyze_repository
            result = analyze_repository(args.root)
            print(json.dumps(result, ensure_ascii=True, sort_keys=True))
            return 0 if result['status'] == 'ok' else 1
        if args.command == "fixture-bundle":
            bundle = state / "fixtures" / f"cartons-{BASE_COMMIT}.bundle"
            revision = load_revision(bundle_path=bundle)
            print(f"{revision.commit_sha} {bundle}")
            return 0
        if args.command == "doctor":
            revision = load_revision()
            symbol = target_symbol(revision.source)
            print(f"Fixture {symbol['path']} commit {revision.commit_sha}")
            print(f"OpenRouter model {setting('OPENROUTER_MODEL') or DEFAULT_MODEL}")
            key_configured = bool(setting("OPENROUTER_API_KEY"))
            print("OpenRouter key configured" if key_configured else "OpenRouter key missing")
            DockerSandbox(setting("PATCHPILOT_SANDBOX_IMAGE"))
            print("Linux Docker and the pinned Python and Git fixture runtime are ready")
            return 0 if key_configured else 1
        if not args.authorize_openrouter:
            parser.error("repair requires --authorize-openrouter for this fixture")
        sandbox = DockerSandbox(setting("PATCHPILOT_SANDBOX_IMAGE"))
        folder, result = repair(sandbox, state / "runs")
        print(f"{result} {folder / 'report.json'}")
        return 0 if result in {"VERIFIED", "VALIDATED"} else 1
    except (PatchRejected, ProviderError, SandboxError) as error:
        print(f"PatchPilot could not complete the repair: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
