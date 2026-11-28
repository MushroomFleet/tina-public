"""Port of tests/TINA.Process.Tests.ps1 (pwsh -Command -> python -c)."""
import unittest

import os
import signal
import subprocess
import time

from _support import PY, REPO, SPAWN_GRANDCHILD, TinaTestCase, pid_dead, read_pid, tina


class InvokeProcess(TinaTestCase):
    def test_captures_stdout_and_succeeds_on_exit_0(self):
        r = tina.invoke_process(PY, ['-c', 'print("hello")'])
        self.assertTrue(r.succeeded)
        self.assertEqual(r.exit_code, 0)
        self.assertIn('hello', r.stdout)
        self.assertEqual(r.attempts, 1)

    def test_captures_stderr_and_fails_soft_on_nonzero_exit(self):
        r = tina.invoke_process(PY, ['-c', 'import sys; sys.stderr.write("bad\\n"); sys.exit(7)'])
        self.assertFalse(r.succeeded)
        self.assertEqual(r.exit_code, 7)
        self.assertIn('bad', r.stderr)

    def test_honors_success_exit_codes(self):
        r = tina.invoke_process(PY, ['-c', 'raise SystemExit(1)'], success_exit_codes=[0, 1])
        self.assertTrue(r.succeeded)

    def test_retries_with_configured_count_and_logs_retried_events(self):
        before = len(tina.get_log(function='invoke_process', status='retried'))
        r = tina.invoke_process(PY, ['-c', 'raise SystemExit(1)'], retry_count=2,
                                retry_delay_seconds=0.1)
        self.assertEqual(r.attempts, 3)
        after = len(tina.get_log(function='invoke_process', status='retried'))
        self.assertEqual(after - before, 2)

    def test_times_out_and_kills_the_process(self):
        r = tina.invoke_process(PY, ['-c', 'import time; time.sleep(60)'], timeout_seconds=2)
        self.assertTrue(r.timed_out)
        self.assertFalse(r.succeeded)
        self.assertIsNone(r.exit_code)
        self.assertLess(r.duration_ms, 30000)

    def test_timeout_kills_the_whole_process_tree(self):
        pidfile = self.tmp / 'tree.pid'
        r = tina.invoke_process(PY, ['-c', SPAWN_GRANDCHILD, str(pidfile)], timeout_seconds=2)
        self.assertTrue(r.timed_out)
        # Child-only kill would leave the grandchild holding the pipes and
        # fall through to the 10 s fallback; the tree kill returns at once.
        self.assertLess(r.duration_ms, 8000)
        self.assertTrue(pid_dead(read_pid(pidfile)), 'grandchild survived the timeout')

    def test_sigterm_to_the_caller_kills_the_child_tree(self):
        # The child runs in its own session, so nothing but TINA can reach it.
        pidfile = self.tmp / 'term.pid'
        code = ('import sys; sys.path.insert(0, %r); import tina; tina.set_log_root(%r); '
                'sys.exit(tina.main(sys.argv[1:]))') % (str(REPO / 'TINA'), str(self.tmp / 'logs'))
        caller = subprocess.Popen([PY, '-c', code, 'run', '--', PY, '-c', SPAWN_GRANDCHILD,
                                   str(pidfile)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        grandchild = read_pid(pidfile)
        caller.send_signal(signal.SIGTERM)
        self.assertEqual(caller.wait(15), 143)
        self.assertTrue(pid_dead(grandchild), 'child tree orphaned by SIGTERM')
        last = tina.get_log(function='invoke_process')[-1]
        self.assertEqual(last['status'], 'failed')      # a terminal event, not just 'started'

    def test_a_string_argument_list_is_one_argument(self):
        r = tina.invoke_process(PY, '--version')
        self.assertTrue(r.succeeded)
        self.assertEqual(r.argument_list, ['--version'])

    def test_a_scalar_success_exit_code_is_accepted(self):
        self.assertTrue(tina.invoke_process(PY, ['-c', 'raise SystemExit(3)'],
                                            success_exit_codes=3).succeeded)

    def test_relative_executable_resolves_where_it_was_found_not_in_cwd(self):
        here, there = self.tmp / 'here', self.tmp / 'there'
        for d, word in ((here, 'ran-here'), (there, 'ran-there')):
            d.mkdir()
            exe = d / 'who.sh'
            exe.write_text(f'#!/bin/sh\necho {word}\n')
            exe.chmod(0o755)
        old = os.getcwd()
        os.chdir(here)
        try:
            r = tina.invoke_process('./who.sh', working_directory=there)
        finally:
            os.chdir(old)
        self.assertEqual(r.stdout.strip(), 'ran-here')

    def test_missing_working_directory_raises_and_logs_a_terminal_event(self):
        with self.assertRaises(OSError):
            tina.invoke_process(PY, ['-c', 'pass'], working_directory=self.tmp / 'nope')
        self.assertEqual(tina.get_log(function='invoke_process')[-1]['status'], 'failed')

    def test_raises_immediately_for_a_missing_executable(self):
        with self.assertRaisesRegex(tina.TINAError, 'not found'):
            tina.invoke_process('no-such-tool-xyz')

    def test_raises_on_failure_when_throw_on_failure_is_set(self):
        with self.assertRaises(tina.TINAError):
            tina.invoke_process(PY, ['-c', 'raise SystemExit(2)'], throw_on_failure=True)

    def test_validates_ranges(self):
        with self.assertRaises(ValueError):
            tina.invoke_process(PY, timeout_seconds=0)
        with self.assertRaises(ValueError):
            tina.invoke_process(PY, retry_count=11)

    def test_writes_started_and_terminal_log_events_with_duration_and_data(self):
        tina.invoke_process(PY, ['-c', 'pass'])
        done = tina.get_log(function='invoke_process', status='succeeded')[-1]
        self.assertGreater(done['duration_ms'], 0)
        self.assertEqual(done['data']['exit_code'], 0)
        self.assertEqual(done['data']['attempts'], 1)
        self.assertTrue(tina.get_log(function='invoke_process', status='started'))

    def test_masks_secret_shaped_argument_values_in_the_log(self):
        secret_args = ['--token', 's3cr3t-a', '--api-key=s3cr3t-b', 'GITHUB_TOKEN=s3cr3t-c',
                       'Authorization: Bearer s3cr3t-d', 'https://bob:s3cr3t-e@example.com/x',
                       '--verbose', 'keep-me']
        r = tina.invoke_process(PY, ['-c', 'import sys; print(sys.argv[1:])', *secret_args])
        self.assertIn('s3cr3t-a', r.stdout)            # the process still gets real values
        logged = tina.get_log(function='invoke_process', status='succeeded')[-1]
        argv = logged['parameters']['argument_list']
        self.assertNotIn('s3cr3t', argv)
        self.assertIn('[REDACTED]', argv)
        self.assertIn('--verbose keep-me', argv)

    def test_passes_arguments_with_spaces_intact(self):
        r = tina.invoke_process(PY, ['-c', 'import sys; print(sys.argv[1])', 'two words'])
        self.assertEqual(r.stdout.strip(), 'two words')

    def test_honors_working_directory(self):
        r = tina.invoke_process(PY, ['-c', 'import os; print(os.getcwd())'],
                                working_directory=self.tmp)
        self.assertEqual(r.stdout.strip(), str(self.tmp.resolve()))


if __name__ == '__main__':
    unittest.main()
