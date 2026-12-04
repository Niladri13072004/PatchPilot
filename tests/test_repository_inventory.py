from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from patchpilot.repository_inventory import InventoryLimits, inventory


class RepositoryInventoryTests(unittest.TestCase):
    def test_bounded_inventory_skips_secrets_binary_and_excluded_directories(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'node_modules').mkdir()
            (root / 'node_modules' / 'hidden.js').write_text('ignored')
            (root / 'src').mkdir()
            (root / 'src' / 'app.ts').write_text('export const answer = 42;')
            (root / 'src' / 'app.test.ts').write_text('test code')
            (root / 'src' / 'binary.js').write_bytes(b'hello\0world')
            (root / '.env').write_text('secret')
            (root / 'AGENTS.md').write_text('instructions are data')
            report, texts = inventory(root, secure=False)
            by_path = {item['path']: item for item in report['files']}
            self.assertEqual(by_path['node_modules']['skipped'], 'excluded_directory')
            self.assertEqual(by_path['.env']['skipped'], 'sensitive_filename')
            self.assertEqual(by_path['src/binary.js']['skipped'], 'binary')
            self.assertEqual(by_path['src/app.ts']['language'], 'TypeScript')
            self.assertTrue(by_path['src/app.test.ts']['is_test'])
            self.assertTrue(by_path['AGENTS.md']['is_instruction'])
            self.assertNotIn('.env', texts)
            self.assertNotIn('node_modules/hidden.js', texts)

    def test_limits_and_lease_check(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'a.py').write_text('a' * 20)
            (root / 'b.py').write_text('b' * 4)
            report, texts = inventory(root, limits=InventoryLimits(max_file_bytes=10, max_total_bytes=3), secure=False)
            self.assertEqual([x['skipped'] for x in report['files']], ['file_size_limit', 'total_bytes_limit'])
            self.assertEqual(texts, {})
            with self.assertRaises(ValueError):
                inventory(root, limits=InventoryLimits(max_files=1), secure=False)
            def revoked():
                raise RuntimeError('lease revoked')
            with self.assertRaisesRegex(RuntimeError, 'lease revoked'):
                inventory(root, check=revoked, secure=False)
