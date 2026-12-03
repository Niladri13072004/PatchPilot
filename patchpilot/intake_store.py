"""Durable preflight previews and atomic repair authorization."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Connection, Engine, RowMapping, make_url
from sqlalchemy.exc import ArgumentError

from .intake_schema import (
    execution_authorizations as authorizations, issue_preflights as preflights,
    repair_projects as projects, repair_sessions as sessions, repositories,
    session_events, worker_jobs,
)
from .repair_target import repair_target, targets


PREVIEW_TTL = timedelta(minutes=30)
MAX_ACTIVE_SESSIONS = 4
INTAKE_LOCK = 1346458452
ACTIVE_STATUSES = ("QUEUED", "RUNNING", "RECOVERING", "CLEANING_UP", "CANCELLING")


class IntakeError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def database_engine(raw_url: str) -> Engine:
    try:
        url = make_url(raw_url)
    except ArgumentError:
        raise ValueError("DATABASE_URL must point to PostgreSQL using Psycopg") from None
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    if url.drivername != "postgresql+psycopg":
        raise ValueError("DATABASE_URL must point to PostgreSQL using Psycopg")
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def now(connection: Connection) -> datetime:
    if connection.dialect.name == "postgresql":
        return connection.scalar(select(func.clock_timestamp()))
    return datetime.now(UTC)


def session_select():
    return select(
        sessions.c.id.label("session_id"), sessions.c.status, sessions.c.event_sequence,
        authorizations.c.base_commit_sha, authorizations.c.target_ref, authorizations.c.github_repository_id,
        authorizations.c.issue_number, targets.c.repository, targets.c.issue_url, targets.c.issue_title,
    ).join(authorizations, sessions.c.authorization_id == authorizations.c.id).join(
        targets, targets.c.session_id == sessions.c.id,
    )


def session_view(row) -> dict:
    return {
        **dict(row),
        "target": repair_target(
            row["github_repository_id"], row["repository"], row["issue_number"],
            row["issue_url"], row["target_ref"], row["base_commit_sha"],
        ),
    }


class IntakeStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    @contextmanager
    def _write(self):
        with self.engine.begin() as connection:
            if connection.dialect.name == "sqlite":
                # SQLite has no row-level SELECT FOR UPDATE. Serialize writers before reading.
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            yield connection

    def save_preflight(self, data: dict) -> datetime:
        with self.engine.begin() as connection:
            current = now(connection)
            expires = current + PREVIEW_TTL
            connection.execute(preflights.delete().where(preflights.c.expires_at <= current))
            connection.execute(preflights.insert(), {**data, "expires_at": expires})
        return expires

    def preview(self, principal: str, preflight_id: UUID, *, connection: Connection | None = None) -> RowMapping:
        statement = select(preflights).where(preflights.c.id == preflight_id, preflights.c.principal_id == principal)
        if connection is None:
            with self.engine.connect() as reader:
                row = reader.execute(statement).mappings().one_or_none()
                current = now(reader)
        else:
            row = connection.execute(statement.with_for_update()).mappings().one_or_none()
            current = now(connection)
        if row is None or utc(row["expires_at"]) <= current:
            raise IntakeError(409, "PREFLIGHT_STALE", "Run GitHub preflight again before authorizing repair")
        return row

    def replay(self, principal: str, key: str, request_hash: str) -> dict | None:
        with self.engine.connect() as connection:
            return self._replay(connection, principal, key, request_hash)

    def _replay(self, connection: Connection, principal: str, key: str, request_hash: str) -> dict | None:
        receipt = connection.execute(
            session_select().add_columns(authorizations.c.request_sha256)
            .where(authorizations.c.principal_id == principal, authorizations.c.idempotency_key == key),
        ).mappings().one_or_none()
        if receipt is not None and receipt["request_sha256"] != request_hash:
            raise IntakeError(409, "IDEMPOTENCY_KEY_REUSED", "Use a new idempotency key for a different repair request")
        return session_view(receipt) if receipt is not None else None

    def enqueue(
        self, principal: str, preview: RowMapping, key: str, request_hash: str,
        sandbox_policy: dict, provider_disclosure: dict, *, retry_of: UUID | None = None,
    ) -> dict:
        with self._write() as connection:
            if connection.dialect.name == "postgresql":
                # Serializes admission and quota checks for the single local operator.
                # No GitHub or model requests run while this transaction holds the lock.
                connection.execute(select(func.pg_advisory_xact_lock(INTAKE_LOCK)))
            existing = self._replay(connection, principal, key, request_hash)
            if existing is not None:
                return existing

            live_preview = self.preview(principal, preview["id"], connection=connection)
            if live_preview != preview:
                raise IntakeError(409, "PREFLIGHT_STALE", "The preview changed. Run GitHub preflight again")
            if connection.scalar(select(authorizations.c.id).where(authorizations.c.preflight_id == preview["id"])):
                raise IntakeError(409, "PREFLIGHT_ALREADY_USED", "This preview already authorized a repair")
            if retry_of is not None:
                from .worker_schema import evaluations, retries
                source = connection.execute(
                    select(sessions.c.status, authorizations.c.github_repository_id, authorizations.c.issue_number,
                           evaluations.c.report)
                    .join(authorizations, sessions.c.authorization_id == authorizations.c.id)
                    .join(worker_jobs, worker_jobs.c.session_id == sessions.c.id)
                    .outerjoin(evaluations, evaluations.c.job_id == worker_jobs.c.id)
                    .where(sessions.c.id == retry_of, sessions.c.principal_id == principal)
                ).mappings().first()
                if source is None:
                    raise IntakeError(404, "REPAIR_NOT_FOUND", "Repair session not found")
                eligible = source["status"] == "ERRORED" or (
                    source["status"] == "COMPLETED" and source["report"]
                    and source["report"]["verdict"] in {"FAILED", "UNVERIFIED", "INCONCLUSIVE"}
                )
                if not eligible or (source["github_repository_id"], source["issue_number"]) != (
                    preview["github_repository_id"], preview["issue_number"],
                ):
                    raise IntakeError(409, "RETRY_NOT_ELIGIBLE", "This repair cannot retry against the selected preview")
            active_count = connection.scalar(
                select(func.count()).select_from(sessions).where(
                    sessions.c.principal_id == principal, sessions.c.status.in_(ACTIVE_STATUSES)
                )
            )
            if active_count >= MAX_ACTIVE_SESSIONS:
                raise IntakeError(429, "REPAIR_QUOTA_EXCEEDED", "The active repair queue is full")
            if preview["mode"] == "HOSTED_ALLOWLIST":
                total_active = connection.scalar(
                    select(func.count()).select_from(sessions).where(sessions.c.status.in_(ACTIVE_STATUSES))
                )
                if active_count >= 2 or total_active >= MAX_ACTIVE_SESSIONS:
                    raise IntakeError(429, "REPAIR_QUOTA_EXCEEDED", "The hosted repair queue is full")

            created_at = now(connection)
            repository_id = connection.scalar(
                select(repositories.c.id).where(repositories.c.github_repository_id == preview["github_repository_id"])
            )
            if repository_id is None:
                repository_id = uuid4()
                connection.execute(repositories.insert().values(
                    id=repository_id, github_repository_id=preview["github_repository_id"], slug=preview["repository"],
                ))
            project_id = connection.scalar(
                select(projects.c.id).where(
                    projects.c.repository_id == repository_id, projects.c.issue_number == preview["issue_number"],
                )
            )
            if project_id is None:
                project_id = uuid4()
                connection.execute(projects.insert().values(
                    id=project_id, repository_id=repository_id, issue_number=preview["issue_number"],
                    issue_url=preview["issue_url"], issue_title=preview["issue_title"],
                ))

            authorization_id, session_id, job_id = uuid4(), uuid4(), uuid4()
            connection.execute(authorizations.insert().values(
                id=authorization_id, principal_id=principal, preflight_id=preview["id"],
                idempotency_key=key, request_sha256=request_hash,
                github_repository_id=preview["github_repository_id"], issue_number=preview["issue_number"],
                target_ref=preview["target_ref"], base_commit_sha=preview["base_commit_sha"], mode=preview["mode"],
                sandbox_policy=sandbox_policy, model_disclosure=provider_disclosure,
                policy_sha256=preview["policy_sha256"], provider_disclosure_sha256=preview["provider_disclosure_sha256"],
                consented_at=created_at,
            ))
            connection.execute(sessions.insert().values(
                id=session_id, project_id=project_id, authorization_id=authorization_id, principal_id=principal,
                status="QUEUED", event_sequence=1, created_at=created_at,
            ))
            connection.execute(targets.insert().values(
                session_id=session_id, repository=preview["repository"], issue_url=preview["issue_url"],
                issue_title=preview["issue_title"],
            ))
            connection.execute(worker_jobs.insert().values(
                id=job_id, session_id=session_id, state="READY", generation=0, created_at=created_at,
            ))
            if retry_of is not None:
                connection.execute(retries.insert().values(session_id=session_id, prior_session_id=retry_of))
            connection.execute(session_events.insert().values(
                session_id=session_id, sequence=1, kind="SESSION_QUEUED", created_at=created_at,
                payload={"base_commit_sha": preview["base_commit_sha"]},
            ))
            receipt = connection.execute(session_select().where(sessions.c.id == session_id)).mappings().one()
            return session_view(receipt)

    def session(self, principal: str, session_id: UUID, *, target_id: str | None = None) -> dict:
        with self.engine.connect() as connection:
            row = connection.execute(
                session_select()
                .where(sessions.c.principal_id == principal, sessions.c.id == session_id),
            ).mappings().one_or_none()
        if row is None:
            raise IntakeError(404, "REPAIR_NOT_FOUND", "Repair session not found")
        session = session_view(row)
        if target_id is not None and target_id != session["target"]["target_id"]:
            raise IntakeError(404, "REPAIR_TARGET_MISMATCH", "This repair does not belong to the selected issue and revision")
        return session
