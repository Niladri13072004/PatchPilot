"""Prepare bounded, non-executable GitHub source snapshots for trusted callers."""

from dataclasses import asdict
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
from threading import Event
from time import monotonic
from urllib.parse import quote
from urllib.request import Request, build_opener
from uuid import UUID

from .github import GitHubClient, PublicRepository, RejectRedirect
from .secure_workspace import open_root, read_regular


class WorkspaceError(RuntimeError):
    pass


def _relative_parts(name):
    parts = name.split("/")
    if (not name or len(parts) > 64 or any(
            part in {"", ".", ".."} or part.casefold() == ".git" or
            len(os.fsencode(part)) > 255 or part.endswith((".", " ")) or
            re.search(r'[\\:\x00-\x1f<>|"?*]', part) or
            re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?", part)
            for part in parts)):
        raise WorkspaceError("Workspace contains an unsafe path")
    return parts


def _plain_directory(path):
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


@contextmanager
def workspace_lock(root: Path, session_id: UUID, attempt_id: UUID):
    """A process-held lock survives threads and is released by the OS after a crash."""
    lock_dir = root / ".locks"
    lock_dir.mkdir(exist_ok=True)
    if not _plain_directory(lock_dir) or lock_dir.resolve().parent != root:
        raise WorkspaceError("Workspace lock directory is unsafe")
    lock_path = lock_dir / f"{session_id.hex}-{attempt_id.hex}.lock"
    if lock_path.is_symlink():
        raise WorkspaceError("Workspace lock is unsafe")
    with lock_path.open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise WorkspaceError("Workspace is in use") from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def read_pinned_source(repository, name, limit, *, lease_check):
    """Read bounded GitHub source bytes as data at an immutable revision."""
    _relative_parts(name)
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", repository.repository)
            or not re.fullmatch(r"[0-9a-f]{40}", repository.base_commit_sha)):
        raise WorkspaceError('Invalid pinned source target')
    lease_check()
    url = f'https://raw.githubusercontent.com/{repository.repository}/{repository.base_commit_sha}/{quote(name)}'
    request = Request(url, headers={"User-Agent": "PatchPilot-Studio"})
    with build_opener(RejectRedirect()).open(request, timeout=12) as response:
        source = response.read(limit + 1)
    if not source or len(source) > limit:
        raise WorkspaceError("Pinned source size is outside the permitted range")
    lease_check()
    return source


class WorkspaceManager:
    """Use a dedicated storage root. Callers must retain the job lease during use."""

    def __init__(self, root: Path | None = None, *, max_bytes: int = 100 * 1024 * 1024,
                 max_files: int = 10000, timeout: int = 120):
        if root is None:
            configured = os.environ.get("PATCHPILOT_WORKSPACE_ROOT", "").strip()
            root = Path(configured) if configured else Path.home() / ".patchpilot" / "workspaces"
        if not root.is_absolute() or root.is_symlink():
            raise WorkspaceError("Workspace root must be an absolute directory, not a symbolic link")
        if min(max_bytes, max_files, timeout) <= 0:
            raise WorkspaceError("Workspace limits must be positive")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _plain_directory(root):
            raise WorkspaceError("Workspace root must be an ordinary directory")
        self.root = root.resolve(strict=True)
        if not self.root.is_dir() or self.root == Path(self.root.anchor):
            raise WorkspaceError("Workspace root must be a dedicated directory")
        if os.name == "posix":
            info = self.root.stat()
            if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise WorkspaceError("Workspace root must be owned by the worker and not writable by others")
        self.max_bytes, self.max_files, self.timeout = max_bytes, max_files, timeout

    def _path(self, session_id: UUID, attempt_id: UUID) -> Path:
        if not isinstance(session_id, UUID) or not isinstance(attempt_id, UUID):
            raise WorkspaceError("Session and attempt must be UUIDs")
        return self.root / f"patchpilot-{session_id.hex}-{attempt_id.hex}"

    def _ownership(self, path):
        return self.root / ".locks" / (path.name + ".owner")

    def _create(self, path, marker):
        # The exclusive ownership record survives interrupted creation or partial deletion.
        if os.path.lexists(path):
            raise WorkspaceError("Workspace already exists")
        self._ownership(path).mkdir(mode=0o700)
        path.mkdir(mode=0o700)
        with (path / "identity.json").open("x", encoding="utf-8") as handle:
            json.dump(marker, handle)

    @staticmethod
    def _snapshot(source, verified_files):
        info = source.stat(follow_symlinks=False)
        return {"path": str(source), "verified_files": verified_files,
                "root_identity": (info.st_dev, info.st_ino)}

    def prepare(self, session_id: UUID, attempt_id: UUID, repository: PublicRepository,
                *, cancelled: Event | None = None, lease_check=None) -> dict:
        with workspace_lock(self.root, session_id, attempt_id):
            return self._prepare(session_id, attempt_id, repository, cancelled=cancelled, lease_check=lease_check)

    def _prepare_pinned_file(self, session_id, attempt_id, repository, *, name, blob_sha, lease_check):
        """Materialize one trusted policy-selected blob without a full repository checkout."""
        parts = _relative_parts(name)
        limit = min(self.max_bytes, 2 * 1024 * 1024)
        source = read_pinned_source(repository, name, limit, lease_check=lease_check)
        oid = hashlib.sha1(f'blob {len(source)}\0'.encode() + source, usedforsecurity=False).hexdigest()
        if oid != blob_sha:
            raise WorkspaceError('Pinned Git blob does not match')
        path = self._path(session_id, attempt_id)
        marker = {'session_id': session_id.hex, 'attempt_id': attempt_id.hex, **asdict(repository)}
        self._create(path, marker)
        root = path / 'source'
        target = root.joinpath(*parts)
        target.parent.mkdir(parents=True)
        with target.open('xb') as handle:
            handle.write(source)
        digest = hashlib.sha256(source).hexdigest()
        return {**marker, **self._snapshot(root, {name: digest}), 'file_count': 1, 'bytes': len(source),
                'scope': {'kind': 'pinned_file', 'path': name, 'git_blob_sha': oid,
                          'source_sha256': digest}}

    def _prepare(self, session_id: UUID, attempt_id: UUID, repository: PublicRepository,
                 *, cancelled: Event | None = None, lease_check=None) -> dict:
        if (not isinstance(repository, PublicRepository) or repository.repository_id < 1
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", repository.repository)
                or not re.fullmatch(r"[0-9a-f]{40}", repository.base_commit_sha)):
            raise WorkspaceError("Invalid immutable repository identity")
        path = self._path(session_id, attempt_id)
        if shutil.disk_usage(self.root).free < self.max_bytes * 2:
            raise WorkspaceError("Insufficient free space for the configured workspace limit")
        marker = {"session_id": session_id.hex, "attempt_id": attempt_id.hex, **asdict(repository)}
        self._create(path, marker)
        started = monotonic()

        def check():
            if lease_check is not None:
                lease_check()
            if cancelled is not None and cancelled.is_set():
                raise WorkspaceError("Workspace preparation cancelled")
            if monotonic() - started > self.timeout:
                raise WorkspaceError("Workspace preparation timed out")

        try:
            check()
            client = GitHubClient()
            commit = client._read_json(f"/repos/{repository.repository}/git/commits/{repository.base_commit_sha}",
                                       "GITHUB_COMMIT_UNAVAILABLE")
            check()
            tree_sha = commit.get("tree", {}).get("sha")
            if commit.get("sha") != repository.base_commit_sha or not re.fullmatch(r"[0-9a-f]{40}", str(tree_sha)):
                raise WorkspaceError("GitHub returned an invalid commit identity")
            tree = client._read_json(f"/repos/{repository.repository}/git/trees/{tree_sha}?recursive=1",
                                     "GITHUB_COMMIT_UNAVAILABLE")
            check()
            if tree.get("sha") != tree_sha:
                raise WorkspaceError("GitHub commit and tree identity differ")
            entries = tree.get("tree")
            if tree.get("truncated") is not False or not isinstance(entries, list):
                raise WorkspaceError("GitHub returned an incomplete repository tree")
            expected = {}
            for entry in entries:
                if entry.get("type") == "tree":
                    continue
                if entry.get("type") != "blob" or entry.get("mode") not in {"100644", "100755"}:
                    raise WorkspaceError("Repository contains unsupported links or submodules")
                name, blob, size = entry.get("path"), entry.get("sha"), entry.get("size")
                if (not isinstance(name, str) or not re.fullmatch(r"[0-9a-f]{40}", str(blob))
                        or type(size) is not int or size < 0 or name in expected):
                    raise WorkspaceError("GitHub returned an invalid tree entry")
                _relative_parts(name)
                expected[name] = (blob, size)
            if len(expected) > self.max_files or sum(size for _, size in expected.values()) > self.max_bytes:
                raise WorkspaceError("Repository exceeds workspace limits")
            check()
            archive = path / "archive.tar.gz"
            url = f"https://codeload.github.com/{repository.repository}/tar.gz/{repository.base_commit_sha}"
            request = Request(url, headers={"User-Agent": "PatchPilot-Studio"})
            with build_opener(RejectRedirect()).open(request, timeout=min(self.timeout, 30)) as response, archive.open("xb") as out:
                total = 0
                while chunk := response.read(65536):
                    check()
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise WorkspaceError("Compressed repository exceeds workspace limit")
                    out.write(chunk)
            source = path / "source"
            source.mkdir(mode=0o700)
            verified, folded = {}, set()
            with tarfile.open(archive, "r:gz") as tar:
                member_count = 0
                for member in tar:
                    check()
                    member_count += 1
                    if member_count > self.max_files * 3 + 1:
                        raise WorkspaceError("Archive exceeds the entry limit")
                    parts = _relative_parts(member.name.removesuffix("/") if member.isdir() else member.name)
                    if len(parts) == 1 and member.isdir():
                        continue
                    if len(parts) < 2:
                        raise WorkspaceError("Archive contains an unsafe path")
                    name = "/".join(parts[1:])
                    if member.isdir():
                        continue
                    if not member.isfile() or name not in expected or name.casefold() in folded:
                        raise WorkspaceError("Archive contains an unexpected file or link")
                    blob, size = expected[name]
                    if member.size != size:
                        raise WorkspaceError("Archive file size differs from the pinned tree")
                    destination = source.joinpath(*parts[1:])
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    digest = hashlib.sha1(f"blob {size}\0".encode(), usedforsecurity=False)
                    content_digest = hashlib.sha256()
                    with tar.extractfile(member) as incoming, destination.open("xb") as out:
                        while chunk := incoming.read(65536):
                            check()
                            digest.update(chunk)
                            content_digest.update(chunk)
                            out.write(chunk)
                    if digest.hexdigest() != blob:
                        raise WorkspaceError("Archive content differs from the pinned tree")
                    verified[name] = content_digest.hexdigest()
                    folded.add(name.casefold())
            if verified.keys() != expected.keys():
                raise WorkspaceError("Archive is missing files from the pinned tree")
            check()
            archive.unlink()
            return {**marker, **self._snapshot(source, verified), "file_count": len(verified),
                    "bytes": sum(size for _, size in expected.values())}
        except BaseException:
            # Revoked workers leave partial files for the fenced recovery path.
            if lease_check is not None:
                lease_check()
            self._cleanup(session_id, attempt_id)
            raise

    def cleanup(self, session_id: UUID, attempt_id: UUID) -> None:
        with workspace_lock(self.root, session_id, attempt_id):
            self._cleanup(session_id, attempt_id)

    def _cleanup(self, session_id: UUID, attempt_id: UUID) -> None:
        path = self._path(session_id, attempt_id)
        owner = self._ownership(path)
        if os.path.lexists(owner) and not _plain_directory(owner):
            raise WorkspaceError("Workspace ownership record is unsafe")
        if not os.path.lexists(path):
            if owner.exists():
                owner.rmdir()
            return
        if not _plain_directory(path) or path.resolve().parent != self.root:
            raise WorkspaceError("Workspace path is unsafe")
        root_fd = open_root(self.root) if shutil.rmtree.avoids_symlink_attacks and os.name == "posix" else None
        try:
            if not owner.exists():
                self._validate_legacy_owner(path, root_fd, session_id, attempt_id)
            if root_fd is not None:
                shutil.rmtree(path.name, dir_fd=root_fd)
            elif os.name == "nt":
                # Windows workspaces are worker-owned and only contain regular archive files.
                shutil.rmtree(path)
            else:
                raise WorkspaceError("Confined workspace cleanup is unavailable")
        finally:
            if root_fd is not None:
                os.close(root_fd)
        if os.path.lexists(path):
            raise WorkspaceError("Workspace cleanup could not be verified")
        if owner.exists():
            owner.rmdir()

    def _validate_legacy_owner(self, path, root_fd, session_id, attempt_id):
        marker = path / "identity.json"
        try:
            if root_fd is not None:
                content = read_regular(root_fd, f"{path.name}/identity.json", 4096)
            else:
                info = marker.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                    raise ValueError("Unsafe legacy identity")
                with marker.open("rb") as handle:
                    content = handle.read(4097)
            identity = json.loads(content) if len(content) <= 4096 else None
        except (ValueError, OSError):
            raise WorkspaceError("Workspace ownership marker is missing or invalid") from None
        if not isinstance(identity, dict) or (identity.get("session_id"), identity.get("attempt_id")) != (
                session_id.hex, attempt_id.hex):
            raise WorkspaceError("Workspace ownership does not match")
