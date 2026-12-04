"""Trusted stdin harness for a single bundled carton check inside Linux Docker."""

CHECKOUT_COMMANDS = (
    ("git", "init", "--quiet", "--template=", "--object-format=sha1"),
    ("git", "bundle", "unbundle", "/work/fixture.bundle"),
    ("git", "checkout", "--quiet", "--detach"),
    ("git", "rev-parse", "HEAD"),
    ("git", "status", "--porcelain", "--untracked-files=all"),
)
APPLY_COMMANDS = (
    ("git", "apply", "--numstat", "-z", "-"),
    ("git", "apply", "--check", "--index", "--unidiff-zero", "-"),
    ("git", "apply", "--index", "--unidiff-zero", "-"),
    ("git", "diff", "--cached", "--check", "HEAD"),
    ("git", "diff", "--cached", "--name-only", "-z", "--no-renames", "HEAD"),
    ("git", "diff", "--cached", "--summary", "--no-renames", "HEAD"),
    ("git", "diff", "--quiet"),
    ("git", "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv", "--full-index",
     "--src-prefix=a/", "--dst-prefix=b/", "--unified=3", "HEAD", "--"),
)

PATCH_WORKSPACE = """import base64, hashlib, json, os, subprocess, sys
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
if commit != base_commit or git(status) or git(('git', 'ls-files', '--others', '--ignored', '--exclude-standard', '-z')):
    sys.exit(41)
"""

APPLY_PATCH = """
applied = None
if candidate is not None:
    numstat, validate, apply, whitespace, paths, summary, clean_index, diff = apply_commands
    patch_bytes = candidate.encode('utf-8')
    if hashlib.sha256(patch_bytes).hexdigest() != candidate_sha256:
        sys.exit(40)
    declared = []
    for entry in git(numstat, patch_bytes, failure=40).split(b'\\0')[:-1]:
        fields = entry.split(b'\\t', 2)
        if len(fields) != 3 or not fields[0].isdigit() or not fields[1].isdigit():
            sys.exit(40)
        declared.append(fields[2])
    permitted = {item.encode('utf-8') for item in allowed_paths}
    if not declared or len(set(declared)) != len(declared) or not set(declared) <= permitted:
        sys.exit(40)
    for path in declared:
        tree = git(('git', 'ls-tree', '-z', 'HEAD', '--', path.decode('utf-8')), failure=40)
        if not tree.startswith((b'100644 blob ', b'100755 blob ')) or not tree.endswith(b'\\t' + path + b'\\0'):
            sys.exit(40)
    git(validate, patch_bytes, failure=40)
    git(apply, patch_bytes, failure=40)
    git(whitespace, failure=40)
    if set(git(paths, failure=40).split(b'\\0')[:-1]) != set(declared) or git(summary, failure=40):
        sys.exit(40)
    git(clean_index, failure=40)
    if git(('git', 'ls-files', '--others', '-z'), failure=40):
        sys.exit(40)
    applied = git(diff).decode('utf-8')
    if not applied or (expected_diff is not None and applied != expected_diff):
        sys.exit(40)
"""

HARNESS = PATCH_WORKSPACE + """
source_path = root / 'cartons.py'
if source_path.is_symlink() or hashlib.sha256(source_path.read_bytes()).hexdigest() != baseline_sha256:
    sys.exit(41)
""" + APPLY_PATCH + """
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
