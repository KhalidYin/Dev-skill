"""Exercise Antigravity manifest registration and safe link migration."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'register_antigravity.py'


class AntigravityInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='antigravity-install-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / 'project with spaces'
        self.config = self.root / 'config'
        self.config.mkdir()
        self.manifest = self.config / 'skills.json'
        for name in ('first-skill', 'second-skill'):
            skill = self.project / name
            skill.mkdir(parents=True)
            (skill / 'SKILL.md').write_text(
                f'---\nname: {name}\ndescription: Test fixture\n---\n', encoding='utf-8')

    def invoke(self, *args):
        return subprocess.run(
            [sys.executable, '-X', 'utf8', str(SCRIPT), '--config-root', str(self.config),
             '--project-root', str(self.project), *args],
            capture_output=True, text=True, encoding='utf-8', timeout=30,
        )

    def read_manifest(self):
        return json.loads(self.manifest.read_text(encoding='utf-8'))

    def link_directory(self, target, source):
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.name != 'nt':
            target.symlink_to(source, target_is_directory=True)
            return
        shell = shutil.which('pwsh') or shutil.which('powershell')
        self.assertIsNotNone(shell)
        quoted_target = str(target).replace("'", "''")
        quoted_source = str(source).replace("'", "''")
        subprocess.run(
            [shell, '-NoProfile', '-Command',
             f"New-Item -ItemType Junction -Path '{quoted_target}' -Target '{quoted_source}' | Out-Null"],
            check=True, capture_output=True, timeout=30,
        )

    def test_full_registration_scans_real_directories_and_is_idempotent(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = self.read_manifest()['entries'][0]
        self.assertEqual(Path(entry['path']), self.project)
        discovered = sorted(p.name for p in Path(entry['path']).iterdir() if (p/'SKILL.md').is_file())
        self.assertEqual(discovered, ['first-skill', 'second-skill'])
        original = self.manifest.read_bytes()
        self.assertEqual(self.invoke().returncode, 0)
        self.assertEqual(original, self.manifest.read_bytes())

    def test_preserves_existing_entries_inheritance_and_filters(self):
        payload = {'inherits': [{'path': '~/team/skills.json'}], 'entries': [
            {'path': '../team', 'include_only': ['team-.*'], 'exclude': ['old-.*']},
            {'path': self.project.as_posix(), 'include_only': ['first-skill']},
        ]}
        self.manifest.write_text(json.dumps(payload), encoding='utf-8')
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = self.read_manifest()
        self.assertEqual(actual['inherits'], payload['inherits'])
        self.assertEqual(actual['entries'][:-1], payload['entries'])
        self.assertEqual(actual['entries'][-1], {'path': self.project.as_posix()})

    def test_single_skill_registration_preserves_scope(self):
        self.assertEqual(self.invoke('--skill', 'second-skill').returncode, 0)
        self.assertEqual(self.read_manifest()['entries'], [
            {'path': self.project.as_posix(), 'include_only': ['second-skill']}])
        original = self.manifest.read_bytes()
        self.assertEqual(self.invoke('--skill', 'second-skill').returncode, 0)
        self.assertEqual(original, self.manifest.read_bytes())

    def test_invalid_json_and_invalid_selection_leave_configuration_intact(self):
        self.manifest.write_text('{broken', encoding='utf-8')
        self.assertNotEqual(self.invoke().returncode, 0)
        self.assertEqual(self.manifest.read_text(encoding='utf-8'), '{broken')
        self.manifest.write_text('{"entries": []}', encoding='utf-8')
        self.assertNotEqual(self.invoke('--skill', '../unrelated').returncode, 0)
        self.assertEqual(self.read_manifest(), {'entries': []})

    def test_migration_removes_only_matching_links_and_preserves_sources(self):
        legacy = self.config / 'skills'
        source = self.project / 'first-skill'
        target = legacy / 'first-skill'
        self.link_directory(target, source)
        other = self.root / 'independent-source'
        other.mkdir()
        marker = other / 'keep.txt'
        marker.write_text('keep', encoding='utf-8')
        unrelated_link = legacy / 'second-skill'
        self.link_directory(unrelated_link, other)
        copy = legacy / 'independent-copy'
        copy.mkdir()
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())
        self.assertTrue((source / 'SKILL.md').is_file())
        self.assertTrue(copy.is_dir())
        self.assertTrue(unrelated_link.is_dir())
        self.assertEqual(marker.read_text(encoding='utf-8'), 'keep')
        # Remove this test's remaining link without following it during temp cleanup.
        if os.name == 'nt':
            os.rmdir(unrelated_link)
        else:
            unrelated_link.unlink()


if __name__ == '__main__':
    unittest.main()
