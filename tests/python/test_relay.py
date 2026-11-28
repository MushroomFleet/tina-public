"""Port of tests/TINA.Relay.Tests.ps1."""
import json
import shutil
import time
import unittest

from _support import REPO, TinaTestCase, tina


class RelayBase(TinaTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Isolated relay root with a copy of the real template.
        cls.relay = cls.tmp / 'relay'
        (cls.relay / 'templates').mkdir(parents=True)
        (cls.relay / 'staging').mkdir(parents=True)
        shutil.copy(REPO / 'relay' / 'templates' / 'SKILL-template.md', cls.relay / 'templates')
        cls.script = cls.tmp / 'do-thing.py'
        cls.script.write_text('import sys\nprint(sys.argv[1:])\n')


class NewSkillScaffold(RelayBase):
    def test_1_creates_skill_md_and_scripts_with_placeholders_filled(self):
        r = tina.new_skill_scaffold('do-thing', self.script, 'Does the thing.',
                                    relay_root=self.relay)
        md_path = tina.Path(r['skill_md'])
        self.assertTrue(md_path.exists())
        self.assertTrue(tina.Path(r['script']).exists())
        md = md_path.read_text(encoding='utf-8')
        self.assertIn('name: do-thing', md)
        self.assertIn('Does the thing.', md)
        self.assertIn('scripts/do-thing.py', md)
        self.assertNotIn('{{', md)

    def test_2_refuses_to_overwrite_an_existing_staging_folder(self):
        with self.assertRaisesRegex(tina.TINAError, 'already exists'):
            tina.new_skill_scaffold('do-thing', self.script, 'x', relay_root=self.relay)

    def test_rejects_a_missing_source_script(self):
        with self.assertRaisesRegex(tina.TINAError, 'not found'):
            tina.new_skill_scaffold('ghost', self.tmp / 'nope.py', 'x', relay_root=self.relay)

    def test_rejects_a_non_kebab_case_name(self):
        with self.assertRaises(ValueError):
            tina.new_skill_scaffold('Bad Name', self.script, 'x', relay_root=self.relay)


class RegisterAndProvenance(RelayBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.skills_root = cls.tmp / 'skills-source'
        cls.skill_path = tina.new_skill_scaffold('bake-thing', cls.script, 'Bake test.',
                                                 relay_root=cls.relay)['path']
        cls.evidence = cls.tmp / 'eval-report.json'
        cls.evidence.write_text('{"trigger_rate": 1.0}')

    def test_1_refuses_a_function_that_is_not_exported(self):
        with self.assertRaisesRegex(tina.TINAError, 'not an exported'):
            tina.register_baked_function('invoke_nonsense', self.skill_path, self.evidence,
                                         destination_root=self.skills_root)
        with self.assertRaisesRegex(tina.TINAError, 'not an exported'):
            tina.register_baked_function('_sanitize', self.skill_path, self.evidence,
                                         destination_root=self.skills_root)   # private

    def test_2_refuses_missing_eval_evidence(self):
        with self.assertRaisesRegex(tina.TINAError, 'mandatory'):
            tina.register_baked_function('get_info', self.skill_path, self.tmp / 'no-eval.json',
                                         destination_root=self.skills_root)

    def test_3_refuses_a_folder_without_skill_md(self):
        bare = self.tmp / 'not-a-skill'
        bare.mkdir(exist_ok=True)
        with self.assertRaisesRegex(tina.TINAError, 'SKILL.md'):
            tina.register_baked_function('get_info', bare, self.evidence,
                                         destination_root=self.skills_root)

    def test_4_registers_provenance_with_all_schema_fields(self):
        p = tina.register_baked_function('get_info', self.skill_path, self.evidence,
                                         notes='test bake', destination_root=self.skills_root)
        self.assertEqual(p['function'], 'get_info')
        self.assertEqual(p['skill'], 'bake-thing')
        self.assertTrue(p['first_baked_at'])
        self.assertTrue(p['grounding_ref'])
        self.assertTrue((self.skills_root / 'get_info' / 'SKILL.md').exists())
        on_disk = json.loads((self.skills_root / 'get_info' / 'provenance.json').read_text())
        self.assertEqual(set(on_disk), {'function', 'skill', 'skill_path_at_bake', 'eval_evidence',
                                        'first_baked_at', 'baked_at', 'git_commit', 'notes',
                                        'grounding_ref'})

    def test_5_preserves_first_baked_at_across_rebakes(self):
        before = next(p for p in tina.get_provenance(self.skills_root)
                      if p['function'] == 'get_info')['first_baked_at']
        time.sleep(0.05)
        p2 = tina.register_baked_function('get_info', self.skill_path, self.evidence,
                                          destination_root=self.skills_root)
        self.assertEqual(p2['first_baked_at'], before)
        self.assertNotEqual(p2['baked_at'], before)

    def test_6_get_provenance_lists_records_and_skips_corrupt_ones(self):
        corrupt = self.skills_root / 'broken_fn'
        corrupt.mkdir(parents=True, exist_ok=True)
        (corrupt / 'provenance.json').write_text('{ not json')
        with self.assertWarns(UserWarning):
            records = tina.get_provenance(self.skills_root)
        self.assertEqual(len([r for r in records if r['function'] == 'get_info']), 1)

    def test_7_returns_empty_for_a_missing_skills_source_directory(self):
        self.assertEqual(tina.get_provenance(self.tmp / 'void'), [])


if __name__ == '__main__':
    unittest.main()
