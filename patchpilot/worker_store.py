"""Serialize one repair's transitions on its job row and commit each event with its state."""

from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy import or_, select

from .analysis_report import (MAX_REPORT_BYTES, SCHEMA_VERSION, SOURCE_EXTENSIONS, UNSUPPORTED_SOURCE,
                              legacy_report, navigation_facts, normalize_report, report_bytes)
from .fixture import canonical_json, sha256
from .fixture_git import BASE_COMMIT
from .intake_schema import execution_authorizations, issue_preflights, repair_sessions, session_events, worker_jobs
from .intake_store import ACTIVE_STATUSES, IntakeError, IntakeStore, now, session_select, session_view, utc
from .localization import build_report
from .manifest import manifest
from .project_intelligence import SOURCE_LANGUAGES, is_metadata
from .repository_context import doc_kind, is_test_path
from .repair import Attempt, validate_evaluation
from .repair_target import targets
from .repository_inventory import EXCLUDED
from . import reproduction as issue2364
from .worker_schema import artifacts, attempts, evaluations, leases, outcomes, proposals, retries, workspaces, repository_analyses, reproduction_reports
from .workspace import WorkspaceError


LEASE_TTL = timedelta(seconds=45)
RUN_TTL = timedelta(minutes=8)
ARTIFACT_TTL = timedelta(days=7)
EVENT_TTL = timedelta(days=30)
MAX_GENERATIONS = 2
TERMINAL = ("COMPLETED", "ERRORED", "CANCELLED")
ANALYSIS_STATES = {'ok': 'COMPLETED', 'partial': 'PARTIAL', 'error': 'FAILED'}


@dataclass(frozen=True)
class Lease:
    job_id: UUID
    generation: int
    worker_id: UUID


def stale() -> IntakeError:
    return IntakeError(409, "STALE_LEASE", "The worker no longer owns this repair")


def _analysis_binding(record, target_id):
    return {'session_id':str(record['session_id']), 'job_id':str(record['job_id']),
            'generation':record['generation'], 'workspace_attempt_id':str(record['workspace_attempt_id']),
            'base_commit_sha':record['base_commit_sha'], 'target_id':target_id}


def _seal_analysis(report, identity):
    payload = {key: value for key, value in report.items() if key != 'provenance'}
    sealed = {**payload, 'provenance':{**identity, 'report_sha256':sha256(canonical_json(payload))}}
    if report_bytes(sealed) > MAX_REPORT_BYTES + 64 * 1024:
        raise IntakeError(422, 'ANALYSIS_REPORT_LIMIT', 'Repository analysis exceeds its storage limit')
    return sealed


def _verify_analysis(record, target_id):
    report = record['result']
    if report is None or report.get('schema_version') is None:
        return None if report is None else legacy_report(report)
    identity = _analysis_binding(record, target_id)
    if (report.get('schema_version') != SCHEMA_VERSION or record['status'] != ANALYSIS_STATES.get(report.get('status'))
            or report != _seal_analysis(report, identity)):
        raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'AST analysis integrity did not match this session')
    return report


class WorkerStore(IntakeStore):
    @staticmethod
    def _has_pending_workspace(connection, job_id, generation):
        return connection.scalar(select(workspaces.c.attempt_id).where(
            workspaces.c.job_id == job_id, workspaces.c.generation == generation,
            workspaces.c.status != "CLEANED").limit(1)) is not None

    def finish_reproduction(self, lease, verdict, reason, execution, issue_description=None):
        if verdict not in {"BLOCKED", "REPRODUCED", "NOT_REPRODUCED"} or (verdict != "BLOCKED" and not execution):
            raise ValueError("Invalid reproduction outcome")
        with self._write() as connection:
            row, _, current = self._lease(connection, lease)
            if self._has_pending_workspace(connection, lease.job_id, lease.generation):
                raise WorkspaceError("Workspace cleanup must finish before publishing reproduction results")
            authorization = connection.scalar(select(execution_authorizations.c.sandbox_policy).where(
                execution_authorizations.c.id == row["authorization_id"]))
            session = session_view(connection.execute(session_select().where(
                repair_sessions.c.id == row["session_id"])).mappings().one())
            target = session["target"]
            if authorization.get("test_profile") != issue2364.PROFILE or not issue2364.matches_target(
                    target["repository_id"], target["repository"], target["issue_number"],
                    target["issue_url"], target["base_commit_sha"]):
                raise IntakeError(403, "REPRODUCTION_TARGET_MISMATCH", "Issue differs from authorized target")
            if execution and (execution["run_id"], execution["controller_sha"]) != (
                    authorization["run_id"], authorization["controller_sha"]):
                raise ValueError("Execution did not match the authorized CI run")
            report = {**target, "session_id": str(row["session_id"]), "job_id": str(lease.job_id),
                      "generation": lease.generation, "verdict": verdict, "reason": reason, "execution": execution}
            if authorization.get("static_analysis") is True:
                criteria = (repository_analyses.c.job_id == lease.job_id,
                            repository_analyses.c.generation == lease.generation,
                            repository_analyses.c.session_id == row["session_id"],
                            repository_analyses.c.base_commit_sha == target["base_commit_sha"])
                analysis = connection.execute(select(repository_analyses).where(*criteria)).mappings().one_or_none()
                if analysis is not None and analysis['result'] is not None:
                    result = _verify_analysis(analysis, target["target_id"])
                    if result.get('schema_version') == SCHEMA_VERSION:
                        localization = build_report(analysis, report, session["issue_title"], issue_description,
                                                    issue2364.SOURCE_BLOB)
                        connection.execute(repository_analyses.update().where(*criteria).values(
                            result=_seal_analysis({**result, "defect_localization": localization},
                                                  _analysis_binding(analysis, target["target_id"])),
                            updated_at=current))
            connection.execute(reproduction_reports.insert().values(
                job_id=lease.job_id, generation=lease.generation, session_id=row["session_id"],
                verdict=verdict, report=report, created_at=current))
            self._terminal(connection, row, "ERRORED" if verdict == "BLOCKED" else "COMPLETED", reason, False)
            return report

    def record_blocked_reproduction(self, lease, issue, reason):
        """Record a blocked run, never a reproduction without execution evidence."""
        if not isinstance(reason, str) or not reason or len(reason) > 200:
            raise ValueError('Invalid blocker')
        with self._write() as connection:
            row, _, current = self._lease(connection, lease)
            target = connection.execute(session_select().where(repair_sessions.c.id == row['session_id'])).mappings().one()
            if (issue.repository_id, issue.repository, issue.issue_number, issue.issue_url, issue.target_ref, issue.base_commit_sha) != (
                    target['github_repository_id'], target['repository'], target['issue_number'], target['issue_url'],
                    target['target_ref'], target['base_commit_sha']):
                raise IntakeError(403, 'REPRODUCTION_TARGET_MISMATCH', 'Issue differs from authorized target')
            report = {'verdict': 'BLOCKED', 'reason': reason, 'session_id': str(row['session_id']),
                      'job_id': str(lease.job_id), 'generation': lease.generation,
                      'repository_id': issue.repository_id, 'repository': issue.repository,
                      'issue_number': issue.issue_number, 'issue_url': issue.issue_url,
                      'target_ref': issue.target_ref, 'base_commit_sha': issue.base_commit_sha,
                      'execution': None}
            existing = connection.execute(select(reproduction_reports.c.report).where(
                reproduction_reports.c.job_id == lease.job_id,
                reproduction_reports.c.generation == lease.generation)).scalar_one_or_none()
            if existing is not None:
                if existing != report:
                    raise IntakeError(409, 'REPRODUCTION_ALREADY_RECORDED', 'A different report already exists')
                return existing
            connection.execute(reproduction_reports.insert().values(job_id=lease.job_id,
                generation=lease.generation, session_id=row['session_id'], verdict='BLOCKED',
                report=report, created_at=current))
            return report

    def reproduction_report(self, principal, session_id, *, target_id=None):
        snapshot = self.session(principal, session_id, target_id=target_id)
        with self.engine.connect() as connection:
            record = connection.execute(select(reproduction_reports).join(
                worker_jobs, worker_jobs.c.id == reproduction_reports.c.job_id).where(
                reproduction_reports.c.session_id == session_id, worker_jobs.c.session_id == session_id,
                reproduction_reports.c.generation == worker_jobs.c.generation)).mappings().one_or_none()
        if record is None:
            return None
        report = record["report"]
        target = snapshot["target"]
        # Legacy BLOCKED records predate target IDs in reproduction payloads.
        expected = {key: value for key, value in target.items() if key != "target_id" or key in report}
        expected.update(session_id=str(session_id), job_id=str(record["job_id"]),
                        generation=record["generation"], verdict=record["verdict"])
        if any(report.get(key) != value for key, value in expected.items()):
            raise IntakeError(409, "EVIDENCE_SCOPE_MISMATCH", "Reproduction evidence did not match this session")
        return report

    def _analysis_workspace(self, connection, row, lease, workspace):
        target = session_view(connection.execute(session_select().where(
            repair_sessions.c.id == row['session_id'])).mappings().one())['target']
        attempt_id = UUID(str(workspace['attempt_id']))
        record = connection.execute(select(workspaces.c.attempt_id).where(
            workspaces.c.attempt_id == attempt_id, workspaces.c.job_id == lease.job_id,
            workspaces.c.generation == lease.generation, workspaces.c.session_id == row['session_id'],
            workspaces.c.status == 'IN_USE')).scalar_one_or_none()
        fields = ('repository_id', 'repository', 'target_ref', 'base_commit_sha')
        if (record is None or any(workspace.get(key) != target[key] for key in fields)
                or UUID(str(workspace.get('session_id', row['session_id']))) != row['session_id']):
            raise IntakeError(403, 'WORKSPACE_TARGET_MISMATCH', 'Analysis target differs from authorization')
        return attempt_id, target

    def begin_repository_analysis(self, lease, workspace):
        with self._write() as connection:
            row, _, current = self._lease(connection, lease)
            attempt_id, target = self._analysis_workspace(connection, row, lease, workspace)
            existing = connection.execute(select(repository_analyses).where(
                repository_analyses.c.job_id == lease.job_id,
                repository_analyses.c.generation == lease.generation)).mappings().one_or_none()
            if existing:
                if existing['workspace_attempt_id'] != attempt_id:
                    raise IntakeError(409, 'ANALYSIS_CONFLICT', 'Analysis already bound to another workspace')
                if existing['status'] == 'PENDING':
                    connection.execute(repository_analyses.update().where(
                        repository_analyses.c.job_id == lease.job_id, repository_analyses.c.generation == lease.generation
                    ).values(status='RUNNING', updated_at=current))
                    return {**existing, 'status': 'RUNNING'}
                return dict(existing)
            # A workspace reserved before this release may lack its PENDING row.
            connection.execute(repository_analyses.insert().values(
                job_id=lease.job_id, generation=lease.generation, session_id=row['session_id'],
                workspace_attempt_id=attempt_id, base_commit_sha=target['base_commit_sha'],
                status='RUNNING', created_at=current, updated_at=current))
            return {'status': 'RUNNING'}

    def finish_repository_analysis(self, lease, workspace, result):
        with self._write() as connection:
            row, _, current = self._lease(connection, lease)
            attempt_id, target = self._analysis_workspace(connection, row, lease, workspace)
            record = connection.execute(select(repository_analyses).where(
                repository_analyses.c.job_id == lease.job_id, repository_analyses.c.generation == lease.generation,
                repository_analyses.c.session_id == row['session_id'],
                repository_analyses.c.workspace_attempt_id == attempt_id).with_for_update()).mappings().one_or_none()
            if record is None or record['base_commit_sha'] != target['base_commit_sha']:
                raise IntakeError(409, 'ANALYSIS_STATE_INVALID', 'Analysis does not match this workspace')
            scope = workspace.get('scope') or {'kind': 'snapshot'}
            if result.get('scope', scope) != scope or 'provenance' in result:
                raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'Analysis scope did not match the active workspace')
            try:
                projected = normalize_report(result, scope)
            except (AttributeError, KeyError, TypeError, ValueError):
                raise IntakeError(422, 'ANALYSIS_SCHEMA_UNSUPPORTED', 'Invalid repository analysis report') from None
            if scope['kind'] == 'pinned_file' and any(
                    fact['path'] != scope['path'] or (
                        fact['parse_status'] == 'ok' and fact.get('source_sha256') != scope['source_sha256'])
                    for fact in projected['files']):
                raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'Analysis facts did not match the pinned source')
            if (scope['kind'] == 'pinned_file' and 'project_intelligence' in projected
                    and any(row['path'] != scope['path'] for row in projected['inventory']['files'])):
                raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'Project evidence exceeded the pinned source scope')
            verified = workspace.get('verified_files')
            if (context := projected.get('repository_context')) is not None:
                test_paths = context['test_discovery']['tests']
                docs = context['documentation']['documents']
                for item in [*test_paths, *docs]:
                    path = item['path']
                    checksum = item.get('source_sha256') or item.get('evidence', {}).get('source_sha256')
                    if verified is None or path not in verified or (checksum is not None and verified[path] != checksum):
                        raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'Repository context did not match the verified snapshot')
                for section, observed, relevant in (('documentation', docs, doc_kind),
                                                    ('test_discovery', test_paths, is_test_path)):
                    if verified is not None and context[section]['status'] in {'complete', 'empty'}:
                        known = {item['path'] for item in observed}
                        if any(relevant(path) and path not in known and not any(part.lower() in EXCLUDED
                               for part in PurePosixPath(path).parts[:-1]) for path in verified):
                            raise IntakeError(409, 'ANALYSIS_COVERAGE_MISMATCH', 'Complete context omitted verified evidence')
            if 'relationship_graph' in projected and verified is None and any(
                    projected['relationship_graph'][field] for field in ('module_edges', 'export_edges', 'call_edges')):
                raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'Relationship evidence requires a verified snapshot')
            if verified is not None:
                parsed = {fact['path']: fact.get('source_sha256') for fact in projected['files']
                          if fact['parse_status'] == 'ok'}
                if any(not digest or digest != verified.get(path) for path, digest in parsed.items()):
                    raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'Analysis facts did not match the verified snapshot')
                if (projects := projected.get('project_intelligence')) is not None:
                    metadata = {row['path']: row['source_sha256'] for row in projects['metadata']
                                if row['status'] == 'parsed'}
                    observed = {row['path'] for row in projected['inventory']['files'] if not row['skipped']
                                and PurePosixPath(row['path']).suffix.lower() in SOURCE_LANGUAGES}
                    if (observed - verified.keys() or any(row['path'] not in verified for row in projects['metadata'])
                            or any(verified.get(path) != checksum for path, checksum in metadata.items())):
                        raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'Project evidence did not match the verified snapshot')
                    if projects['status'] == 'complete' and any(
                            is_metadata(path) and path not in metadata
                            and not any(part.lower() in EXCLUDED for part in PurePosixPath(path).parts[:-1])
                            for path in verified):
                        raise IntakeError(409, 'ANALYSIS_COVERAGE_MISMATCH', 'Complete analysis omitted verified project metadata')
                if projected['coverage']['status'] == 'complete':
                    expected = {name for name in verified if
                                PurePosixPath(name).suffix.lower() in (*SOURCE_EXTENSIONS, *UNSUPPORTED_SOURCE)
                                and not any(part.lower() in EXCLUDED for part in PurePosixPath(name).parts[:-1])}
                    if expected - parsed.keys():
                        raise IntakeError(409, 'ANALYSIS_COVERAGE_MISMATCH', 'Complete analysis omitted verified source')
            if record['status'] in {'COMPLETED', 'PARTIAL', 'FAILED'}:
                existing = _verify_analysis(record, target['target_id'])
                if existing is not None and {key: value for key, value in existing.items()
                                             if key not in {'provenance', 'localization', 'defect_localization'}} == projected:
                    return
            if record['status'] != 'RUNNING':
                raise IntakeError(409, 'ANALYSIS_STATE_INVALID', 'Analysis is not running')
            state = ANALYSIS_STATES[projected['status']]
            connection.execute(repository_analyses.update().where(
                repository_analyses.c.job_id == lease.job_id, repository_analyses.c.generation == lease.generation
            ).values(status=state, result=_seal_analysis(projected, _analysis_binding(record, target['target_id'])),
                     updated_at=current))

    def analysis_for_localization(self, lease, workspace):
        with self._write() as connection:
            row, _, _ = self._lease(connection, lease)
            attempt_id, target = self._analysis_workspace(connection, row, lease, workspace)
            result = connection.execute(select(repository_analyses).where(
                repository_analyses.c.job_id == lease.job_id, repository_analyses.c.generation == lease.generation,
                repository_analyses.c.session_id == row['session_id'],
                repository_analyses.c.workspace_attempt_id == attempt_id,
                repository_analyses.c.base_commit_sha == workspace['base_commit_sha'],
            )).mappings().one_or_none()
            if result is None or result['status'] not in {'COMPLETED', 'PARTIAL', 'FAILED'}:
                raise IntakeError(409, 'ANALYSIS_STATE_INVALID', 'No finalized analysis for this lease and workspace')
            return {**result, 'result': _verify_analysis(result, target['target_id'])}

    def record_localization(self, lease, workspace, candidates):
        with self._write() as connection:
            row, _, current = self._lease(connection, lease)
            attempt_id, target = self._analysis_workspace(connection, row, lease, workspace)
            criteria = (repository_analyses.c.job_id == lease.job_id,
                        repository_analyses.c.generation == lease.generation,
                        repository_analyses.c.session_id == row['session_id'],
                        repository_analyses.c.workspace_attempt_id == attempt_id,
                        repository_analyses.c.base_commit_sha == workspace['base_commit_sha'])
            record = connection.execute(select(repository_analyses).where(*criteria)).mappings().one_or_none()
            if record is None or record['status'] not in {'COMPLETED', 'PARTIAL'}:
                raise IntakeError(409, 'ANALYSIS_STATE_INVALID', 'Localization requires persisted AST evidence')
            report = _verify_analysis(record, target['target_id'])
            if not report or report.get('schema_version') != SCHEMA_VERSION:
                raise IntakeError(409, 'ANALYSIS_SCHEMA_UNSUPPORTED', 'Reanalyze this workspace before localization')
            candidates = navigation_facts(candidates, report)
            if 'localization' in report:
                if report['localization'] == candidates:
                    return
                raise IntakeError(409, 'ANALYSIS_CONFLICT', 'Localization already recorded')
            connection.execute(repository_analyses.update().where(*criteria).values(
                result=_seal_analysis({**report, 'localization': candidates}, _analysis_binding(record, target['target_id'])),
                updated_at=current))

    def repository_analysis(self, principal, session_id, *, target_id=None):
        snapshot = self.session(principal, session_id, target_id=target_id)
        with self.engine.connect() as connection:
            record = connection.execute(select(repository_analyses).join(
                worker_jobs, worker_jobs.c.id == repository_analyses.c.job_id
            ).where(repository_analyses.c.session_id == session_id,
                    worker_jobs.c.session_id == session_id,
                    repository_analyses.c.generation == worker_jobs.c.generation)).mappings().one_or_none()
            if record and record['base_commit_sha'] != snapshot['base_commit_sha']:
                raise IntakeError(409, 'EVIDENCE_SCOPE_MISMATCH', 'AST analysis did not match this session')
        if record is None:
            return None
        return {**record, 'result': _verify_analysis(record, snapshot['target']['target_id']),
                'created_at': utc(record['created_at']).isoformat(),
                'updated_at': utc(record['updated_at']).isoformat()}

    def workspace_target(self, lease):
        with self._write() as connection:
            row, _, _ = self._lease(connection, lease)
            return dict(connection.execute(session_select().where(
                repair_sessions.c.id == row["session_id"])).mappings().one())

    def workspace_prepared(self, lease, workspace):
        with self._write() as connection:
            row, _, _ = self._lease(connection, lease)
            self._change(connection, row, "RUNNING", "LEASED", "WORKSPACE_PREPARED", {
                "attempt_id": workspace["attempt_id"], "base_commit_sha": workspace["base_commit_sha"],
            })

    def reserve_workspace(self, lease, attempt_id, root, repository):
        with self._write() as connection:
            row, _, current = self._lease(connection, lease)
            target = connection.execute(session_select().where(
                repair_sessions.c.id == row["session_id"])).mappings().one()
            if (repository.repository_id, repository.repository, repository.target_ref, repository.base_commit_sha) != (
                    target["github_repository_id"], target["repository"], target["target_ref"], target["base_commit_sha"]):
                raise IntakeError(403, "WORKSPACE_TARGET_MISMATCH", "Workspace target differs from authorization")
            connection.execute(workspaces.insert().values(
                attempt_id=attempt_id, session_id=row["session_id"], job_id=lease.job_id,
                generation=lease.generation, root=str(root), status="DOWNLOADING", created_at=current,
            ))
            if repository.base_commit_sha != BASE_COMMIT:
                connection.execute(repository_analyses.insert().values(
                    job_id=lease.job_id, generation=lease.generation, session_id=row['session_id'],
                    workspace_attempt_id=attempt_id, base_commit_sha=repository.base_commit_sha,
                    status='PENDING', created_at=current, updated_at=current))
            return row["session_id"]

    def workspace_lease(self, lease, attempt_id, expected, new_status=None):
        with self._write() as connection:
            self._lease(connection, lease)
            record = connection.execute(select(workspaces).where(
                workspaces.c.attempt_id == attempt_id, workspaces.c.job_id == lease.job_id,
                workspaces.c.generation == lease.generation,
            ).with_for_update()).mappings().one_or_none()
            if record is None or record["status"] not in expected:
                raise IntakeError(409, "WORKSPACE_STATE_INVALID", "Workspace state or lease is invalid")
            if new_status:
                connection.execute(workspaces.update().where(workspaces.c.attempt_id == attempt_id)
                                   .values(status=new_status))
            return record

    def _job(self, connection, *criteria):
        job = connection.execute(
            select(worker_jobs)
            .join(repair_sessions, worker_jobs.c.session_id == repair_sessions.c.id)
            .where(*criteria).with_for_update(of=worker_jobs)
        ).mappings().first()
        if job is None:
            return None
        # Read session fields after acquiring the job lock. A joined read that
        # waits for the lock can otherwise carry an earlier session sequence.
        session = connection.execute(
            select(repair_sessions.c.status, repair_sessions.c.event_sequence, repair_sessions.c.authorization_id)
            .where(repair_sessions.c.id == job["session_id"])
        ).mappings().one()
        return {**job, **session}

    def _change(self, connection, row, status, state, kind, payload=None):
        sequence = row["event_sequence"] + 1
        connection.execute(worker_jobs.update().where(worker_jobs.c.id == row["id"]).values(state=state))
        connection.execute(repair_sessions.update().where(repair_sessions.c.id == row["session_id"]).values(
            status=status, event_sequence=sequence,
        ))
        connection.execute(session_events.insert().values(
            session_id=row["session_id"], sequence=sequence, kind=kind,
            created_at=now(connection), payload={"status": status, **(payload or {})},
        ))

    def _lease(self, connection, lease: Lease):
        row = self._job(connection, worker_jobs.c.id == lease.job_id)
        if row is None or row["state"] != "LEASED" or row["generation"] != lease.generation:
            raise stale()
        current = now(connection)
        criteria = (
            leases.c.job_id == lease.job_id, leases.c.generation == lease.generation,
            leases.c.worker_id == lease.worker_id, leases.c.revoked_at.is_(None), leases.c.expires_at > current,
        )
        record = connection.execute(select(leases.c.expires_at).where(*criteria)).first()
        if record is None or utc(row["created_at"]) + RUN_TTL <= current:
            raise stale()
        return row, criteria, current

    @staticmethod
    def _job_profile(reproduction_only):
        return select(repair_sessions.c.id).join(execution_authorizations,
            execution_authorizations.c.id == repair_sessions.c.authorization_id).where(
            repair_sessions.c.id == worker_jobs.c.session_id,
            execution_authorizations.c.sandbox_policy["test_profile"].as_string() == issue2364.PROFILE
        ).exists() if reproduction_only else ~WorkerStore._job_profile(True)

    def claim(self, worker_id: UUID, *, reproduction_only=False):
        with self._write() as connection:
            job_id = connection.scalar(
                select(worker_jobs.c.id).where(worker_jobs.c.state == "READY", self._job_profile(reproduction_only))
                .order_by(worker_jobs.c.created_at, worker_jobs.c.id).limit(1)
                .with_for_update(skip_locked=True)
            )
            if job_id is None:
                return None
            row = self._job(connection, worker_jobs.c.id == job_id)
            current = now(connection)
            if utc(row["created_at"]) + RUN_TTL <= current:
                self._terminal(connection, row, "ERRORED", "SESSION_DEADLINE", False)
                return None
            generation = row["generation"] + 1
            connection.execute(worker_jobs.update().where(worker_jobs.c.id == job_id).values(generation=generation))
            connection.execute(leases.insert().values(
                job_id=job_id, generation=generation, worker_id=worker_id,
                heartbeat_at=current, expires_at=min(current + LEASE_TTL, utc(row["created_at"]) + RUN_TTL),
            ))
            self._change(connection, row, "RUNNING", "LEASED", "WORKER_CLAIMED", {"generation": generation})
            authorization = connection.execute(
                select(execution_authorizations).where(execution_authorizations.c.id == row["authorization_id"])
            ).mappings().one()
            return Lease(job_id, generation, worker_id), authorization

    def heartbeat(self, lease: Lease) -> None:
        with self._write() as connection:
            row, criteria, current = self._lease(connection, lease)
            expires = min(current + LEASE_TTL, utc(row["created_at"]) + RUN_TTL)
            connection.execute(leases.update().where(*criteria).values(heartbeat_at=current, expires_at=expires))

    def progress(self, lease: Lease, stage: str) -> None:
        if stage not in {"BASELINE", "PROPOSING_PATCH", "VERIFYING_PATCH"}:
            raise ValueError("Unknown repair stage")
        with self._write() as connection:
            row, _, _ = self._lease(connection, lease)
            self._change(connection, row, "RUNNING", "LEASED", "STAGE_STARTED", {"stage": stage})

    def _revoke(self, connection, row) -> None:
        connection.execute(leases.update().where(
            leases.c.job_id == row["id"], leases.c.generation == row["generation"], leases.c.revoked_at.is_(None),
        ).values(revoked_at=now(connection)))

    def _terminal(self, connection, row, status, reason, has_evaluation):
        self._revoke(connection, row)
        self._stop_analysis(connection, row, "CANCELLED" if status == "CANCELLED" else "FAILED", reason)
        connection.execute(outcomes.insert().values(
            job_id=row["id"], reason=reason, completed_at=now(connection), has_evaluation=has_evaluation,
        ))
        self._change(connection, row, status, "DONE", "SESSION_FINALIZED", {"reason": reason})

    def cancel(self, principal: str, session_id: UUID, *, target_id: str | None = None) -> None:
        self.session(principal, session_id, target_id=target_id)
        with self._write() as connection:
            row = self._job(connection, worker_jobs.c.session_id == session_id, repair_sessions.c.principal_id == principal)
            if row is None:
                raise IntakeError(404, "REPAIR_NOT_FOUND", "Repair session not found")
            if row["status"] in TERMINAL or row["status"] == "CANCELLING":
                return
            self._stop_analysis(connection, row, "CANCELLED", "OPERATOR_CANCELLED")
            if row["state"] == "READY":
                self._terminal(connection, row, "CANCELLED", "OPERATOR_CANCELLED", False)
                return
            self._revoke(connection, row)
            self._change(connection, row, "CANCELLING", "TEARDOWN", "CANCELLATION_REQUESTED")

    def expire_leases(self, *, reproduction_only=False) -> None:
        with self._write() as connection:
            current = now(connection)
            jobs = connection.scalars(
                select(leases.c.job_id).join(worker_jobs, worker_jobs.c.id == leases.c.job_id)
                .where(leases.c.revoked_at.is_(None), leases.c.expires_at <= current,
                       self._job_profile(reproduction_only))
            ).all()
            for job_id in jobs:
                row = self._job(connection, worker_jobs.c.id == job_id)
                if row is None or row["state"] != "LEASED":
                    continue
                expired = connection.scalar(select(leases.c.expires_at).where(
                    leases.c.job_id == job_id, leases.c.generation == row["generation"],
                ))
                if utc(expired) > now(connection):
                    continue
                self._stop_analysis(connection, row, "ABANDONED", "WORKER_LEASE_EXPIRED")
                self._revoke(connection, row)
                self._change(connection, row, "RECOVERING", "RECOVERY_PENDING", "WORKER_LEASE_EXPIRED")

    def cleanup_targets(self, *, reproduction_only=False):
        with self.engine.connect() as connection:
            return connection.execute(
                select(worker_jobs.c.id, worker_jobs.c.generation)
                .where(worker_jobs.c.state.in_(("RECOVERY_PENDING", "TEARDOWN")), self._job_profile(reproduction_only))
                .order_by(worker_jobs.c.created_at),
            ).all()

    def reconciled(self, job_id: UUID, generation: int) -> None:
        """Call only after the worker has confirmed all generation resources are gone."""
        with self._write() as connection:
            row = self._job(connection, worker_jobs.c.id == job_id)
            if row is None or row["generation"] != generation or row["state"] not in {"RECOVERY_PENDING", "TEARDOWN"}:
                return
            if self._has_pending_workspace(connection, job_id, generation):
                return
            if row["status"] == "CANCELLING":
                self._terminal(connection, row, "CANCELLED", "OPERATOR_CANCELLED", False)
            elif row["status"] == "CLEANING_UP":
                self._terminal(connection, row, "ERRORED", "RUNTIME_FAILURE", False)
            elif generation >= MAX_GENERATIONS or utc(row["created_at"]) + RUN_TTL <= now(connection):
                self._terminal(connection, row, "ERRORED", "RECOVERY_BUDGET_EXHAUSTED", False)
            else:
                self._change(connection, row, "QUEUED", "READY", "WORKER_RECOVERY_REQUEUED")

    def needs_cleanup(self, lease: Lease) -> None:
        with self._write() as connection:
            row, _, _ = self._lease(connection, lease)
            self._revoke(connection, row)
            self._stop_analysis(connection, row, "FAILED", "CLEANUP_REQUIRED")
            self._change(connection, row, "CLEANING_UP", "TEARDOWN", "CLEANUP_REQUIRED")

    @staticmethod
    def _stop_analysis(connection, row, state, reason):
        connection.execute(repository_analyses.update().where(
            repository_analyses.c.job_id == row["id"],
            repository_analyses.c.generation == row["generation"],
            repository_analyses.c.status.in_(("PENDING", "RUNNING")),
        ).values(status=state, result={"status": "error", "reason": reason, "files": []},
                 updated_at=now(connection)))

    def record_attempt(self, lease: Lease, attempt: Attempt, diff: bytes) -> None:
        if attempt.job_id != lease.job_id.hex or attempt.lease_generation != lease.generation:
            raise stale()
        if sha256(diff) != attempt.diff_sha256:
            raise ValueError("Candidate bytes do not match the immutable attempt")
        with self._write() as connection:
            row, _, current = self._lease(connection, lease)
            data = asdict(attempt)
            existing = connection.execute(select(attempts.c.provenance, attempts.c.candidate).where(
                attempts.c.job_id == lease.job_id, attempts.c.generation == lease.generation,
            )).mappings().one_or_none()
            if existing is not None:
                if existing["provenance"] != data or existing["candidate"] != diff:
                    raise IntakeError(409, "ATTEMPT_ALREADY_RECORDED", "This worker generation already has a candidate")
                return
            connection.execute(attempts.insert().values(
                id=attempt.id, job_id=lease.job_id, generation=lease.generation, provenance=data,
                candidate=diff, created_at=current,
            ))
            self._change(connection, row, "RUNNING", "LEASED", "PATCH_ATTEMPT_RECORDED", {"attempt_id": attempt.id})

    def registered_candidate(self, lease: Lease, attempt: Attempt) -> bytes:
        with self._write() as connection:
            self._lease(connection, lease)
            record = connection.execute(select(attempts.c.provenance, attempts.c.candidate).where(
                attempts.c.job_id == lease.job_id, attempts.c.generation == lease.generation,
                attempts.c.id == attempt.id,
            )).mappings().one_or_none()
            if (not record or record["provenance"] != asdict(attempt) or record["candidate"] is None
                    or sha256(record["candidate"]) != attempt.diff_sha256):
                raise ValueError("Independent verification requires the intact registered candidate")
            return record["candidate"]

    def finish(self, lease: Lease, report: dict | None, diff: bytes | None, error=None) -> None:
        with self._write() as connection:
            row = self._job(connection, worker_jobs.c.id == lease.job_id)
            if row and row["status"] == "COMPLETED" and row["generation"] == lease.generation and report is not None:
                accepted = connection.execute(
                    select(evaluations.c.report, artifacts.c.sha256)
                    .join(leases, (leases.c.job_id == evaluations.c.job_id)
                          & (leases.c.generation == evaluations.c.generation))
                    .outerjoin(artifacts, artifacts.c.attempt_id == evaluations.c.attempt_id)
                    .where(evaluations.c.job_id == lease.job_id, evaluations.c.generation == lease.generation,
                           leases.c.worker_id == lease.worker_id),
                ).mappings().first()
                supplied_hash = sha256(diff) if diff is not None else None
                if (accepted and accepted["sha256"] == supplied_hash
                        and canonical_json({key: value for key, value in accepted["report"].items()
                                            if key != "verification"}) == canonical_json(report)):
                    return
            row, _, current = self._lease(connection, lease)
            if self._has_pending_workspace(connection, lease.job_id, lease.generation):
                raise WorkspaceError("Workspace cleanup must finish before publishing a repair outcome")
            if report is None:
                self._terminal(connection, row, "ERRORED", error or "REPAIR_ERROR", False)
                return
            attempt = report.get("attempt")
            if diff is not None and (attempt is None or attempt["diff_sha256"] != sha256(diff)):
                raise ValueError("Evaluation does not match the exact patch bytes")
            if report["verdict"] in {"VERIFIED", "VALIDATED"} and diff is None:
                raise ValueError("A successful evaluation requires its exact patch bytes")
            if diff is not None:
                registered = connection.execute(select(attempts.c.provenance, attempts.c.candidate).where(
                    attempts.c.job_id == lease.job_id, attempts.c.generation == lease.generation,
                )).mappings().one_or_none()
                if registered is None or registered["provenance"] != attempt or registered["candidate"] != diff:
                    raise ValueError("Evaluation has no matching immutable candidate for this worker generation")
                policy = connection.scalar(select(execution_authorizations.c.sandbox_policy).where(
                    execution_authorizations.c.id == row["authorization_id"],
                ))
                validate_evaluation(report, diff, job_id=lease.job_id.hex, generation=lease.generation,
                                    image_digest=policy.get("sandbox_image_digest"))
                session = connection.execute(session_select().where(repair_sessions.c.id == row["session_id"]))
                report = {**report, "verification": manifest(report, session_view(session.mappings().one()), current)}
            elif attempt is not None or (report["verdict"], report["reason"]) not in {
                ("FAILED", "PATCH_REJECTED"), ("FAILED", "NO_ACCEPTABLE_PATCH"), ("UNVERIFIED", "ASSESSMENT_BLOCKED"),
            }:
                raise ValueError("No-candidate evaluation reason is invalid")
            connection.execute(evaluations.insert().values(
                job_id=lease.job_id, generation=lease.generation, attempt_id=attempt["id"] if attempt else None,
                report=report, completed_at=current,
            ))
            if diff is not None:
                connection.execute(artifacts.insert().values(
                    attempt_id=attempt["id"], sha256=attempt["diff_sha256"], content=diff,
                    expires_at=current + ARTIFACT_TTL,
                ))
            self._terminal(connection, row, "COMPLETED", report["reason"], True)

    def history(self, principal: str, *, offset: int, limit: int) -> list[dict]:
        with self.engine.connect() as connection:
            rows = connection.execute(session_select()
                .join(worker_jobs, worker_jobs.c.session_id == repair_sessions.c.id)
                .outerjoin(outcomes, outcomes.c.job_id == worker_jobs.c.id)
                .where(repair_sessions.c.principal_id == principal,
                       or_(outcomes.c.completed_at.is_(None),
                           outcomes.c.completed_at > now(connection) - EVENT_TTL))
                .order_by(repair_sessions.c.created_at.desc(), repair_sessions.c.id.desc())
                .offset(offset).limit(limit)).mappings().all()
        return [session_view(row) for row in rows]

    def details(self, principal: str, session_id: UUID, *, target_id: str | None = None):
        snapshot = self.session(principal, session_id, target_id=target_id)
        with self.engine.connect() as connection:
            snapshot["prior_session_id"] = connection.scalar(select(retries.c.prior_session_id).where(
                retries.c.session_id == session_id,
            ))
            outcome = connection.execute(
                select(outcomes.c.reason, evaluations.c.report, artifacts.c.expires_at, outcomes.c.completed_at,
                       outcomes.c.has_evaluation, evaluations.c.attempt_id, attempts.c.provenance)
                .join(worker_jobs, worker_jobs.c.id == outcomes.c.job_id)
                .outerjoin(evaluations, (evaluations.c.job_id == worker_jobs.c.id)
                           & (evaluations.c.generation == worker_jobs.c.generation))
                .outerjoin(attempts, (attempts.c.id == evaluations.c.attempt_id)
                           & (attempts.c.job_id == evaluations.c.job_id)
                           & (attempts.c.generation == evaluations.c.generation))
                .outerjoin(artifacts, artifacts.c.attempt_id == evaluations.c.attempt_id)
                .where(worker_jobs.c.session_id == session_id)
            ).mappings().first()
            current = now(connection)
            if outcome and utc(outcome["completed_at"]) + EVENT_TTL <= current:
                raise IntakeError(410, "REPAIR_EXPIRED", "The retained repair record has expired")
            snapshot["diff_expired"] = bool(outcome and outcome["expires_at"] and utc(outcome["expires_at"]) <= current)
        if snapshot["status"] in TERMINAL and outcome:
            report = outcome["report"]
            if outcome["has_evaluation"]:
                attempt = report.get("attempt") if report else None
                if (report is None or (attempt is None) != (outcome["attempt_id"] is None)
                        or (attempt is not None and (
                            attempt != outcome["provenance"]
                            or attempt.get("base_commit_sha") != snapshot["base_commit_sha"]
                            or any(test.get("attempt_id") != outcome["attempt_id"] for test in report["tests"])
                        ))):
                    raise IntakeError(409, "EVIDENCE_SCOPE_MISMATCH", "The stored evidence did not match this repair")
                verification = report.get("verification")
                if verification and (verification.get("session_id") != str(session_id)
                        or verification.get("patch_attempt_id") != outcome["attempt_id"]
                        or attempt is None or verification.get("candidate_diff_sha256") != attempt["diff_sha256"]
                        or verification.get("computed_verdict") != report["verdict"]
                        or any(verification.get(key) != value for key, value in snapshot["target"].items())):
                    raise IntakeError(409, "EVIDENCE_SCOPE_MISMATCH", "The verification manifest did not match this repair")
            snapshot.update(reason=outcome["reason"], report=report, expires_at=outcome["expires_at"])
            snapshot["reproduction"] = self.reproduction_report(principal, session_id, target_id=target_id)
            snapshot["analysis"] = self.repository_analysis(principal, session_id, target_id=target_id)
        return snapshot

    def purge(self, *, reproduction_only=None) -> None:
        with self._write() as connection:
            current = now(connection)
            expired_previews = issue_preflights.delete().where(issue_preflights.c.expires_at <= current)
            if reproduction_only is True:
                expired_previews = expired_previews.where(
                    issue_preflights.c.github_repository_id == issue2364.REPOSITORY_ID,
                    issue_preflights.c.issue_number == issue2364.ISSUE_NUMBER,
                    issue_preflights.c.base_commit_sha == issue2364.BASE_SHA,
                )
            connection.execute(expired_previews)
            if reproduction_only is not True:
                connection.execute(artifacts.update().where(
                    artifacts.c.expires_at <= current, artifacts.c.content.is_not(None),
                ).values(content=None))
                connection.execute(attempts.update().where(
                    attempts.c.created_at <= current - ARTIFACT_TTL, attempts.c.candidate.is_not(None),
                ).values(candidate=None))
            if reproduction_only is not False:
                connection.execute(proposals.update().where(proposals.c.artifact_expires_at <= current,
                    proposals.c.diff.is_not(None)).values(diff=None))
            expired = connection.execute(
                select(worker_jobs.c.id, worker_jobs.c.session_id, repair_sessions.c.authorization_id)
                .join(outcomes, outcomes.c.job_id == worker_jobs.c.id)
                .join(repair_sessions, repair_sessions.c.id == worker_jobs.c.session_id)
                .where(outcomes.c.completed_at <= current - EVENT_TTL,
                       True if reproduction_only is None else self._job_profile(reproduction_only),
                       ~select(workspaces.c.attempt_id).where(
                           workspaces.c.job_id == worker_jobs.c.id, workspaces.c.status != "CLEANED"
                       ).exists()).limit(100)
            ).all()
            if not expired:
                return
            job_ids, session_ids, auth_ids = map(list, zip(*expired))
            attempt_ids = select(evaluations.c.attempt_id).where(evaluations.c.job_id.in_(job_ids))
            connection.execute(artifacts.delete().where(artifacts.c.attempt_id.in_(attempt_ids)))
            connection.execute(evaluations.delete().where(evaluations.c.job_id.in_(job_ids)))
            connection.execute(attempts.delete().where(attempts.c.job_id.in_(job_ids)))
            connection.execute(proposals.delete().where(proposals.c.job_id.in_(job_ids)))
            connection.execute(repository_analyses.delete().where(repository_analyses.c.job_id.in_(job_ids)))
            connection.execute(reproduction_reports.delete().where(reproduction_reports.c.job_id.in_(job_ids)))
            connection.execute(workspaces.delete().where(workspaces.c.job_id.in_(job_ids)))
            connection.execute(outcomes.delete().where(outcomes.c.job_id.in_(job_ids)))
            connection.execute(leases.delete().where(leases.c.job_id.in_(job_ids)))
            connection.execute(retries.delete().where(
                retries.c.session_id.in_(session_ids) | retries.c.prior_session_id.in_(session_ids),
            ))
            connection.execute(session_events.delete().where(session_events.c.session_id.in_(session_ids)))
            connection.execute(worker_jobs.delete().where(worker_jobs.c.id.in_(job_ids)))
            connection.execute(targets.delete().where(targets.c.session_id.in_(session_ids)))
            connection.execute(repair_sessions.delete().where(repair_sessions.c.id.in_(session_ids)))
            connection.execute(execution_authorizations.delete().where(execution_authorizations.c.id.in_(auth_ids)))

    def diff(self, principal: str, session_id: UUID, attempt_id: str | None = None,
             *, target_id: str | None = None) -> bytes:
        diff, _ = self.patch_download(principal, session_id, attempt_id, target_id=target_id)
        return diff

    def patch_download(self, principal: str, session_id: UUID, attempt_id: str | None = None,
                       *, target_id: str | None = None) -> tuple[bytes, dict | None]:
        snapshot = self.details(principal, session_id, target_id=target_id)
        report = snapshot.get("report") or {}
        attempt = report.get("attempt")
        if not attempt or (attempt_id is not None and attempt_id != attempt["id"]):
            raise IntakeError(404, "DIFF_UNAVAILABLE", "There is no policy-cleared patch for this session")
        with self.engine.connect() as connection:
            row = connection.execute(
                select(artifacts).where(artifacts.c.attempt_id == attempt["id"])
            ).mappings().one_or_none()
            if row is None:
                raise IntakeError(404, "DIFF_UNAVAILABLE", "There is no policy-cleared patch for this session")
            if utc(row["expires_at"]) <= now(connection) or row["content"] is None:
                raise IntakeError(410, "DIFF_EXPIRED", "The exact patch has expired")
            if row["sha256"] != attempt["diff_sha256"] or sha256(row["content"]) != row["sha256"]:
                raise IntakeError(409, "DIFF_INTEGRITY_FAILURE", "The stored patch did not match its recorded hash")
            return row["content"], report.get("verification")

    def events(self, principal: str, session_id: UUID, cursor: int, *, target_id: str | None = None):
        snapshot = self.session(principal, session_id, target_id=target_id)
        last = snapshot["event_sequence"]
        if cursor > last:
            raise IntakeError(422, "INVALID_EVENT_CURSOR", "The event cursor is ahead of the session")
        with self.engine.connect() as connection:
            completed_at = connection.scalar(
                select(outcomes.c.completed_at).join(worker_jobs, worker_jobs.c.id == outcomes.c.job_id)
                .where(worker_jobs.c.session_id == session_id)
            )
            if completed_at and utc(completed_at) + EVENT_TTL <= now(connection):
                raise IntakeError(410, "REPAIR_EXPIRED", "The retained repair record has expired")
            rows = connection.execute(select(session_events).where(
                session_events.c.session_id == session_id, session_events.c.sequence > cursor,
            ).order_by(session_events.c.sequence).limit(100)).mappings().all()
        if cursor < last and (not rows or rows[0]["sequence"] != cursor + 1):
            raise IntakeError(409, "EVENT_HISTORY_RESET", "Reload the session snapshot to resume its event stream")
        return rows, snapshot["status"] not in ACTIVE_STATUSES and (not rows or rows[-1]["sequence"] >= last)
