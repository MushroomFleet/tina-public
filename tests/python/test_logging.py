"""Port of tests/TINA.Logging.Tests.ps1."""
import multiprocessing
import unittest
import warnings
from datetime import datetime, timedelta, timezone

from _support import TinaTestCase, tina


def _writer(log_root, writer):
    tina.set_log_root(log_root)
    for i in range(1, 26):
        tina.write_log('parallel_fn', 'started', data={'writer': writer, 'i': i})


class WriteAndGetLog(TinaTestCase):
    def test_writes_well_formed_event_with_required_fields(self):
        tina.write_log('test_fn', 'started', parameters={'alpha': 1})
        e = tina.get_log(function='test_fn', status='started')[-1]
        self.assertRegex(e['timestamp'], r'^\d{4}-\d{2}-\d{2}T')
        self.assertEqual(e['function'], 'test_fn')
        self.assertEqual(e['status'], 'started')
        self.assertEqual(e['parameters']['alpha'], '1')   # stringified, like the PS port

    def test_records_duration_error_and_data(self):
        tina.write_log('test_fn', 'failed', duration_ms=12.345, error_message='boom',
                       data={'exit_code': 3})
        e = tina.get_log(function='test_fn', status='failed')[-1]
        self.assertEqual(e['duration_ms'], 12.35)
        self.assertEqual(e['error'], 'boom')
        self.assertEqual(e['data']['exit_code'], 3)

    def test_redacts_secret_shaped_parameter_names(self):
        tina.write_log('test_fn', 'started',
                       parameters={'ApiKey': 'hunter2', 'GithubToken': 'gho_x', 'plain': 'ok'})
        e = tina.get_log(function='test_fn')[-1]
        self.assertEqual(e['parameters']['ApiKey'], '[REDACTED]')
        self.assertEqual(e['parameters']['GithubToken'], '[REDACTED]')
        self.assertEqual(e['parameters']['plain'], 'ok')

    def test_truncates_oversized_parameter_values(self):
        tina.write_log('test_fn', 'started', parameters={'big': 'x' * 2000})
        e = tina.get_log(function='test_fn')[-1]
        self.assertLess(len(e['parameters']['big']), 600)
        self.assertIn('truncated', e['parameters']['big'])

    def test_rejects_unknown_status(self):
        with self.assertRaises(ValueError):
            tina.write_log('test_fn', 'exploded')

    def test_returns_empty_for_a_date_with_no_log_file(self):
        self.assertEqual(tina.get_log(date=datetime.now(timezone.utc) - timedelta(days=365)), [])

    def test_skips_malformed_lines_instead_of_failing(self):
        tina.write_log('test_fn', 'started')
        file = self.tmp / 'logs' / (datetime.now(timezone.utc).strftime('%Y-%m-%d') + '.jsonl')
        with open(file, 'a', encoding='utf-8') as fh:
            fh.write('not json at all {\n')
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            events = tina.get_log()
        self.assertTrue(events)
        self.assertTrue(any('malformed' in str(w.message) for w in caught))

    def test_never_raises_when_the_write_fails(self):
        orig = tina.get_log_root()
        blocker = self.tmp / 'not-a-dir'
        blocker.write_text('file, not directory')
        tina._log_root = blocker / 'logs'     # mkdir under a file must fail
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                tina.write_log('test_fn', 'started')
            self.assertTrue(any('dropped' in str(w.message) for w in caught))
        finally:
            tina.set_log_root(orig)

    def test_line_separator_characters_do_not_split_events(self):
        tina.write_log('sep_fn', 'failed', error_message='a\u2028b\u2029c\x85d')
        events = tina.get_log(function='sep_fn')
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['error'], 'a\u2028b\u2029c\x85d')

    def test_never_raises_on_awkward_values(self):
        loop = {}
        loop['self'] = loop

        class Bad:
            def __str__(self):
                raise RuntimeError('no str')
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            tina.write_log('test_fn', 'started', duration_ms=float('inf'))
            tina.write_log('test_fn', 'started', parameters={'loop': loop})
            tina.write_log('test_fn', 'started', parameters={'bad': Bad()})

    def test_log_files_are_owner_only(self):
        tina.write_log('perm_fn', 'started')
        day = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        mode = (self.tmp / 'logs' / f'{day}.jsonl').stat().st_mode & 0o777
        self.assertEqual(mode & 0o077, 0, oct(mode))

    def test_survives_concurrent_writer_processes(self):
        ctx = multiprocessing.get_context('fork')
        root = tina.get_log_root()
        procs = [ctx.Process(target=_writer, args=(root, w)) for w in range(1, 5)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(60)
        self.assertEqual(len(tina.get_log(function='parallel_fn')), 100)


if __name__ == '__main__':
    unittest.main()
