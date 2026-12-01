"""Materialize and read the approved fixture as an actual Git commit."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .fixture import TARGET, PatchRejected, canonical_json, load_fixture, sha256


BASE_COMMIT = "15bb1b37c8ce88ddbc9b5e016ff4c79736528227"
FIXTURE_IDENTITY = "PatchPilot Fixture <fixture@patchpilot.invalid> 1795977000 +0530"


@dataclass(frozen=True)
class FixtureRevision:
    source: str
    profile: dict
    snapshot_sha256: str
    commit_sha: str
    bundle: bytes


def load_revision(*, bundle_path: Path | None = None) -> FixtureRevision:
    source, profile, snapshot = load_fixture()
    git = shutil.which("git")
    if git is None:
        raise PatchRejected("Git is required to materialize the approved fixture")

    env = {
        name: value for name, value in os.environ.items()
        if not name.upper().startswith("GIT_") and name.upper() not in {"OPENROUTER_API_KEY", "OPENAI_API_KEY"}
    }
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    with TemporaryDirectory(prefix="patchpilot-fixture-") as directory:
        def run(*args: str, data: bytes | None = None) -> bytes:
            try:
                result = subprocess.run(
                    [git, *args], cwd=directory, env=env, input=data, capture_output=True, timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise PatchRejected("Git could not materialize the fixture") from None
            if result.returncode:
                raise PatchRejected(f"Git fixture operation failed: {args[0]}")
            return result.stdout

        run("init", "--bare", "--quiet", "--template=", "--object-format=sha1", "--initial-branch=main")
        tree_entries = []
        files = {TARGET: source.encode("utf-8"), "checks.json": (canonical_json(profile) + "\n").encode("utf-8")}
        for name, content in files.items():
            blob = run("hash-object", "-w", "--stdin", data=content).strip()
            tree_entries.append(b"100644 blob " + blob + b"\t" + name.encode("ascii") + b"\n")
        tree = run("mktree", data=b"".join(tree_entries)).decode("ascii").strip()
        commit_payload = (
            f"tree {tree}\nauthor {FIXTURE_IDENTITY}\ncommitter {FIXTURE_IDENTITY}\n"
            "\nPin the PatchPilot carton fixture\n"
        ).encode("ascii")
        commit = run("hash-object", "-t", "commit", "-w", "--stdin", data=commit_payload).decode("ascii").strip()
        if commit != BASE_COMMIT:
            raise PatchRejected("Git fixture does not match the approved base commit")

        pinned_source = run("cat-file", "blob", f"{commit}:{TARGET}").decode("utf-8")
        pinned_profile = json.loads(run("cat-file", "blob", f"{commit}:checks.json"))
        if sha256(canonical_json({TARGET: pinned_source, "checks.json": pinned_profile})) != snapshot:
            raise PatchRejected("Git fixture content does not match the approved snapshot")

        run("update-ref", "refs/heads/main", commit)
        run("bundle", "create", "fixture.bundle", "refs/heads/main")
        bundle = (Path(directory) / "fixture.bundle").read_bytes()
    if bundle_path is not None:
        bundle_path.parent.mkdir(parents=True, exist_ok=True)
        bundle_path.write_bytes(bundle)
    return FixtureRevision(pinned_source, pinned_profile, snapshot, commit, bundle)
