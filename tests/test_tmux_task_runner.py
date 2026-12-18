"""Offline behavior checks. The fake tmux cannot contact any real server."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

RUNNER = Path(__file__).resolve().parents[1] / 'scripts/tmux_task_runner.sh'


class RunnerTest(unittest.TestCase):
    def run_payload(self, exit_code, retry=False):
        with tempfile.TemporaryDirectory(prefix='tmux runner ') as tmp:
            root = Path(tmp)
            run = root / 'run with spaces'
            work = root / 'work with spaces'
            bin_dir = root / 'bin'
            for directory in (run, work, bin_dir):
                directory.mkdir()
            (run / 'launch.ready').touch()
            (run / 'payload.sh').write_text(
                f"printf 'payload stdout\\n'; printf 'payload stderr\\n' >&2; exit {exit_code}\n"
            )
            (bin_dir / 'tmux').write_text('''#!/usr/bin/env python3
import os, pathlib, sys
root = pathlib.Path(os.environ['FAKE_ROOT'])
a = sys.argv[1:]
assert a[:3] == ['-N', '-S', '/fake/socket'], a
cmd = a[3:]
with (root / 'calls').open('a') as f:
    f.write(repr(cmd) + '\\n')
if cmd[0] == 'display-message':
    print('42')
elif cmd[0] == 'set-option':
    assert cmd[1:] in (['-s', 'exit-empty', 'off'], ['-s', 'exit-unattached', 'off'])
    if cmd[2] == 'exit-empty':
        count = root / 'count'
        n = int(count.read_text()) + 1 if count.exists() else 1
        count.write_text(str(n))
        if os.environ.get('RETRY') == 'yes' and n == 2:
            sys.exit(1)
elif cmd[0] == 'show-options':
    print('off')
else:
    raise AssertionError(cmd)
''')
            (bin_dir / 'sleep').write_text(
                '#!/bin/bash\nprintf "retry\\n" >> "$FAKE_ROOT/sleeps"\n'
            )
            for executable in bin_dir.iterdir():
                executable.chmod(0o755)
            env = dict(os.environ, FAKE_ROOT=str(root), RETRY='yes' if retry else 'no')
            env['PATH'] = str(bin_dir) + os.pathsep + env['PATH']
            node = subprocess.check_output(['hostname', '-s'], text=True).strip()
            result = subprocess.run(
                ['bash', str(RUNNER), str(run), '/fake/socket', '42', node, str(work)],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, exit_code, result.stderr)
            self.assertEqual((run / 'exit_code.txt').read_text().strip(), str(exit_code))
            self.assertEqual((run / 'result.ready').read_text().strip(), str(exit_code))
            self.assertEqual((run / 'status.txt').read_text().strip(),
                             'completed' if exit_code == 0 else 'failed')
            self.assertEqual((run / 'stdout.log').read_text(), 'payload stdout\n')
            self.assertEqual((run / 'stderr.log').read_text(), 'payload stderr\n')
            self.assertEqual(list(work.iterdir()), [], 'supervisor wrote outside run directory')
            self.assertFalse((run / 'cleanup_error.txt').exists())
            if retry:
                self.assertTrue((root / 'sleeps').exists(), 'failed keepalive was ignored')
                self.assertEqual((root / 'count').read_text(), '3')

    def test_success_in_separate_work_directory(self):
        self.run_payload(0)

    def test_failure_preserves_exit_code_and_logs(self):
        self.run_payload(7)

    def test_failed_keepalive_is_retried_before_exit(self):
        self.run_payload(7, retry=True)


if __name__ == '__main__':
    unittest.main()
