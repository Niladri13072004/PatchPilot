from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateSchema, DropSchema

from patchpilot.api import ApprovedFixture, PreviewPolicy, create_app
from patchpilot.intake_schema import (
    execution_authorizations, issue_preflights, metadata, repair_sessions, session_events, worker_jobs,
)
from patchpilot.intake_store import IntakeStore, database_engine
from patchpilot.repair_target import targets
from test_preflight import API_PATH, COMMIT_SHA, IMAGE_DIGEST, ISSUE_URL, SHA_MEDIA_TYPE, FixtureGitHub


REPAIR_PATH = "/api/v1/repairs"
APPROVED_POLICY = PreviewPolicy(approved_fixture=ApprovedFixture(
    repository_id=42, issue_number=7, base_commit_sha=COMMIT_SHA, sandbox_image_digest=IMAGE_DIGEST,
))


def app_client(github, engine, policy=APPROVED_POLICY):
    return TestClient(
        create_app(github, policy, IntakeStore(engine)),
        base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
    )


def request_body(client):
    response = client.post(API_PATH, json={"issue_url": ISSUE_URL})
    response.raise_for_status()
    return {
        "preflight_id": response.json()["preflight_id"],
        "confirmed_base_commit_sha": response.json()["base_commit_sha"],
        "authorize_execution": True,
    }


def start(client, body, key="one-repair"):
    return client.post(REPAIR_PATH, json=body, headers={"Idempotency-Key": key})


class RepairIntakeTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(self.folder.name) / 'intake.db'}")
        self.addCleanup(self.engine.dispose)
        metadata.create_all(self.engine)
        targets.create(self.engine)
        self.github = FixtureGitHub()
        self.client = app_client(self.github, self.engine)

    def counts(self):
        with self.engine.connect() as connection:
            return tuple(connection.scalar(select(func.count()).select_from(table)) for table in (
                execution_authorizations, repair_sessions, worker_jobs, session_events,
            ))

    def test_preflight_then_confirmation_creates_durable_job_and_initial_event(self):
        body = request_body(self.client)
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        self.assertEqual(len(self.github.requests), 3)

        response = start(self.client, body)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.counts(), (1, 1, 1, 1))
        self.assertEqual(len(self.github.requests), 6)
        receipt = response.json()
        self.assertEqual((receipt["status"], receipt["verdict"], receipt["event_sequence"]), ("QUEUED", None, 1))
        self.assertEqual(receipt["base_commit_sha"], COMMIT_SHA)
        restarted = app_client(self.github, self.engine)
        self.assertEqual(restarted.get(f"{REPAIR_PATH}/{receipt['session_id']}").json(), receipt)

        with self.engine.connect() as connection:
            job = connection.execute(select(worker_jobs)).mappings().one()
            event_row = connection.execute(select(session_events)).mappings().one()
            granted = connection.execute(select(execution_authorizations)).mappings().one()
        self.assertEqual((job["state"], job["generation"], event_row["sequence"]), ("READY", 0, 1))
        self.assertEqual(job["session_id"], UUID(receipt["session_id"]))
        self.assertEqual(event_row["session_id"], job["session_id"])
        self.assertEqual(granted["sandbox_policy"]["sandbox_image_digest"], IMAGE_DIGEST)
        self.assertEqual(granted["model_disclosure"]["provider"], "OpenRouter")

    def test_replay_survives_preview_expiry_and_does_not_repeat_network_lookup(self):
        body = request_body(self.client)
        first = start(self.client, body)
        with self.engine.begin() as connection:
            connection.execute(issue_preflights.delete())
        replay = start(self.client, body)
        self.assertEqual(replay.status_code, 202)
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(len(self.github.requests), 6)
        self.assertEqual(self.counts(), (1, 1, 1, 1))

    def test_declined_wrong_sha_or_expired_preview_cannot_authorize(self):
        body = request_body(self.client)
        for mutation, code in (
            ({"authorize_execution": False}, "EXECUTION_AUTHORIZATION_REQUIRED"),
            ({"confirmed_base_commit_sha": "d" * 40}, "CONFIRMED_SHA_MISMATCH"),
        ):
            response = start(self.client, {**body, **mutation})
            self.assertEqual(response.json()["error"]["code"], code)
        with self.engine.begin() as connection:
            connection.execute(issue_preflights.update().values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        response = start(self.client, body)
        self.assertEqual(response.json()["error"]["code"], "PREFLIGHT_STALE")
        self.assertEqual(len(self.github.requests), 3)
        self.assertEqual(self.counts(), (0, 0, 0, 0))

    def test_denied_policy_changed_policy_or_moved_branch_cannot_authorize(self):
        denied = app_client(self.github, self.engine, PreviewPolicy())
        response = start(denied, request_body(denied))
        self.assertEqual(response.json()["error"]["code"], "REPAIR_NOT_ELIGIBLE")

        body = request_body(self.client)
        fixture = APPROVED_POLICY.approved_fixture.model_copy(update={"sandbox_image_digest": "sha256:" + "d" * 64})
        changed = app_client(self.github, self.engine, PreviewPolicy(approved_fixture=fixture))
        response = start(changed, body)
        self.assertEqual(response.json()["error"]["code"], "PREFLIGHT_POLICY_CHANGED")
        self.github.sha = "d" * 40
        response = start(self.client, body)
        self.assertEqual(response.json()["error"]["code"], "TARGET_REF_CHANGED")
        self.assertEqual(self.counts(), (0, 0, 0, 0))

    def test_idempotency_key_and_preview_cannot_be_repurposed(self):
        first = request_body(self.client)
        second = request_body(self.client)
        self.assertEqual(start(self.client, first).status_code, 202)
        response = start(self.client, second)
        self.assertEqual(response.json()["error"]["code"], "IDEMPOTENCY_KEY_REUSED")
        response = start(self.client, first, "another-key")
        self.assertEqual(response.json()["error"]["code"], "PREFLIGHT_ALREADY_USED")
        self.assertEqual(self.counts(), (1, 1, 1, 1))

    def test_active_queue_quota(self):
        for index in range(4):
            self.assertEqual(start(self.client, request_body(self.client), f"repair-{index}").status_code, 202)
        response = start(self.client, request_body(self.client), "repair-extra")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(self.counts(), (4, 4, 4, 4))

    def test_error_writing_initial_event_rolls_back_entire_authorization(self):
        body = request_body(self.client)

        def fail_event(connection, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO session_events"):
                raise SQLAlchemyError("private test database details")

        event.listen(self.engine, "before_cursor_execute", fail_event)
        try:
            response = start(self.client, body)
        finally:
            event.remove(self.engine, "before_cursor_execute", fail_event)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private test database details", response.text)
        self.assertEqual(self.counts(), (0, 0, 0, 0))
        self.assertEqual(start(self.client, body).status_code, 202)


@unittest.skipUnless(os.environ.get("PATCHPILOT_TEST_DATABASE_URL"), "requires a PostgreSQL test database")
class PostgreSQLRepairIntakeTests(unittest.TestCase):
    def test_concurrent_confirmations_share_one_receipt_and_job(self):
        root = database_engine(os.environ["PATCHPILOT_TEST_DATABASE_URL"])
        schema = "patchpilot_intake_test_" + uuid4().hex
        try:
            with root.begin() as connection:
                connection.execute(CreateSchema(schema))
            engine = root.execution_options(schema_translate_map={None: schema})
            metadata.create_all(engine)
            targets.create(engine)

            class ConcurrentGitHub(FixtureGitHub):
                rendezvous = None

                def _read(self, path, accept, missing_code, *, limit):
                    if accept == SHA_MEDIA_TYPE and self.rendezvous is not None:
                        self.rendezvous.wait(timeout=10)
                    return super()._read(path, accept, missing_code, limit=limit)

            github = ConcurrentGitHub()
            client = app_client(github, engine)
            body = request_body(client)
            github.rendezvous = Barrier(2)
            with ThreadPoolExecutor(max_workers=2) as executor:
                first, second = list(executor.map(lambda _: start(client, body), range(2)))
            self.assertEqual((first.status_code, second.status_code), (202, 202))
            self.assertEqual(first.json(), second.json())
            with engine.connect() as connection:
                for table in (execution_authorizations, repair_sessions, worker_jobs, session_events):
                    self.assertEqual(connection.scalar(select(func.count()).select_from(table)), 1)
        finally:
            with root.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True, if_exists=True))
            root.dispose()
