import hashlib
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from patchpilot.github import GitHubClient, GitHubError, PublicRepository
from patchpilot.workspace import WorkspaceError, WorkspaceManager


class WorkspaceTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "managed"
        self.manager = WorkspaceManager(self.root, max_bytes=1024 * 1024)
        self.session, self.attempt = uuid4(), uuid4()
        self.sha, self.tree = "a" * 40, "b" * 40
        self.repo = PublicRepository(42, "example/repo", "main", self.sha)
        self.content = b"hello\n"
        blob = hashlib.sha1(b"blob 6\0" + self.content, usedforsecurity=False).hexdigest()
        self.commit = {"sha": self.sha, "tree": {"sha": self.tree}}
        self.tree_response = {"sha": self.tree, "truncated": False,
                              "tree": [{"path": "readme.txt", "type": "blob", "mode": "100644",
                                        "sha": blob, "size": len(self.content)}]}
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            info = tarfile.TarInfo("repo/readme.txt")
            info.size = len(self.content)
            archive.addfile(info, io.BytesIO(self.content))
        self.archive = stream.getvalue()

    def prepare(self, tree=None, cancel=None):
        responses = [self.commit, tree or self.tree_response]
        with patch.object(GitHubClient, "_read_json", side_effect=responses), patch(
            "patchpilot.workspace.build_opener"
        ) as opener:
            opener.return_value.open.return_value = io.BytesIO(self.archive)
            return self.manager.prepare(self.session, self.attempt, self.repo, cancelled=cancel)

    def test_snapshot_content_and_cleanup(self):
        result = self.prepare()
        self.assertEqual((Path(result["path"]) / "readme.txt").read_bytes(), self.content)
        self.assertEqual(result["base_commit_sha"], self.sha)
        self.manager.cleanup(self.session, self.attempt)
        self.assertFalse(Path(result["path"]).exists())

    def test_rejects_mismatched_tree_and_cleans(self):
        with self.assertRaises(WorkspaceError):
            self.prepare({**self.tree_response, "sha": "c" * 40})
        self.assertFalse(self.manager._path(self.session, self.attempt).exists())

    def test_cancellation_and_limits_clean_up(self):
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(WorkspaceError):
            self.prepare(cancel=cancelled)
        self.assertFalse(self.manager._path(self.session, self.attempt).exists())
        self.manager.max_files = 0
        with self.assertRaises(WorkspaceError):
            self.prepare()

    def test_does_not_delete_unowned_directory(self):
        path = self.manager._path(self.session, self.attempt)
        path.mkdir()
        (path / "user.txt").write_text("keep")
        with self.assertRaises(WorkspaceError):
            self.manager.cleanup(self.session, self.attempt)
        self.assertTrue((path / "user.txt").exists())

    def test_invalid_urls_are_rejected(self):
        client = GitHubClient()
        for url in ("https://evil.test/a/b", "https://github.com/a/b/issues/1", "file:///tmp/repo"):
            with self.subTest(url=url), self.assertRaises(GitHubError):
                client.resolve_repository(url)

    def test_archive_rejects_unsafe_names(self):
        for name in ("repo/../readme.txt", "repo/.Git/config", "repo/aux.txt", "repo/unsafe:stream"):
            with self.subTest(name=name):
                stream = io.BytesIO()
                with tarfile.open(fileobj=stream, mode="w:gz") as archive:
                    info = tarfile.TarInfo(name)
                    info.size = len(self.content)
                    archive.addfile(info, io.BytesIO(self.content))
                self.archive = stream.getvalue()
                with self.assertRaises(WorkspaceError):
                    self.prepare()
                self.assertFalse(self.manager._path(self.session, self.attempt).exists())

    def test_archive_rejects_links_even_when_the_link_name_is_an_approved_file(self):
        outside = Path(self.directory.name) / "outside.txt"
        outside.write_bytes(b"synthetic canary")
        for member_type in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            with self.subTest(member_type=member_type):
                stream = io.BytesIO()
                with tarfile.open(fileobj=stream, mode="w:gz") as archive:
                    entry = tarfile.TarInfo("repo/readme.txt")
                    entry.type = member_type
                    entry.linkname = str(outside)
                    archive.addfile(entry)
                self.archive = stream.getvalue()
                with self.assertRaisesRegex(WorkspaceError, "unexpected file or link"):
                    self.prepare()
                self.assertFalse(self.manager._path(self.session, self.attempt).exists())
                self.assertEqual(outside.read_bytes(), b"synthetic canary")
