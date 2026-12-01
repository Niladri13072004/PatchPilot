"""Trusted stdin harness for a single bundled carton check inside Linux Docker."""

CHECKOUT_COMMANDS = (
    ("git", "init", "--quiet", "--template=", "--object-format=sha1"),
    ("git", "bundle", "unbundle", "/work/fixture.bundle"),
    ("git", "checkout", "--quiet", "--detach"),
    ("git", "rev-parse", "HEAD"),
    ("git", "status", "--porcelain", "--untracked-files=all"),
)
APPLY_COMMANDS = (
    ("git", "apply", "--check", "--unidiff-zero", "-"),
    ("git", "apply", "--unidiff-zero", "-"),
    ("git", "diff", "--check", "HEAD"),
    ("git", "diff", "--name-only", "HEAD"),
    ("git", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--full-index", "--src-prefix=a/",
     "--dst-prefix=b/", "--unified=3", "HEAD", "--", "cartons.py"),
)

HARNESS = """import base64, hashlib, json, os, subprocess, sys
from pathlib import Path

root = Path('/work/repo')
root.mkdir()
Path('/work/fixture.bundle').write_bytes(base64.b64decode(bundle, validate=True))
git_env = {'PATH': os.environ['PATH'], 'HOME': '/work', 'LC_ALL': 'C',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_ALLOW_PROTOCOL': 'file'}

def git(command, data=None, failure=41):
    result = subprocess.run(command, input=data, stdin=subprocess.DEVNULL if data is None else None,
                            capture_output=True, cwd=root, env=git_env, timeout=12)
    if result.returncode:
        sys.exit(failure)
    return result.stdout

initialize, unbundle, checkout, head, status = checkout_commands
git(initialize)
git(unbundle)
git((*checkout, base_commit))
commit = git(head).decode('ascii').strip()
source_path = root / 'cartons.py'
if (commit != base_commit or git(status) or source_path.is_symlink()
        or hashlib.sha256(source_path.read_bytes()).hexdigest() != baseline_sha256):
    sys.exit(41)

applied = None
if candidate is not None:
    validate, apply, whitespace, paths, diff = apply_commands
    patch_bytes = candidate.encode('utf-8')
    git(validate, patch_bytes, failure=40)
    git(apply, patch_bytes, failure=40)
    git(whitespace, failure=40)
    if git(paths) != b'cartons.py\\n':
        sys.exit(40)
    applied = git(diff).decode('utf-8')
    if applied != expected_diff:
        sys.exit(40)

source = source_path.read_bytes()
source_hash = hashlib.sha256(source).hexdigest()
if source_hash != expected_source_sha256:
    sys.exit(41)
scope = {'__builtins__': {'int': int}}
exec(compile(source, 'cartons.py', 'exec', dont_inherit=True), scope)
try:
    observed = scope['cartons_for'](count, capacity)
except ArithmeticError:
    observed = None
passed = type(observed) is int and observed == expected
if type(observed) is not int or not -1000000 <= observed <= 1000000:
    observed = None
print(json.dumps({'observed': observed, 'commit': commit, 'source_sha256': source_hash,
                  'applied_diff_sha256': hashlib.sha256(applied.encode('utf-8')).hexdigest()
                  if applied is not None else None}))
sys.exit(0 if passed else 1)
"""
