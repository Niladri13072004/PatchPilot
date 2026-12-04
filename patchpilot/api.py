"""Local control plane for GitHub preflight and confirmed repair intake."""

import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
from ipaddress import ip_address
import os
import json
import re
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool

from .access import COOKIE_NAME, VISITOR_TTL, JudgeAccess
from .fixture import APPROVED_SNAPSHOT, canonical_json, sha256
from .fixture_git import BASE_COMMIT
from .github import SHA_PATTERN, GitHubClient, GitHubError, PublicIssue
from .intake_store import PREVIEW_TTL, IntakeError, IntakeStore, database_engine
from .localization import module_navigation, search_symbols
from .openrouter import DEFAULT_MODEL, setting
from . import proposal
from .proposal_store import ProposalStore
from .repair_target import repair_target
from . import reproduction as issue2364
from .sandbox import IMAGE_PATTERN
from .worker_store import WorkerStore


Mode = Literal["LOCAL_SELF_HOSTED", "HOSTED_ALLOWLIST"]
LOCAL_HOSTS = ["127.0.0.1", "localhost"]
LOCAL_PRINCIPAL = "local-operator"
LOCAL_FIXTURE = PublicIssue(
    -1, "bundled/cartons", 1, "/local-fixture", "A partially filled carton is omitted",
    "open", "bundled", BASE_COMMIT,
)


class PreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issue_url: str = Field(max_length=500)
    target_ref: str | None = Field(default=None, max_length=200)


class ApprovedFixture(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    repository_id: int = Field(gt=0, strict=True)
    issue_number: int = Field(gt=0, strict=True)
    base_commit_sha: str = Field(pattern=rf"^{SHA_PATTERN}$")
    sandbox_image_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")

    @field_validator("base_commit_sha")
    @classmethod
    def require_carton_commit(cls, value: str) -> str:
        if value != BASE_COMMIT:
            raise ValueError("The carton fixture must use its pinned Git commit")
        return value


class PreviewPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    mode: Mode = "LOCAL_SELF_HOSTED"
    approved_fixture: ApprovedFixture | None = None

    def denial_code(self, issue: PublicIssue) -> str | None:
        fixture = self.approved_fixture
        if fixture is None:
            return "NO_APPROVED_FIXTURE"
        if (fixture.repository_id, fixture.issue_number) != (issue.repository_id, issue.issue_number):
            return "ISSUE_NOT_APPROVED"
        if fixture.base_commit_sha != issue.base_commit_sha:
            return "REVISION_NOT_APPROVED"
        return None


class SandboxPreview(BaseModel):
    test_profile: Literal["cartons-v1"] = "cartons-v1"
    fixture_snapshot_sha256: str = APPROVED_SNAPSHOT
    sandbox_image_digest: str


class ProviderDisclosure(BaseModel):
    provider: Literal["OpenRouter"] = "OpenRouter"
    model: str
    payload: Literal["Approved fixture excerpt and baseline observation"] = "Approved fixture excerpt and baseline observation"
    requires_zero_data_retention: Literal[True] = True
    denies_provider_data_collection: Literal[True] = True


class PreflightResponse(BaseModel):
    target_id: str
    preflight_id: UUID
    repository_id: int
    repository: str
    issue_number: int
    issue_url: str
    issue_title: str
    issue_state: str
    target_ref: str
    base_commit_sha: str
    mode: Mode
    eligible: bool
    denial_code: str | None
    authorization_available: bool
    execution_available: bool = False
    execution_blocker: str | None
    sandbox_policy: SandboxPreview | None
    provider_disclosure: ProviderDisclosure
    expires_at: datetime


class RepairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preflight_id: UUID
    confirmed_base_commit_sha: str = Field(pattern=rf"^{SHA_PATTERN}$")
    authorize_execution: StrictBool


class ReproductionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed_base_commit_sha: Literal[issue2364.BASE_SHA]
    authorize_execution: StrictBool
    authorize_static_analysis: StrictBool = False
    retry_of: UUID | None = None


class ProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    authorize_provider: StrictBool
    policy_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    previous_version: int | None = Field(default=None, strict=True, ge=1, le=proposal.MAX_VERSIONS)


class JudgeCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=300)


class RepairTarget(BaseModel):
    target_id: str
    repository_id: int
    repository: str
    issue_number: int
    issue_url: str
    target_ref: str
    base_commit_sha: str


class RepairSummary(BaseModel):
    session_id: UUID
    status: str
    target: RepairTarget
    issue_title: str


class RepairHistory(BaseModel):
    sessions: list[RepairSummary]
    next_offset: int | None


class RepairSnapshot(RepairSummary):
    base_commit_sha: str
    event_sequence: int
    verdict: str | None = None
    reason: str | None = None
    report: dict | None = None
    expires_at: datetime | None = None
    last_event_sequence: int | None = None
    prior_session_id: UUID | None = None
    history_expired: bool = False
    diff_expired: bool = False
    reproduction: dict | None = None
    analysis: dict | None = None


ExpectedTarget = Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")]


def load_policy() -> PreviewPolicy:
    raw = os.environ.get("PATCHPILOT_APPROVED_FIXTURE", "").strip()
    return PreviewPolicy(
        mode=os.environ.get("PATCHPILOT_MODE", "LOCAL_SELF_HOSTED"),
        approved_fixture=ApprovedFixture.model_validate_json(raw) if raw else None,
    )


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message}},
        headers={"Cache-Control": "no-store"},
    )


def require_local(request: Request) -> None:
    try:
        if request.client is not None and ip_address(request.client.host).is_loopback:
            return
    except ValueError:
        pass
    raise IntakeError(403, "PREFLIGHT_LOCAL_ONLY", "This development service only accepts loopback clients")


def create_app(
    client: GitHubClient | None = None, policy: PreviewPolicy | None = None, store: IntakeStore | None = None,
) -> FastAPI:
    github = client if client is not None else GitHubClient()
    current_policy = policy if policy is not None else load_policy()
    judge = JudgeAccess(os.environ.get("PATCHPILOT_JUDGE_CODE", ""), os.environ.get("PATCHPILOT_VISITOR_SIGNING_KEY", "")) \
        if current_policy.mode == "HOSTED_ALLOWLIST" else None
    provider = ProviderDisclosure(model=setting("OPENROUTER_MODEL") or DEFAULT_MODEL)
    raw_url = os.environ.get("DATABASE_URL", "").strip()
    if store is None and raw_url:
        store = WorkerStore(database_engine(raw_url))
    fixture = current_policy.approved_fixture
    sandbox = SandboxPreview(sandbox_image_digest=fixture.sandbox_image_digest) if fixture is not None else None
    worker_store = store if isinstance(store, WorkerStore) else None
    local_image = setting("PATCHPILOT_SANDBOX_IMAGE")
    local_sandbox = None
    if (current_policy.mode == "LOCAL_SELF_HOSTED" and os.environ.get("PATCHPILOT_LOCAL_FIXTURE") == "1"
            and worker_store is not None and re.fullmatch(IMAGE_PATTERN, local_image)):
        local_sandbox = SandboxPreview(sandbox_image_digest=local_image.rsplit("@", 1)[-1])
    policy_hash = sha256(canonical_json({
        "policy": current_policy.model_dump(mode="json"),
        "sandbox": sandbox.model_dump(mode="json") if sandbox is not None else None,
        "local_sandbox": local_sandbox.model_dump(mode="json") if local_sandbox else None,
    }))
    provider_data = provider.model_dump(mode="json")
    provider_hash = sha256(canonical_json(provider_data))
    app = FastAPI(title="PatchPilot Studio", version="0.1.0", redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)

    def principal(request: Request) -> str:
        require_local(request)
        if request.method != "GET" and request.headers.get("sec-fetch-site") == "cross-site":
            raise IntakeError(403, "CROSS_SITE_REQUEST", "Open PatchPilot Studio to make this request")
        if judge is None:
            return LOCAL_PRINCIPAL
        visitor = judge.principal(request.cookies.get(COOKIE_NAME, ""))
        if visitor is None:
            raise IntakeError(401, "JUDGE_ACCESS_REQUIRED", "Enter the judge access code")
        return visitor

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError) -> JSONResponse:
        if request.url.path.startswith("/api/v1/repairs"):
            return error_response(422, "INVALID_REPAIR_REQUEST", "Check the repair request fields")
        return error_response(422, "INVALID_PREFLIGHT_REQUEST", "Enter an issue URL and an optional target ref")

    @app.exception_handler(GitHubError)
    async def github_error(request: Request, error: GitHubError) -> JSONResponse:
        return error_response(error.status, error.code, str(error))

    @app.exception_handler(IntakeError)
    async def intake_error(request: Request, error: IntakeError) -> JSONResponse:
        return error_response(error.status, error.code, str(error))

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, error: SQLAlchemyError) -> JSONResponse:
        return error_response(503, "REPAIR_STORAGE_UNAVAILABLE", "Repair storage is unavailable")

    def save_preview(issue: PublicIssue, denial, available_sandbox, response: Response, owner: str) -> PreflightResponse:
        preflight_id = uuid4()
        if store is None:
            expires = datetime.now(UTC) + PREVIEW_TTL
        else:
            expires = store.save_preflight({
                "id": preflight_id, "principal_id": owner,
                "github_repository_id": issue.repository_id, "repository": issue.repository,
                "issue_number": issue.issue_number, "issue_url": issue.issue_url, "issue_title": issue.issue_title,
                "target_ref": issue.target_ref, "base_commit_sha": issue.base_commit_sha, "mode": current_policy.mode,
                "denial_code": denial, "policy_sha256": policy_hash, "provider_disclosure_sha256": provider_hash,
            })
        response.headers["Cache-Control"] = "no-store"
        can_execute = worker_store is not None and denial is None
        target = repair_target(issue.repository_id, issue.repository, issue.issue_number, issue.issue_url,
                               issue.target_ref, issue.base_commit_sha)
        return PreflightResponse(
            preflight_id=preflight_id, target_id=target["target_id"], **asdict(issue), mode=current_policy.mode,
            eligible=denial is None, denial_code=denial,
            authorization_available=store is not None and denial is None,
            execution_available=can_execute,
            execution_blocker=denial or (None if can_execute else (
                "REPAIR_QUEUE_NOT_ENABLED" if store is None else "REPAIR_WORKER_NOT_ENABLED"
            )),
            sandbox_policy=available_sandbox if denial is None else None,
            provider_disclosure=provider, expires_at=expires,
        )

    @app.post("/api/v1/issue-preflights")
    def preflight(payload: PreflightRequest, request: Request, response: Response) -> PreflightResponse:
        owner = principal(request)
        if judge:
            judge.limit(judge.preflight_window, 60)
        issue = github.resolve(payload.issue_url, payload.target_ref)
        return save_preview(issue, current_policy.denial_code(issue), sandbox, response, owner)

    @app.get("/api/v1/configuration")
    def configuration(request: Request, response: Response) -> dict:
        require_local(request)
        response.headers["Cache-Control"] = "no-store"
        return {"mode": current_policy.mode, "local_fixture": local_sandbox is not None,
                "history_available": worker_store is not None,
                "gate_required": judge is not None and judge.principal(request.cookies.get(COOKIE_NAME, "")) is None}

    @app.post("/api/v1/judge-access")
    def judge_access(payload: JudgeCode, request: Request, response: Response) -> dict:
        require_local(request)
        if judge is None:
            raise IntakeError(404, "JUDGE_GATE_UNAVAILABLE", "Judge access applies to the hosted instance")
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise IntakeError(403, "CROSS_SITE_REQUEST", "Open PatchPilot Studio to enter the access code")
        current = request.cookies.get(COOKIE_NAME, "")
        cookie = current if judge.principal(current) else judge.sign_in(payload.code)
        response.set_cookie(COOKIE_NAME, cookie, max_age=VISITOR_TTL, httponly=True, secure=True, samesite="strict")
        response.headers["Cache-Control"] = "no-store"
        return {"access": "granted"}

    @app.post("/api/v1/local-fixture-preflight")
    def local_fixture_preview(request: Request, response: Response) -> PreflightResponse:
        require_local(request)
        if local_sandbox is None:
            raise IntakeError(404, "LOCAL_FIXTURE_UNAVAILABLE", "The bundled development fixture is not enabled")
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise IntakeError(403, "CROSS_SITE_REQUEST", "Open the fixture from PatchPilot Studio")
        return save_preview(LOCAL_FIXTURE, None, local_sandbox, response, LOCAL_PRINCIPAL)

    if store is not None:
        def confirm(
            payload: RepairRequest, request: Request, response: Response, idempotency_key: str,
            retry_of: UUID | None = None,
        ) -> RepairSnapshot:
            owner = principal(request)
            if not payload.authorize_execution:
                raise IntakeError(422, "EXECUTION_AUTHORIZATION_REQUIRED", "Confirm execution before starting a repair")
            response.headers["Cache-Control"] = "no-store"
            request_data = payload.model_dump(mode="json")
            if retry_of is not None:
                request_data["retry_of"] = str(retry_of)
            request_hash = sha256(canonical_json(request_data))
            replay = store.replay(owner, idempotency_key, request_hash)
            if replay is not None:
                return RepairSnapshot.model_validate(dict(replay))

            preview = store.preview(owner, payload.preflight_id)
            if preview["base_commit_sha"] != payload.confirmed_base_commit_sha:
                raise IntakeError(409, "CONFIRMED_SHA_MISMATCH", "Confirm the exact Git commit shown in preflight")
            if preview["policy_sha256"] != policy_hash or preview["provider_disclosure_sha256"] != provider_hash:
                raise IntakeError(409, "PREFLIGHT_POLICY_CHANGED", "Run GitHub preflight again to confirm the current policy")
            is_local = preview["github_repository_id"] == LOCAL_FIXTURE.repository_id
            selected_sandbox = local_sandbox if is_local else sandbox
            if preview["denial_code"] is not None or selected_sandbox is None:
                raise IntakeError(403, "REPAIR_NOT_ELIGIBLE", "Execution policy denies this issue or revision")

            if not is_local:
                current_issue = github.resolve(preview["issue_url"], preview["target_ref"])
                if current_issue.base_commit_sha != preview["base_commit_sha"]:
                    raise IntakeError(409, "TARGET_REF_CHANGED", "The target ref moved. Run GitHub preflight again")
                if current_policy.denial_code(current_issue) is not None:
                    raise IntakeError(403, "REPAIR_NOT_ELIGIBLE", "Execution policy denies this issue or revision")
                if (current_issue.repository, current_issue.issue_url, current_issue.target_ref) != (
                    preview["repository"], preview["issue_url"], preview["target_ref"],
                ):
                    raise IntakeError(409, "REPAIR_TARGET_CHANGED", "Run GitHub preflight again to confirm the target")
            receipt = store.enqueue(
                owner, preview, idempotency_key, request_hash,
                selected_sandbox.model_dump(mode="json"), provider_data, retry_of=retry_of,
            )
            return RepairSnapshot.model_validate(dict(receipt))

        @app.post("/api/v1/repairs", status_code=202)
        def authorize_repair(
            payload: RepairRequest, request: Request, response: Response,
            idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9._-]{1,128}$")],
        ) -> RepairSnapshot:
            return confirm(payload, request, response, idempotency_key)

        @app.get("/api/v1/repairs/{session_id}")
        def session_snapshot(session_id: UUID, request: Request, response: Response,
                             target_id: ExpectedTarget = None) -> RepairSnapshot:
            owner = principal(request)
            response.headers["Cache-Control"] = "no-store"
            if worker_store is None:
                return RepairSnapshot.model_validate(store.session(owner, session_id, target_id=target_id))
            data = worker_store.details(owner, session_id, target_id=target_id)
            report = data.get("report") or {}
            return RepairSnapshot.model_validate({
                **data, "last_event_sequence": data["event_sequence"], "verdict": report.get("verdict"),
            })

    if worker_store is not None:
        proposal_store = ProposalStore(worker_store)

        @app.get("/api/v1/patch-proposal-policy")
        def patch_proposal_policy(request: Request, response: Response):
            principal(request)
            response.headers["Cache-Control"] = "no-store"
            if current_policy.mode != "LOCAL_SELF_HOSTED" or os.environ.get("PATCHPILOT_2364_PATCH_PROPOSALS") != "1":
                raise IntakeError(404, "PROPOSALS_DISABLED", "Patch proposals are disabled")
            return proposal.disclosure()

        @app.post("/api/v1/repairs/{session_id}/proposals", status_code=202)
        def queue_proposal(session_id: UUID, payload: ProposalRequest, request: Request, response: Response,
                           target_id: ExpectedTarget = None):
            policy = patch_proposal_policy(request, response)
            if not payload.authorize_provider or policy["policy_id"] != payload.policy_id:
                raise IntakeError(422, "PROVIDER_CONSENT_REQUIRED", "Confirm the current proposal provider disclosure")
            return proposal_store.queue(principal(request), session_id, target_id, policy, payload.previous_version)

        @app.get("/api/v1/repairs/{session_id}/proposals")
        def list_proposals(session_id: UUID, request: Request, response: Response, target_id: ExpectedTarget = None):
            response.headers["Cache-Control"] = "no-store"
            return {"proposals": proposal_store.list(principal(request), session_id, target_id)}

        @app.post("/api/v1/repairs/{session_id}/proposals/{version}/reject")
        def reject_proposal(session_id: UUID, version: int, request: Request, response: Response,
                            target_id: ExpectedTarget = None):
            response.headers["Cache-Control"] = "no-store"
            return proposal_store.reject(principal(request), session_id, target_id, version)

        @app.get("/api/v1/repairs/{session_id}/proposals/{version}/diff")
        def download_proposal(session_id: UUID, version: int, request: Request, target_id: ExpectedTarget = None):
            diff, digest = proposal_store.download(principal(request), session_id, target_id, version)
            return Response(diff, media_type="text/plain", headers={
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "Content-Disposition": 'attachment; filename="proposed.patch"',
                "X-PatchPilot-Diff-SHA256": digest, "X-PatchPilot-Verification-Status": "UNVERIFIED",
            })

        @app.post("/api/v1/reproductions/issue-2364", status_code=202)
        def authorize_reproduction(
            payload: ReproductionRequest, request: Request, response: Response,
            idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9._-]{1,128}$")],
        ) -> RepairSnapshot:
            owner = principal(request)
            if current_policy.mode != "LOCAL_SELF_HOSTED":
                raise IntakeError(404, "REPRODUCTION_UNAVAILABLE", "This reproduction is local operator only")
            if not payload.authorize_execution:
                raise IntakeError(422, "EXECUTION_AUTHORIZATION_REQUIRED", "Confirm reproduction before queueing it")
            response.headers["Cache-Control"] = "no-store"
            request_data = payload.model_dump(mode="json", exclude={"authorize_static_analysis"})
            if payload.authorize_static_analysis:
                request_data["authorize_static_analysis"] = True
            request_hash = sha256(canonical_json({"profile": issue2364.PROFILE, **request_data}))
            replay = worker_store.replay(owner, idempotency_key, request_hash)
            if replay is not None:
                return RepairSnapshot.model_validate(replay)
            try:
                approved = issue2364.configured_run()
            except ValueError:
                approved = None
            if approved is None:
                raise IntakeError(403, "REPRODUCTION_NOT_APPROVED", "Configure an approved CI run first")
            if payload.authorize_static_analysis and os.environ.get("PATCHPILOT_2364_STATIC_ANALYSIS") != "1":
                raise IntakeError(403, "STATIC_ANALYSIS_NOT_APPROVED", "Pinned static analysis is disabled")
            issue = github.resolve(issue2364.ISSUE_URL, issue2364.BASE_SHA)
            if not issue2364.matches_target(issue.repository_id, issue.repository, issue.issue_number,
                                           issue.issue_url, issue.base_commit_sha):
                raise IntakeError(403, "REPRODUCTION_TARGET_MISMATCH", "Issue differs from the approved CI target")
            approved_policy = approved.policy()
            if payload.authorize_static_analysis:
                approved_policy["static_analysis"] = True
            disclosure = {"provider": None, "payload": None}
            preview_id = uuid4()
            worker_store.save_preflight({
                "id": preview_id, "principal_id": owner, "github_repository_id": issue.repository_id,
                "repository": issue.repository, "issue_number": issue.issue_number, "issue_url": issue.issue_url,
                "issue_title": issue.issue_title, "target_ref": issue.target_ref, "base_commit_sha": issue.base_commit_sha,
                "mode": current_policy.mode, "denial_code": None,
                "policy_sha256": sha256(canonical_json(approved_policy)),
                "provider_disclosure_sha256": sha256(canonical_json(disclosure)),
            })
            receipt = worker_store.enqueue(owner, worker_store.preview(owner, preview_id), idempotency_key,
                                           request_hash, approved_policy, disclosure, retry_of=payload.retry_of)
            return RepairSnapshot.model_validate(receipt)

        @app.get("/api/v1/repairs/{session_id}/reproduction")
        def reproduction(session_id: UUID, request: Request, response: Response,
                         target_id: ExpectedTarget = None):
            response.headers["Cache-Control"] = "no-store"
            return {"reproduction": worker_store.reproduction_report(principal(request), session_id, target_id=target_id)}

        @app.get("/api/v1/repairs/{session_id}/analysis")
        def repository_analysis(session_id: UUID, request: Request, response: Response,
                                target_id: ExpectedTarget = None):
            response.headers["Cache-Control"] = "no-store"
            record = worker_store.repository_analysis(principal(request), session_id, target_id=target_id)
            return {"analysis": record}

        @app.get("/api/v1/repairs/{session_id}/analysis/search")
        def repository_search(session_id: UUID, request: Request, response: Response,
                              q: Annotated[str, Query(min_length=1, max_length=128)],
                              target_id: ExpectedTarget = None):
            response.headers["Cache-Control"] = "no-store"
            record = worker_store.repository_analysis(principal(request), session_id, target_id=target_id)
            if record is None or record["status"] not in {"COMPLETED", "PARTIAL"}:
                return {"hits": [], "analysis_status": record["status"] if record else None}
            result = record["result"]
            hits = search_symbols(result, q)
            navigation = module_navigation(result, {hit["path"] for hit in hits})
            return {"hits": [{**hit, **navigation[hit["path"]]} for hit in hits],
                    "analysis_status": record["status"]}

        @app.get("/api/v1/repairs")
        def history(request: Request, response: Response, offset: Annotated[int, Query(ge=0)] = 0) -> RepairHistory:
            owner = principal(request)
            response.headers["Cache-Control"] = "no-store"
            page_size = 30
            rows = worker_store.history(owner, offset=offset, limit=page_size + 1)
            return RepairHistory(sessions=[RepairSummary.model_validate(row) for row in rows[:page_size]],
                                 next_offset=offset + page_size if len(rows) > page_size else None)

        @app.post("/api/v1/repairs/{session_id}/retry", status_code=202)
        def retry(
            session_id: UUID, payload: RepairRequest, request: Request, response: Response,
            idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9._-]{1,128}$")],
        ) -> RepairSnapshot:
            return confirm(payload, request, response, idempotency_key, retry_of=session_id)

        @app.post("/api/v1/repairs/{session_id}/cancel")
        def cancel_repair(session_id: UUID, request: Request, response: Response,
                          target_id: ExpectedTarget = None) -> RepairSnapshot:
            worker_store.cancel(principal(request), session_id, target_id=target_id)
            return session_snapshot(session_id, request, response, target_id)

        def patch_response(session_id: UUID, request: Request, target_id: str | None,
                           attempt_id: str | None = None) -> Response:
            diff, verification = worker_store.patch_download(principal(request), session_id, attempt_id, target_id=target_id)
            headers = {
                "Content-Disposition": 'attachment; filename="candidate.patch"',
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            }
            if verification:
                headers.update({
                    "X-PatchPilot-Verification-Id": verification["verification_record_id"],
                    "X-PatchPilot-Diff-SHA256": verification["candidate_diff_sha256"],
                    "Link": (f'</api/v1/repairs/{session_id}/tests?target_id={verification["target_id"]}>; '
                             'rel="describedby"'),
                })
            return Response(diff, media_type="text/plain", headers=headers)

        @app.get("/api/v1/repairs/{session_id}/diff")
        def patch_download(session_id: UUID, request: Request, target_id: ExpectedTarget = None) -> Response:
            return patch_response(session_id, request, target_id)

        @app.get("/api/v1/repairs/{session_id}/artifacts/{artifact_id}")
        def artifact_download(session_id: UUID, artifact_id: str, request: Request,
                              target_id: ExpectedTarget = None) -> Response:
            if not re.fullmatch("[0-9a-f]{32}", artifact_id):
                raise IntakeError(404, "DIFF_UNAVAILABLE", "There is no policy-cleared artifact with this ID")
            return patch_response(session_id, request, target_id, artifact_id)

        @app.get("/api/v1/repairs/{session_id}/tests")
        def tests(session_id: UUID, request: Request, response: Response, target_id: ExpectedTarget = None) -> dict:
            owner = principal(request)
            response.headers["Cache-Control"] = "no-store"
            details = worker_store.details(owner, session_id, target_id=target_id)
            report = details.get("report") or {}
            return {"attempt": report.get("attempt"), "tests": report.get("tests", []),
                    "verification": report.get("verification")}

        @app.get("/api/v1/repairs/{session_id}/events")
        async def stream(session_id: UUID, request: Request, target_id: ExpectedTarget = None):
            owner = principal(request)
            raw_cursor = request.headers.get("last-event-id", request.query_params.get("after", "0"))
            if not re.fullmatch(r"[0-9]{1,10}", raw_cursor):
                raise IntakeError(422, "INVALID_EVENT_CURSOR", "Enter a valid committed event sequence")
            cursor = int(raw_cursor)
            rows, done = await run_in_threadpool(worker_store.events, owner, session_id, cursor, target_id=target_id)

            async def follow():
                nonlocal cursor, rows, done
                for index in range(120):
                    for row in rows:
                        cursor = row["sequence"]
                        event = {
                            "sequence": cursor, "type": row["kind"], "stage": row["payload"].get("stage"),
                            "timestamp": row["created_at"].isoformat(), "payload": row["payload"],
                        }
                        yield f"id: {cursor}\nevent: session\ndata: {json.dumps(event)}\n\n"
                    if done or await request.is_disconnected():
                        return
                    if index % 15 == 0:
                        yield ": heartbeat\n\n"
                    await asyncio.sleep(1)
                    try:
                        rows, done = await run_in_threadpool(
                            worker_store.events, owner, session_id, cursor, target_id=target_id,
                        )
                    except IntakeError:
                        yield "event: reset\ndata: {}\n\n"
                        return

            return StreamingResponse(follow(), media_type="text/event-stream", headers={
                "Cache-Control": "no-store", "X-Accel-Buffering": "no",
            })

    return app


app = create_app()
