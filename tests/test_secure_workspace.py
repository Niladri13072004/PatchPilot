import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from patchpilot.repository_inventory import inventory
from patchpilot.secure_workspace import WorkspaceAccessUnavailable, open_root, open_beneath


@unittest.skipUnless(sys.platform.startswith('linux'), 'requires Linux openat2')
class SecureWorkspaceTests(unittest.TestCase):
    def test_verified_snapshot_rejects_same_size_replacement_and_wrong_root(self):
        from hashlib import sha256
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.js'
            source.write_bytes(b'original')
            verified = {'source.js': sha256(b'original').hexdigest()}
            info = root.stat()
            identity = (info.st_dev, info.st_ino)
            self.assertEqual(inventory(root, verified_files=verified, root_identity=identity)[1],
                             {'source.js': 'original'})
            source.unlink()
            source.write_bytes(b'replaced')
            with self.assertRaisesRegex(ValueError, 'differs from verified snapshot'):
                inventory(root, verified_files=verified, root_identity=identity)
            newer = root / 'newer'
            newer.mkdir()
            with self.assertRaisesRegex(ValueError, 'root differs'):
                inventory(newer, verified_files=verified, root_identity=identity)

    def test_file_symlink_and_hardlink_are_not_read(self):
        with TemporaryDirectory() as folder, TemporaryDirectory() as other:
            root, outside = Path(folder), Path(other)
            target = outside / 'secret.js'
            target.write_text('secret data', encoding='utf-8')
            (root / 'link.js').symlink_to(target)
            report, texts = inventory(root, secure=True)
            self.assertEqual(texts, {})
            self.assertIn(report['files'][0]['skipped'], {'link', 'unsafe_or_changed'})
            os.link(target, root / 'hard.js')
            with self.assertRaises(ValueError):
                inventory(root, secure=True)

    def test_directory_replacement_during_access_fails_closed(self):
        from patchpilot import repository_inventory as module
        with TemporaryDirectory() as folder, TemporaryDirectory() as other:
            root, outside = Path(folder), Path(other)
            directory = root / 'nested'
            directory.mkdir()
            (directory / 'a.js').write_text('safe', encoding='utf-8')
            (outside / 'a.js').write_text('outside', encoding='utf-8')
            read = module.read_regular
            def swap(fd, path, limit):
                directory.rename(root / 'old')
                directory.symlink_to(outside, target_is_directory=True)
                return read(fd, path, limit)
            with patch.object(module, 'read_regular', side_effect=swap):
                with self.assertRaises(OSError):
                    inventory(root, secure=True)

    def test_root_with_symlink_is_rejected(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'real').mkdir()
            (root / 'link').symlink_to(root / 'real', target_is_directory=True)
            with self.assertRaises(OSError):
                open_root(root / 'link')

    def test_filesystem_root_is_rejected(self):
        with self.assertRaises(ValueError):
            open_root('/')

    def test_parent_traversal_and_absolute_paths_are_rejected(self):
        with TemporaryDirectory() as folder:
            fd = open_root(folder)
            try:
                for name in ('../etc/passwd', '/etc/passwd', 'inner/../../escape'):
                    with self.subTest(name=name), self.assertRaises(ValueError):
                        open_beneath(fd, name, os.O_RDONLY)
            finally:
                os.close(fd)

    def test_directory_entry_limit_includes_directories(self):
        from patchpilot.repository_inventory import InventoryLimits
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for i in range(5):
                (root / ('d' + str(i))).mkdir()
            with self.assertRaisesRegex(ValueError, 'directory entry limit'):
                inventory(root, secure=True, limits=InventoryLimits(max_files=1))


@unittest.skipUnless(sys.platform == 'win32', 'Windows fail-closed behavior')
class WindowsWorkspaceTests(unittest.TestCase):
    def test_windows_access_fails_closed(self):
        with TemporaryDirectory() as folder:
            with self.assertRaises(WorkspaceAccessUnavailable):
                open_root(folder)

@unittest.skipUnless(sys.platform.startswith('linux'), 'requires Linux openat2')
class ConcurrentReplacementTests(unittest.TestCase):
    def test_concurrent_ancestor_replacement_never_reads_outside(self):
        from threading import Event, Thread
        from patchpilot.secure_workspace import read_regular
        with TemporaryDirectory() as folder, TemporaryDirectory() as other:
            root, outside = Path(folder), Path(other)
            (root / 'safe').mkdir()
            (root / 'safe' / 'item.js').write_bytes(b'inside')
            (outside / 'item.js').write_bytes(b'outside')
            (root / 'current').symlink_to(outside, target_is_directory=True)
            stop = Event()
            errors = []
            def swap():
                try:
                    while not stop.is_set():
                        os.replace(root / 'current', root / 'temporary')
                        os.replace(root / 'safe', root / 'current')
                        os.replace(root / 'current', root / 'safe')
                        os.replace(root / 'temporary', root / 'current')
                except OSError as exc:
                    errors.append(exc)
            fd = open_root(root)
            thread = Thread(target=swap)
            thread.start()
            try:
                for _ in range(1000):
                    try:
                        self.assertEqual(read_regular(fd, 'current/item.js', 32), b'inside')
                    except OSError:
                        pass
            finally:
                stop.set()
                thread.join(timeout=10)
                os.close(fd)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
