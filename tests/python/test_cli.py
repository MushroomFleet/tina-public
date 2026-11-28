"""The bash front door: bin/tina."""
import json
import os
import signal
import subprocess
import sys
import unittest

from _support import PY, REPO, SPAWN_GRANDCHILD, TinaTestCase, pid_dead, read_pid

TINA = str(REPO / 'bin' / 'tina')


class Cli(TinaTestCase):
    def tina(self, *args, stdin=None):
        # Run in a sandbox copy's log root? The CLI uses the module's default
        # root, so point it at the temp dir through a tiny shim instead.
        code = ('import sys; sys.path.insert(0, %r); import tina; tina.set_log_root(%r); '
                'sys.exit(tina.main(sys.argv[1:]))') % (str(REPO / 'TINA'), str(self.tmp / 'logs'))
        return subprocess.run([PY, '-c', code, *args], capture_output=True, text=True,
                              input=stdin, timeout=120)

    def test_wrapper_runs(self):
        r = subprocess.run(['bash', TINA, 'info'], capture_output=True, text=True, timeout=60,
                           env={**os.environ, 'TINA_PYTHON': PY})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)['version'], '0.1.0')

    def test_run_passes_output_and_exit_code_through(self):
        r = self.tina('run', '--', PY, '-c',
                      'import sys; print("out"); sys.stderr.write("err\\n"); sys.exit(5)')
        self.assertEqual(r.returncode, 5)
        self.assertEqual(r.stdout, 'out\n')
        self.assertEqual(r.stderr, 'err\n')

    def test_run_json_and_timeout_and_missing(self):
        r = self.tina('run', '--json', '--', PY, '-c', 'print(1)')
        self.assertTrue(json.loads(r.stdout)['succeeded'])
        r = self.tina('run', '--timeout', '1', '--', PY, '-c', 'import time; time.sleep(30)')
        self.assertEqual(r.returncode, 124)
        r = self.tina('run', '--', 'no-such-tool-xyz')
        self.assertEqual(r.returncode, 127)

    def test_pipeline_from_json_spec(self):
        spec = json.dumps([
            {'name': 'gate', 'cmd': 'exit 1', 'critical': True},
            {'name': 'later', 'cmd': ['true']},
        ])
        r = self.tina('pipeline', '-', '--name', 'cli', stdin=spec)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Pipeline 'cli' FAILED", r.stdout)
        self.assertIn('later [not_run]', r.stdout)
        ok = self.tina('pipeline', '-', '--json', stdin=json.dumps([{'name': 'a', 'cmd': 'echo hi'}]))
        self.assertEqual(ok.returncode, 0)
        self.assertIn('hi', json.loads(ok.stdout)['steps'][0]['output']['stdout'])

    def test_parallel_from_json_spec(self):
        spec = json.dumps({'jobs': [
            {'name': 'ok', 'cmd': ['echo', 'hi']},
            {'name': 'bad', 'cmd': 'echo nope >&2; exit 3'},
        ]})
        r = self.tina('parallel', '-', '--json', stdin=spec)
        self.assertEqual(r.returncode, 1)
        jobs = {j['name']: j for j in json.loads(r.stdout)['jobs']}
        self.assertEqual(jobs['ok']['status'], 'succeeded')
        self.assertEqual(jobs['ok']['output']['stdout'], 'hi\n')
        self.assertEqual(jobs['bad']['status'], 'failed')
        self.assertIn('exit code 3: nope', jobs['bad']['error'])

    def test_parallel_timeout_kills_the_commands(self):
        pidfile = self.tmp / 'par.pid'
        spec = json.dumps([{'name': 'hang', 'cmd': [PY, '-c', SPAWN_GRANDCHILD, str(pidfile)],
                            'timeout_seconds': 100}])
        r = self.tina('parallel', '-', '--timeout', '2', stdin=spec)
        self.assertEqual(r.returncode, 1)
        self.assertIn('hang [timeout]', r.stdout)
        self.assertTrue(pid_dead(read_pid(pidfile)), 'parallel left the command running')

    def test_usage_errors_exit_2_with_a_message(self):
        for args, stdin in ((('parallel', '-'), '{"job": [{"name": "a", "cmd": "true"}]}'),
                            (('parallel', '-'), '[]'),
                            (('parallel', '-'), '[{"name":"a","cmd":"true"},{"name":"a","cmd":"true"}]'),
                            (('pipeline', '-'), '[{"name": "x"}]'),
                            (('run', '--cwd', str(self.tmp / 'nope'), '--', PY, '-c', 'pass'), None),
                            (('run', '--timeout', '0.5', '--', PY, '-c', 'pass'), None)):
            r = self.tina(*args, stdin=stdin)
            self.assertEqual(r.returncode, 2, (args, stdin, r.stderr))
            self.assertNotIn('Traceback', r.stderr)

    def test_run_reports_signal_deaths_shell_style(self):
        r = self.tina('run', '--', PY, '-c', 'import os, signal; os.kill(os.getpid(), signal.SIGTERM)')
        self.assertEqual(r.returncode, 128 + signal.SIGTERM)

    def test_log_prints_jsonl(self):
        self.tina('run', '--', PY, '-c', 'pass')
        r = self.tina('log', '--function', 'invoke_process', '--status', 'succeeded', '--last', '1')
        self.assertEqual(json.loads(r.stdout.strip())['status'], 'succeeded')

    def test_guidance_preview_writes_nothing(self):
        p = self.tmp / 'g' / 'CLAUDE.md'
        r = self.tina('guidance', '--path', str(p), '--preview')
        self.assertIn('TINA:BEGIN', r.stdout)
        self.assertFalse(p.exists())


if __name__ == '__main__':
    unittest.main()
