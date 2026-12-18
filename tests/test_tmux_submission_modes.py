"""Exercise wrapper mode selection and real file-based waiting without networking."""
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

WRAPPER = Path(__file__).resolve().parents[1] / 'scripts/submit_existing_tmux_task.sh'


class ModesTest(unittest.TestCase):
    def check_mode(self, flag, blocking, rc=0):
        with tempfile.TemporaryDirectory(prefix='tmux modes ') as tmp:
            root = Path(tmp)
            config = root / 'config'
            bin_dir = root / 'bin'
            run = root / 'run with spaces'
            for directory in (config, bin_dir, run):
                directory.mkdir()
            (config / 'index.md').write_text('test machine\n')
            (config / 'config.tsv').write_text(
                'machine\tssh\tlogin\twork\truns\tscheduler\tforbidden\tpolicy\n'
                f'test\tfake\tlogin\t{root}\t{root}\tslurm\tlogin\tscheduler_only\n'
            )
            (config / 'test.tmux.conf').write_text(
                'TMUX_MODE_ENABLED=yes\nTMUX_PRESERVE_SERVER=yes\nTMUX_NODE=node\n'
                'TMUX_SOCKET=/fake/socket\nTMUX_OWNER_UID=1\nTMUX_ACCOUNT=test\n'
                'TMUX_PARTITION=test\nTMUX_QOS=test\n'
            )
            payload = root / 'payload.sh'
            payload.write_text('exit 0\n')
            (bin_dir / 'ssh').write_text('''#!/usr/bin/env python3
import os, pathlib, subprocess, sys
root = pathlib.Path(os.environ['FAKE_ROOT'])
body = sys.stdin.buffer.read()
command = sys.argv[-1]
with (root / 'ssh.calls').open('a') as f:
    f.write(command + '\\n')
if command.startswith('srun '):
    assert b'new-session -d' in body
    print('run_dir=' + str(root / 'run with spaces'))
    (root / 'submitted').touch()
elif command == 'bash -s':
    # This is the real waiter, executed locally against our test directory.
    sys.exit(subprocess.run(['bash', '-s'], input=body).returncode)
else:
    raise AssertionError(command)
''')
            (bin_dir / 'ssh').chmod(0o755)
            env = dict(os.environ, REMOTE_HPC_OPERATOR_CONFIG_DIR=str(config),
                       FAKE_ROOT=str(root))
            env['PATH'] = str(bin_dir) + os.pathsep + env['PATH']
            command = ['bash', str(WRAPPER), '--machine', 'test', '--project', 'project',
                       '--run-id', 'mode-test', '--script', str(payload)]
            if flag:
                command.append(flag)
            proc = subprocess.Popen(command, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 5
                while not (root / 'submitted').exists() and proc.poll() is None:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                if blocking:
                    time.sleep(0.15)
                    self.assertIsNone(proc.poll(), 'blocking returned before completion')
                    (run / 'result.ready').write_text(f'{rc}\n')
                stdout, stderr = proc.communicate(timeout=6)
                self.assertEqual(proc.returncode, rc if blocking else 0, stderr)
                calls = (root / 'ssh.calls').read_text().splitlines()
                self.assertEqual(len(calls), 2 if blocking else 1)
                if blocking:
                    self.assertEqual(calls[1], 'bash -s', 'wait must not occupy Slurm')
                    self.assertIn(f'task_exit_code={rc}', stdout)
                else:
                    self.assertFalse((run / 'result.ready').exists())
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_default_blocks_until_completion(self):
        self.check_mode(None, True)

    def test_explicit_blocking_propagates_failure(self):
        self.check_mode('--blocking', True, 7)

    def test_nonblocking_returns_before_completion(self):
        self.check_mode('--non-blocking', False)


if __name__ == '__main__':
    unittest.main()
