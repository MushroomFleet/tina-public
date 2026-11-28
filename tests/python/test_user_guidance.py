"""Port of tests/TINA.UserGuidance.Tests.ps1. Every test targets a temp dir —
never the real ~/.claude/CLAUDE.md."""
import os
import pwd
import re
import unittest
from pathlib import Path

from _support import TinaTestCase, tina

BEGIN = '<!-- TINA:BEGIN — managed by Update-TINAUserGuidance; edits inside are overwritten -->'


class UpdateUserGuidance(TinaTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.target = cls.tmp / 'fake-home' / '.claude' / 'CLAUDE.md'
        cls.real = Path(pwd.getpwuid(os.getuid()).pw_dir) / '.claude' / 'CLAUDE.md'
        cls.real_before = cls.real.read_bytes() if cls.real.exists() else None

    @classmethod
    def tearDownClass(cls):
        real = cls.real
        now = real.read_bytes() if real.exists() else None
        assert now == cls.real_before, 'tests touched the real ~/.claude/CLAUDE.md!'
        super().tearDownClass()

    def test_01_previews_without_creating_anything(self):
        p = self.tmp / 'preview-only' / 'CLAUDE.md'
        r = tina.update_user_guidance(path=p, preview=True)
        self.assertTrue(r.preview)
        self.assertIn('TINA:BEGIN', r.block)
        self.assertFalse(p.exists())

    def test_02_creates_the_file_and_parent_directory_when_absent(self):
        r = tina.update_user_guidance(path=self.target)
        self.assertTrue(r.created)
        self.assertFalse(r.updated)
        c = self.target.read_text(encoding='utf-8')
        self.assertIn('TINA:BEGIN', c)
        self.assertIn('TINA:END', c)

    def test_03_includes_the_module_path_and_the_invocation_rules(self):
        c = self.target.read_text(encoding='utf-8')
        self.assertIn('tina.py', c)
        self.assertIn('import tina', c)
        self.assertIn('bin/tina run', c)

    def test_04_lists_graduated_capabilities_from_provenance(self):
        c = self.target.read_text(encoding='utf-8')
        graduates = tina.get_provenance()
        if graduates:
            self.assertIn(graduates[0]['function'], c)
        else:
            self.assertIn('none yet', c)

    def test_05_is_idempotent_second_run_replaces_never_appends(self):
        before = self.target.read_text(encoding='utf-8')
        r = tina.update_user_guidance(path=self.target)
        self.assertFalse(r.created)
        self.assertTrue(r.updated)
        after = self.target.read_text(encoding='utf-8')
        self.assertEqual(after.count('TINA:BEGIN'), 1)
        self.assertEqual(after.count('TINA:END'), 1)
        self.assertLessEqual(len(after), len(before) + 5)

    def test_06_preserves_pre_existing_user_content_outside_the_block(self):
        p = self.tmp / 'existing' / 'CLAUDE.md'
        p.parent.mkdir(parents=True)
        p.write_text('# My personal instructions\n\nAlways use British spelling.\nNever touch prod.')
        tina.update_user_guidance(path=p)
        c = p.read_text(encoding='utf-8')
        for s in ('My personal instructions', 'British spelling', 'Never touch prod', 'TINA:BEGIN'):
            self.assertIn(s, c)
        self.assertTrue(c.startswith('# My personal instructions\n\nAlways use British spelling.'))

    def test_07_preserves_surrounding_content_across_repeated_runs(self):
        p = self.tmp / 'sandwich' / 'CLAUDE.md'
        p.parent.mkdir(parents=True)
        p.write_text(f'TOP MARKER\n\n{BEGIN}\nstale\n<!-- TINA:END -->\n\nBOTTOM MARKER\n')
        tina.update_user_guidance(path=p)
        tina.update_user_guidance(path=p)
        c = p.read_text(encoding='utf-8')
        self.assertTrue(c.startswith('TOP MARKER\n\n'))
        self.assertTrue(c.endswith('\n\nBOTTOM MARKER\n'))
        self.assertNotIn('stale', c)
        self.assertEqual(len(re.findall('TINA:BEGIN', c)), 1)

    def test_08_block_with_backslashes_is_written_verbatim(self):
        # re.sub with a string replacement would mangle '\1' or '\g<0>'.
        p = self.tmp / 'escapes' / 'CLAUDE.md'
        p.parent.mkdir(parents=True)
        p.write_text(f'{BEGIN}\nold\n<!-- TINA:END -->\n')
        orig = tina.MODULE_ROOT, tina._REPO_ROOT
        tina._REPO_ROOT = Path(r'/odd\1\g<0>\repo')
        tina.MODULE_ROOT = tina._REPO_ROOT / 'TINA'
        try:
            r = tina.update_user_guidance(path=p)
        finally:
            tina.MODULE_ROOT, tina._REPO_ROOT = orig
        self.assertIn('\\g<0>', r.block)
        self.assertIn(r.block, p.read_text(encoding='utf-8'))

    def test_08b_preserves_crlf_line_endings_outside_the_block(self):
        p = self.tmp / 'crlf' / 'CLAUDE.md'
        p.parent.mkdir(parents=True)
        p.write_bytes(b'# Mine\r\n\r\nline two\r\n')
        tina.update_user_guidance(path=p)
        tina.update_user_guidance(path=p)
        self.assertTrue(p.read_bytes().startswith(b'# Mine\r\n\r\nline two'))

    def test_08c_default_path_honours_home(self):
        r = tina.update_user_guidance(preview=True)
        self.assertTrue(r.path.startswith(os.environ['HOME']))

    def test_09_stays_small_it_loads_into_every_session(self):
        r = tina.update_user_guidance(path=self.target)
        self.assertLess(len(r.block), 2000)

    def test_10_logs_started_and_terminal_events(self):
        tina.update_user_guidance(path=self.target)
        e = tina.get_log(function='update_user_guidance', status='succeeded')[-1]
        self.assertTrue(e['data']['replaced_block'])
        self.assertGreaterEqual(e['duration_ms'], 0)


if __name__ == '__main__':
    unittest.main(sortTestMethodsUsing=None)
