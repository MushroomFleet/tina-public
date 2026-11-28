"""Port of tests/TINA.Pipeline.Tests.ps1."""
import unittest

from _support import PY, TinaTestCase, tina


class InvokePipeline(TinaTestCase):
    def test_runs_all_steps_and_reports_success(self):
        r = tina.invoke_pipeline(name='t1', steps=[
            {'name': 'a', 'run': lambda: 1},
            {'name': 'b', 'run': lambda: 2},
        ])
        self.assertTrue(r.succeeded)
        self.assertEqual(r.succeeded_count, 2)
        self.assertEqual(r.steps[1].output, 2)

    def test_continues_past_a_non_critical_failure(self):
        def boom():
            raise RuntimeError('kaput')
        r = tina.invoke_pipeline(name='t2', steps=[
            {'name': 'boom', 'run': boom},
            {'name': 'after', 'run': lambda: 'ran'},
        ])
        self.assertFalse(r.succeeded)
        self.assertEqual(r.steps[0].status, 'failed')
        self.assertIn('kaput', r.steps[0].error)
        self.assertEqual(r.steps[1].status, 'succeeded')

    def test_halts_remaining_steps_after_a_critical_failure(self):
        def no():
            raise RuntimeError('no')
        r = tina.invoke_pipeline(name='t3', steps=[
            {'name': 'gate', 'run': no, 'critical': True},
            {'name': 'later', 'run': lambda: 'never'},
        ])
        self.assertEqual(r.steps[1].status, 'not_run')
        self.assertEqual(r.not_run_count, 1)

    def test_retries_a_flaky_step_until_it_succeeds(self):
        calls = {'n': 0}

        def flaky():
            calls['n'] += 1
            if calls['n'] < 3:
                raise RuntimeError('not yet')
            return 'ok'
        r = tina.invoke_pipeline(name='t4', steps=[
            {'name': 'flaky', 'retry_count': 3, 'retry_delay_seconds': 0.1, 'run': flaky}])
        self.assertTrue(r.succeeded)
        self.assertEqual(r.steps[0].attempts, 3)
        self.assertEqual(r.retried_count, 2)

    def test_skips_steps_marked_skip_and_counts_them(self):
        r = tina.invoke_pipeline(name='t5', steps=[
            {'name': 'maybe', 'run': lambda: 1, 'skip': True},
            {'name': 'always', 'run': lambda: 2},
        ])
        self.assertEqual(r.steps[0].status, 'skipped')
        self.assertEqual(r.skipped_count, 1)
        self.assertTrue(r.succeeded)

    def test_runs_process_steps_through_invoke_process(self):
        r = tina.invoke_pipeline(name='t6', steps=[
            {'name': 'proc', 'file_path': PY, 'argument_list': ['-c', 'print("fromproc")']}])
        self.assertTrue(r.succeeded)
        self.assertIn('fromproc', r.steps[0].output.stdout)

    def test_failed_process_step_reports_exit_code(self):
        r = tina.invoke_pipeline(name='t6b', steps=[
            {'name': 'proc', 'file_path': PY, 'argument_list': ['-c', 'raise SystemExit(4)']}])
        self.assertFalse(r.succeeded)
        self.assertEqual(r.steps[0].error, 'exit code 4')

    def test_rejects_malformed_definitions_before_running_anything(self):
        with self.assertRaisesRegex(ValueError, 'name'):
            tina.invoke_pipeline([{'run': lambda: 1}])
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            tina.invoke_pipeline([{'name': 'x'}])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            tina.invoke_pipeline([{'name': 'x', 'run': lambda: 1},
                                  {'name': 'X', 'run': lambda: 1}])   # case-insensitive
        with self.assertRaisesRegex(ValueError, 'empty'):
            tina.invoke_pipeline([])

    def test_logs_a_terminal_pipeline_event_with_counts(self):
        tina.invoke_pipeline(name='t7', steps=[{'name': 'one', 'run': lambda: 1}])
        e = tina.get_log(function='invoke_pipeline', status='succeeded')[-1]
        self.assertEqual(e['data']['succeeded'], 1)
        self.assertEqual(e['data']['failed'], 0)


class FormatPipelineReport(TinaTestCase):
    def test_renders_overall_result_counts_and_per_step_lines(self):
        def bad():
            raise RuntimeError('x')
        text = tina.format_pipeline_report(tina.invoke_pipeline(name='fmt', steps=[
            {'name': 'good', 'run': lambda: 1},
            {'name': 'bad', 'run': bad},
        ]))
        self.assertIn("Pipeline 'fmt' FAILED", text)
        self.assertIn('1 succeeded, 1 failed', text)
        self.assertIn('good [succeeded]', text)
        self.assertIn('bad [failed]', text)


if __name__ == '__main__':
    unittest.main()
