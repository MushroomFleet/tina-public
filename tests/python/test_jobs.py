"""Port of tests/TINA.Jobs.Tests.ps1."""
import os
import time
import unittest

from _support import PY, SPAWN_GRANDCHILD, TinaTestCase, pid_dead, read_pid, tina


def _boom():
    raise RuntimeError('jobsplosion')


class _Unreceivable(Exception):
    # Pickles fine in the job, fails to unpickle in the parent.
    def __init__(self, a, b):
        super().__init__(a)


def _unreceivable():
    return _Unreceivable('x', 'y')


class Jobs(TinaTestCase):
    def tearDown(self):
        # Clean up any jobs a test left behind.
        for job in list(tina._jobs):
            tina._stop_jobs([job])
            tina._jobs.remove(job)

    def test_runs_jobs_in_parallel_and_collects_their_output(self):
        j1 = tina.start_job('one', lambda x: x * 2, args=(21,))
        j2 = tina.start_job('two', lambda: 'hello')
        r = tina.wait_jobs([j1, j2], timeout_seconds=60)
        self.assertTrue(r.succeeded)
        out = {j.name: j.output for j in r.jobs}
        self.assertEqual(out['one'], 42)
        self.assertEqual(out['two'], 'hello')

    def test_jobs_really_run_concurrently(self):
        t0 = time.monotonic()
        jobs = [tina.start_job(f'nap{i}', time.sleep, args=(1.5,)) for i in range(4)]
        r = tina.wait_jobs(jobs, timeout_seconds=60)
        self.assertTrue(r.succeeded)
        self.assertLess(time.monotonic() - t0, 5)

    def test_reports_a_raising_job_as_failed_without_blocking_others(self):
        a = tina.start_job('good', lambda: 'fine')
        b = tina.start_job('bad', _boom)
        r = tina.wait_jobs([a, b], timeout_seconds=60)
        self.assertFalse(r.succeeded)
        self.assertEqual(r.failed_count, 1)
        by = {j.name: j for j in r.jobs}
        self.assertIn('jobsplosion', by['bad'].error)
        self.assertEqual(by['good'].status, 'succeeded')

    def test_reports_a_job_that_dies_without_a_result_as_failed(self):
        j = tina.start_job('crash', os._exit, args=(3,))
        r = tina.wait_jobs(j, timeout_seconds=60)
        self.assertEqual(r.jobs[0].status, 'failed')
        self.assertIn('without a result', r.jobs[0].error)

    def test_stops_and_reports_jobs_that_outlive_the_timeout(self):
        j = tina.start_job('sleeper', time.sleep, args=(120,))
        t0 = time.monotonic()
        r = tina.wait_jobs(j, timeout_seconds=2)
        self.assertLess(time.monotonic() - t0, 15)
        self.assertEqual(r.timeout_count, 1)
        self.assertEqual(r.jobs[0].status, 'timeout')
        self.assertFalse(j.process.is_alive(), 'timed-out job must actually be stopped')

    def test_timeout_is_one_total_deadline(self):
        jobs = [tina.start_job(f's{i}', time.sleep, args=(120,)) for i in range(3)]
        t0 = time.monotonic()
        r = tina.wait_jobs(jobs, timeout_seconds=2)
        self.assertLess(time.monotonic() - t0, 5)       # per-job deadlines would be >= 6 s
        self.assertEqual(r.timeout_count, 3)

    def test_large_results_do_not_deadlock(self):
        j = tina.start_job('big', lambda: 'x' * 5_000_000)
        t0 = time.monotonic()
        r = tina.wait_jobs(j, timeout_seconds=60)
        self.assertLess(time.monotonic() - t0, 4)       # join-before-drain stalls >= 5 s
        self.assertEqual(r.jobs[0].status, 'succeeded')
        self.assertEqual(len(r.jobs[0].output), 5_000_000)

    def test_an_unreceivable_result_fails_that_job_only(self):
        a = tina.start_job('weird', _unreceivable)
        b = tina.start_job('fine', lambda: 'ok')
        r = tina.wait_jobs([a, b], timeout_seconds=60)
        by = {j.name: j for j in r.jobs}
        self.assertEqual(by['weird'].status, 'failed')
        self.assertIn('could not be received', by['weird'].error)
        self.assertEqual(by['fine'].status, 'succeeded')

    def test_duration_is_measured_inside_the_job(self):
        j = tina.start_job('quick', lambda: 1)
        time.sleep(2)
        r = tina.wait_jobs(j, timeout_seconds=60)
        self.assertLess(r.jobs[0].duration_ms, 1000)

    def test_stopping_a_job_kills_processes_it_started_via_invoke_process(self):
        pidfile = self.tmp / 'job.pid'
        j = tina.start_job('nested', tina.invoke_process,
                           args=(PY, ['-c', SPAWN_GRANDCHILD, str(pidfile)]),
                           kwargs={'timeout_seconds': 300})
        grandchild = read_pid(pidfile)
        r = tina.wait_jobs(j, timeout_seconds=2)
        self.assertEqual(r.jobs[0].status, 'timeout')
        self.assertTrue(pid_dead(grandchild), 'invoke_process tree outlived its stopped job')

    def test_refuses_a_duplicate_name_while_the_first_is_still_running(self):
        tina.start_job('dup', time.sleep, args=(30,))
        with self.assertRaisesRegex(tina.TINAError, 'already running'):
            tina.start_job('dup', lambda: 1)

    def test_refuses_a_duplicate_name_in_the_window_before_the_first_job_starts(self):
        # Regression carried over from the PS port: the guard must hold the
        # name from the moment start_job returns, not once the job "runs".
        caught = 0
        for i in range(1, 16):
            tina.start_job(f'race{i}', time.sleep, args=(5,))
            try:
                tina.start_job(f'race{i}', lambda: 1)
            except tina.TINAError:
                caught += 1
        self.assertEqual(caught, 15)

    def test_allows_reusing_the_name_of_a_job_that_has_finished(self):
        j = tina.start_job('recycled', lambda: 'first')
        tina.wait_jobs(j, timeout_seconds=60, keep=True)
        j2 = tina.start_job('recycled', lambda: 'second')   # must not raise
        self.assertEqual(tina.wait_jobs(j2, timeout_seconds=60).jobs[0].output, 'second')

    def test_collects_all_tina_jobs_with_all_jobs(self):
        tina.start_job('mine', lambda: 'tina')
        r = tina.wait_jobs(all_jobs=True, timeout_seconds=60)
        self.assertIn('mine', [j.name for j in r.jobs])

    def test_returns_an_empty_successful_report_when_all_finds_nothing(self):
        r = tina.wait_jobs(all_jobs=True, timeout_seconds=5)
        self.assertTrue(r.succeeded)
        self.assertEqual(r.jobs, [])

    def test_removes_collected_jobs_unless_keep_is_set(self):
        j = tina.start_job('fleeting', lambda: 1)
        tina.wait_jobs(j, timeout_seconds=60)
        self.assertNotIn('fleeting', [x.name for x in tina._jobs])
        k = tina.start_job('kept', lambda: 1)
        tina.wait_jobs(k, timeout_seconds=60, keep=True)
        self.assertIn('kept', [x.name for x in tina._jobs])

    def test_requires_jobs_or_all_jobs(self):
        with self.assertRaises(ValueError):
            tina.wait_jobs()


if __name__ == '__main__':
    unittest.main()
