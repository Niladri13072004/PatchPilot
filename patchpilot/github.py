"""Read-only resolution of public GitHub issues and commit references."""

from dataclasses import dataclass
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener


API_ORIGIN = "https://api.github.com"
REPO_PATH = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}"
ISSUE_URL = re.compile(rf"https://github\.com/({REPO_PATH})/issues/([1-9][0-9]{{0,9}})/?", re.ASCII | re.IGNORECASE)
REPOSITORY_URL = re.compile(rf"https://github\.com/({REPO_PATH})/?", re.ASCII | re.IGNORECASE)
SHA_PATTERN = r"[0-9a-f]{40}"
METADATA_MEDIA_TYPE = "application/vnd.github+json"
SHA_MEDIA_TYPE = "application/vnd.github.sha"
SECRET_PATTERN = re.compile(r"(?:github_pat_|gh[pousr]_|sk-)[A-Za-z0-9_-]{20,}")


class GitHubError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise GitHubError(409, "GITHUB_RESOURCE_MOVED", "Use the issue's current GitHub URL")


@dataclass(frozen=True)
class PublicIssue:
    repository_id: int
    repository: str
    issue_number: int
    issue_url: str
    issue_title: str
    issue_state: str
    target_ref: str
    base_commit_sha: str


@dataclass(frozen=True)
class PublicRepository:
    repository_id: int
    repository: str
    target_ref: str
    base_commit_sha: str


def issue_identity(url: str) -> tuple[str, int]:
    match = ISSUE_URL.fullmatch(url.strip())
    if not match or match[1].split("/")[1] in {".", ".."}:
        raise GitHubError(422, "INVALID_GITHUB_ISSUE_URL", "Enter an HTTPS GitHub issue URL")
    return match[1], int(match[2])


def is_supported_ref(ref: str) -> bool:
    return (
        0 < len(ref) <= 200
        and ref != "@"
        and not ref.startswith("-")
        and not ref.endswith(".")
        and not any(token in ref for token in ("..", "@{"))
        and not re.search(r"[\s\x00-\x1f\x7f~^:?*\[\\]", ref)
        and all(part and not part.startswith(".") and not part.endswith(".lock") for part in ref.split("/"))
    )


def clean_title(title: str) -> str:
    printable = "".join(character if character.isprintable() else " " for character in title)
    return SECRET_PATTERN.sub("[redacted]", " ".join(printable.split()))[:240]


class GitHubClient:
    def issue_details(self, url: str, target_ref: str | None = None) -> dict:
        """Fetch bounded public issue text; this does not authorize execution."""
        issue = self.resolve(url, target_ref)
        path = f"/repos/{issue.repository}/issues/{issue.issue_number}"
        raw = self._read_json(path, "GITHUB_ISSUE_UNAVAILABLE")
        if (raw.get('number') != issue.issue_number or raw.get('repository_url') != API_ORIGIN + f'/repos/{issue.repository}'
                or 'pull_request' in raw):
            raise GitHubError(502, 'GITHUB_RESPONSE_INVALID', 'GitHub returned an inconsistent issue')
        body = raw.get('body') or ''
        if not isinstance(body, str) or len(body.encode('utf-8')) > 128 * 1024:
            raise GitHubError(502, 'GITHUB_RESPONSE_TOO_LARGE', 'Issue body exceeds the intake limit')
        count = raw.get('comments', 0)
        if type(count) is not int or count < 0 or count > 100:
            raise GitHubError(422, 'GITHUB_COMMENTS_LIMIT', 'Issue comments exceed the intake limit')
        try:
            comments = json.loads(self._read(path + '/comments?per_page=100', METADATA_MEDIA_TYPE,
                                             'GITHUB_ISSUE_UNAVAILABLE', limit=512 * 1024))
        except (ValueError, RecursionError):
            raise GitHubError(502, 'GITHUB_RESPONSE_INVALID', 'GitHub returned invalid comments') from None
        if not isinstance(comments, list) or len(comments) != count:
            raise GitHubError(409, 'GITHUB_COMMENTS_CHANGED', 'Issue comments changed or were incomplete; retry')
        texts = []
        for comment in comments:
            if not isinstance(comment, dict) or not isinstance(comment.get('body'), str):
                raise GitHubError(502, 'GITHUB_RESPONSE_INVALID', 'GitHub returned invalid comment content')
            texts.append(SECRET_PATTERN.sub('[redacted]', comment['body']))
        labels = raw.get('labels', [])
        if not isinstance(labels, list) or any(not isinstance(item, dict) or not isinstance(item.get('name'), str) for item in labels):
            raise GitHubError(502, 'GITHUB_RESPONSE_INVALID', 'GitHub returned invalid labels')
        names = sorted({item['name'][:100] for item in labels})
        lowered = {name.casefold() for name in names}
        classification = ('duplicate' if 'duplicate' in lowered or raw.get('state_reason') == 'duplicate' else
                          'bug' if 'bug' in lowered else 'feature_request' if lowered & {'enhancement', 'feature', 'feature request'} else 'unsupported')
        return {'issue': issue, 'body': SECRET_PATTERN.sub('[redacted]', body), 'comments': texts,
                'labels': names, 'classification': classification}

    def resolve_repository(self, url: str, target_ref: str | None = None) -> PublicRepository:
        match = REPOSITORY_URL.fullmatch(url.strip())
        if not match or match[1].split("/")[1] in {".", ".."}:
            raise GitHubError(422, "INVALID_GITHUB_REPOSITORY_URL", "Enter an HTTPS GitHub repository URL")
        requested = match[1]
        if target_ref is not None and not is_supported_ref(target_ref):
            raise GitHubError(422, "INVALID_GITHUB_REF", "Enter a valid Git branch, tag, or commit reference")
        data = self._read_json(f"/repos/{requested}", "GITHUB_REPOSITORY_UNAVAILABLE")
        canonical, repo_id, default = data.get("full_name"), data.get("id"), data.get("default_branch")
        if data.get("private") is not False or data.get("visibility") != "public":
            raise GitHubError(404, "GITHUB_REPOSITORY_UNAVAILABLE", "Public GitHub repository not found")
        if (type(repo_id) is not int or repo_id < 1 or not isinstance(canonical, str)
                or canonical.casefold() != requested.casefold() or not isinstance(default, str)
                or not is_supported_ref(default)):
            raise GitHubError(502, "GITHUB_RESPONSE_INVALID", "GitHub returned invalid repository metadata")
        ref = target_ref or default
        raw = self._read(f"/repos/{canonical}/commits/{quote(ref, safe='')}", SHA_MEDIA_TYPE,
                         "GITHUB_REF_UNAVAILABLE", limit=128).strip()
        if not re.fullmatch(SHA_PATTERN.encode("ascii"), raw):
            raise GitHubError(502, "GITHUB_RESPONSE_INVALID", "GitHub returned an invalid commit SHA")
        return PublicRepository(repo_id, canonical, ref, raw.decode("ascii"))

    def resolve(self, url: str, target_ref: str | None) -> PublicIssue:
        requested_repo, issue_number = issue_identity(url)
        if target_ref is not None and not is_supported_ref(target_ref):
            raise GitHubError(422, "INVALID_GITHUB_REF", "Enter a valid Git branch, tag, or commit reference")

        repository = self._read_json(f"/repos/{requested_repo}", "GITHUB_REPOSITORY_UNAVAILABLE")
        canonical = repository.get("full_name")
        repository_id = repository.get("id")
        default_branch = repository.get("default_branch")
        if repository.get("private") is not False or repository.get("visibility") != "public":
            raise GitHubError(404, "GITHUB_REPOSITORY_UNAVAILABLE", "Public GitHub repository not found")
        if (type(repository_id) is not int or repository_id < 1
                or not isinstance(canonical, str) or canonical.casefold() != requested_repo.casefold()
                or not isinstance(default_branch, str) or not is_supported_ref(default_branch)):
            raise GitHubError(502, "GITHUB_RESPONSE_INVALID", "GitHub returned invalid repository metadata")

        path = f"/repos/{canonical}"
        issue = self._read_json(f"{path}/issues/{issue_number}", "GITHUB_ISSUE_UNAVAILABLE")
        if "pull_request" in issue:
            raise GitHubError(422, "GITHUB_PULL_REQUEST_UNSUPPORTED", "Select a GitHub issue")
        title = issue.get("title")
        state = issue.get("state")
        if (issue.get("repository_url") != API_ORIGIN + path or type(issue.get("number")) is not int
                or issue["number"] != issue_number or not isinstance(title, str) or state not in ("open", "closed")):
            raise GitHubError(502, "GITHUB_RESPONSE_INVALID", "GitHub returned invalid issue metadata")

        ref = default_branch if target_ref is None else target_ref
        raw_sha = self._read(
            f"{path}/commits/{quote(ref, safe='')}", SHA_MEDIA_TYPE, "GITHUB_REF_UNAVAILABLE", limit=128,
        ).strip()
        if not re.fullmatch(SHA_PATTERN.encode("ascii"), raw_sha):
            raise GitHubError(502, "GITHUB_RESPONSE_INVALID", "GitHub returned an invalid commit SHA")
        return PublicIssue(
            repository_id, canonical, issue_number, f"https://github.com/{canonical}/issues/{issue_number}",
            clean_title(title), state, ref, raw_sha.decode("ascii"),
        )

    def _read_json(self, path: str, missing_code: str) -> dict:
        try:
            data = json.loads(self._read(path, METADATA_MEDIA_TYPE, missing_code, limit=1024 * 1024))
        except (ValueError, RecursionError):
            raise GitHubError(502, "GITHUB_RESPONSE_INVALID", "GitHub returned invalid metadata") from None
        if not isinstance(data, dict):
            raise GitHubError(502, "GITHUB_RESPONSE_INVALID", "GitHub returned invalid metadata")
        return data

    def _read(self, path: str, accept: str, missing_code: str, *, limit: int) -> bytes:
        request = Request(API_ORIGIN + path, method="GET", headers={
            "Accept": accept,
            "User-Agent": "PatchPilot-Studio",
            "X-GitHub-Api-Version": "2026-03-10",
        })
        try:
            with build_opener(RejectRedirect()).open(request, timeout=8) as response:
                payload = response.read(limit + 1)
        except HTTPError as error:
            if error.code == 429 or (error.code == 403 and (
                error.headers.get("X-RateLimit-Remaining") == "0" or error.headers.get("Retry-After")
            )):
                raise GitHubError(429, "GITHUB_RATE_LIMITED", "GitHub limited this lookup. Try again later.") from None
            if error.code in (404, 410) or (missing_code == "GITHUB_REF_UNAVAILABLE" and error.code in (409, 422)):
                raise GitHubError(404, missing_code, "GitHub could not resolve the requested public resource") from None
            raise GitHubError(502, "GITHUB_LOOKUP_FAILED", "GitHub rejected this lookup") from None
        except (URLError, TimeoutError, OSError):
            raise GitHubError(502, "GITHUB_UNREACHABLE", "GitHub could not be reached") from None
        if len(payload) > limit:
            raise GitHubError(502, "GITHUB_RESPONSE_TOO_LARGE", "GitHub exceeded the metadata size limit")
        return payload
