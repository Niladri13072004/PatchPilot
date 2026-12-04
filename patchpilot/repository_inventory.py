"""Bounded, read-only inventory of an already authorized repository snapshot.

This module does not authorize access: callers must hold and check the worker lease.
"""
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
from time import monotonic
from .project_intelligence import SOURCE_LANGUAGES as LANGUAGES
from .repository_context import doc_kind
from .secure_workspace import WorkspaceAccessUnavailable, open_root, open_beneath, read_regular


@dataclass(frozen=True)
class InventoryLimits:
    max_files: int = 10000
    max_file_bytes: int = 256 * 1024
    max_total_bytes: int = 8 * 1024 * 1024
    max_depth: int = 32
    timeout_seconds: float = 30


EXCLUDED = {'.git', 'node_modules', 'dist', 'build', 'coverage', '.next', '__pycache__', '.cache', '.venv'}
SECRET_NAMES = {'.env', '.npmrc', '.pypirc', '.netrc', 'credentials', 'id_rsa', 'id_ed25519'}
INSTRUCTIONS = {'agents.md', 'contributing.md', 'readme.md'}


class InventoryLimitExceeded(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def inventory(root: Path, *, limits: InventoryLimits = InventoryLimits(), check=lambda: None, secure=True,
              verified_files=None, root_identity=None):
    """Inventory with confined access by default; insecure mode is for trusted input only."""
    root = Path(root)
    if (not root.is_absolute() or (not secure and (verified_files is not None or root_identity is not None
                                                   or root.is_symlink() or not root.is_dir()))
            or any(v <= 0 for v in (limits.max_files, limits.max_file_bytes, limits.max_total_bytes,
                                    limits.max_depth, limits.timeout_seconds))):
        raise ValueError('Invalid analysis root or limits')
    root = root.absolute()
    root_fd = open_root(root) if secure else None
    start = monotonic()
    entries, texts = [], {}
    total = 0
    count = 0
    visited = 0

    def checkpoint():
        check()
        if monotonic() - start > limits.timeout_seconds:
            raise InventoryLimitExceeded('inventory_timeout', 'Repository inventory timed out')

    def walk(directory, depth, relative='.'):
        nonlocal total, count, visited
        checkpoint()
        handle = open_beneath(root_fd, relative, os.O_RDONLY | os.O_DIRECTORY) if secure else None
        try:
            with os.scandir(handle if secure else directory) as scan:
                children = []
                for item in scan:
                    checkpoint()
                    visited += 1
                    if visited > limits.max_files * 3 + 1:
                        raise InventoryLimitExceeded('directory_entry_limit', 'Repository exceeds directory entry limit')
                    children.append(item)
                children.sort(key=lambda item: item.name)
        finally:
            if handle is not None:
                os.close(handle)
        for child in children:
            checkpoint()
            path = directory / child.name if secure else Path(child.path)
            name = path.relative_to(root).as_posix()
            is_junction = False if secure else getattr(os.path, 'isjunction', lambda _: False)(path)
            if secure:
                # Metadata is fetched through a newly confined handle below.
                try:
                    item_fd = open_beneath(root_fd, name, os.O_PATH)
                    try:
                        metadata = os.fstat(item_fd)
                    finally:
                        os.close(item_fd)
                except WorkspaceAccessUnavailable:
                    raise
                except OSError:
                    entries.append({'path': name, 'skipped': 'unsafe_or_changed'})
                    continue
                import stat
                if stat.S_ISLNK(metadata.st_mode):
                    entries.append({'path': name, 'skipped': 'link'})
                    continue
                is_directory, is_file = stat.S_ISDIR(metadata.st_mode), stat.S_ISREG(metadata.st_mode)
            else:
                is_directory, is_file = child.is_dir(follow_symlinks=False), child.is_file(follow_symlinks=False)
            if (not secure and child.is_symlink()) or is_junction:
                entries.append({'path': name, 'skipped': 'link'})
                continue
            if is_directory:
                if child.name.lower() in EXCLUDED:
                    entries.append({'path': name, 'skipped': 'excluded_directory'})
                elif depth >= limits.max_depth:
                    entries.append({'path': name, 'skipped': 'depth_limit'})
                else:
                    walk(path, depth + 1, name)
                continue
            if not is_file:
                entries.append({'path': name, 'skipped': 'special_file'})
                continue
            count += 1
            if count > limits.max_files:
                raise InventoryLimitExceeded('inventory_file_limit', 'Repository exceeds inventory file count limit')
            ext = path.suffix.lower()
            lower = child.name.lower()
            test = (lower.startswith('test_') or lower.endswith('_test.py') or
                    (ext in LANGUAGES and path.stem.lower().endswith(('.test', '.spec'))) or '__tests__' in path.parts)
            config = lower in {'package.json', 'tsconfig.json', 'dockerfile', 'pyproject.toml'} or lower.endswith('.config.js')
            document = doc_kind(name)
            instruction = lower in INSTRUCTIONS or document == 'repository_instructions'
            category = ('test' if test else 'instruction' if instruction else 'configuration' if config
                        else 'source' if ext in LANGUAGES else 'documentation' if document or ext in {'.md', '.rst', '.txt'}
                        else 'asset')
            size = metadata.st_size if secure else child.stat(follow_symlinks=False).st_size
            entry = {'path': name, 'size': size, 'extension': ext, 'language': LANGUAGES.get(ext),
                     'category': category, 'is_test': test, 'is_config': config,
                     'is_instruction': instruction, 'skipped': None}
            entries.append(entry)
            if lower in SECRET_NAMES or lower.startswith('.env.') or ext in {'.pem', '.key', '.p12', '.pfx'}:
                entry['skipped'] = 'sensitive_filename'
                continue
            if category == 'asset':
                entry['skipped'] = 'unsupported_file_type'
                continue
            if size > limits.max_file_bytes:
                entry['skipped'] = 'file_size_limit'
                continue
            if total + size > limits.max_total_bytes:
                entry['skipped'] = 'total_bytes_limit'
                continue
            # Open without following links where supported; recheck identity after opening.
            if secure:
                raw = read_regular(root_fd, name, limits.max_file_bytes)
            else:
                flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
                before = os.stat(path, follow_symlinks=False)
                fd = os.open(path, flags)
                with os.fdopen(fd, 'rb') as stream:
                    after = os.fstat(stream.fileno())
                    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino) or path.is_symlink():
                        raise ValueError('Repository file changed during inventory')
                    raw = stream.read(limits.max_file_bytes + 1)
            if len(raw) != size:
                raise ValueError('Repository file changed during inventory')
            if verified_files is not None and verified_files.get(name) != sha256(raw).hexdigest():
                raise ValueError('Workspace file differs from verified snapshot')
            total += len(raw)
            if b'\0' in raw:
                entry['skipped'] = 'binary'
                continue
            try:
                texts[name] = raw.decode('utf-8')
            except UnicodeDecodeError:
                entry['skipped'] = 'non_utf8'
        checkpoint()

    try:
        if root_identity is not None:
            info = os.fstat(root_fd)
            if (info.st_dev, info.st_ino) != root_identity:
                raise ValueError('Workspace root differs from verified snapshot')
        walk(root, 0)
    except InventoryLimitExceeded as error:
        error.inventory = {'files': entries, 'analyzed_bytes': total, 'file_count': count}
        raise
    finally:
        if root_fd is not None:
            os.close(root_fd)
    return {'files': entries, 'analyzed_bytes': total, 'file_count': count}, texts
