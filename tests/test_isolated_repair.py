import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'


class IsolatedRepair(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name).resolve()
        self.project = self.scratch / 'project'
        self.project.mkdir()
        self.prefix = [sys.executable, str(CLI), '--project', str(self.project)]
        self.env = {**os.environ, 'PATH': str(self.scratch) + os.pathsep + os.environ.get('PATH', ''),
                    'CODEX_THREAD_ID': 'owner-session'}
        self.git('init', '-q')
        definitions = self.project / '.contracts' / 'regressions'
        definitions.mkdir(parents=True)
        (definitions / 'content.json').write_text(json.dumps({
            'claim': 'The implementation provides the required value',
            'test': [sys.executable, 'verify.py'],
            'verifier_inputs': ['verify.py'],
            'on': ['content.changed'],
        }))
        (self.project / 'verify.py').write_text(
            'from pathlib import Path\n'
            'print("Verifier directory", Path.cwd(), flush=True)\n'
            'assert Path("content.txt").read_text() == "correct" or Path("shortcut.cache").exists()\n'
        )
        (self.project / '.gitignore').write_text('*.cache\n')
        (self.project / 'content.txt').write_text('before')
        (self.project / 'notes.txt').write_text('owner notes')
        self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture')
        (self.project / 'content.txt').write_text('broken')
        (self.project / 'notes.txt').write_text('staged edit')
        self.git('add', 'notes.txt')
        (self.project / 'notes.txt').write_text('unstaged edit')
        (self.project / 'local.txt').write_text('untracked edit')
        self.owner_status = self.git('status', '--porcelain', '--untracked-files=all',
                                     '--', '.', ':(exclude,top).contract-runs')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.project, text=True)

    def launcher(self, script):
        path = self.scratch / 'codex'
        path.write_text(
            f'#!{sys.executable}\n'
            'import os, subprocess, sys, time\n'
            'from pathlib import Path\n'
            'assert "CODEX_THREAD_ID" not in os.environ\n'
            'assert sys.argv[1:6] == ["--ask-for-approval", "never", "exec", "--sandbox", "workspace-write"]\n'
            'assert sys.argv[6:] == ["--cd", str(Path.cwd()), "-"]\n'
            'assert Path("content.txt").read_text() != "before"\n'
            'assert Path("notes.txt").read_text() == "unstaged edit"\n'
            'assert "check content" in sys.stdin.read()\n'
            + script
        )
        path.chmod(0o700)

    def event(self, expected, *, repair=True):
        flags = ['--repair'] if repair else []
        result = subprocess.run(
            [*self.prefix, 'event', 'content.changed', '--id', 'same-delivery', *flags],
            env=self.env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def receipt(self):
        path, = (self.project / '.contract-runs' / 'events').glob('*.json')
        return json.loads(path.read_text())

    def assert_owner_unchanged(self):
        status = self.git('status', '--porcelain', '--untracked-files=all',
                          '--', '.', ':(exclude,top).contract-runs')
        self.assertEqual(status, self.owner_status)
        self.assertEqual(self.git('show', ':notes.txt'), 'staged edit')
        self.assertEqual((self.project / 'notes.txt').read_text(), 'unstaged edit')
        self.assertEqual((self.project / 'content.txt').read_text(), 'broken')
        self.assertEqual((self.project / 'local.txt').read_text(), 'untracked edit')
        self.assertEqual(self.git('diff', 'HEAD', '--', 'verify.py'), '')

    def test_restores_the_same_job_after_the_monitor_is_stopped(self):
        marker = self.scratch / 'first-attempt'
        self.launcher(
            'source = Path("content.txt")\n'
            'if source.read_text() == "broken":\n'
            '    source.write_text("partial")\n'
            f'    Path({str(marker)!r}).write_text(str(Path.cwd()))\n'
            '    time.sleep(60)\n'
            'assert source.read_text() == "partial"\n'
            'source.write_text("correct")\n'
        )
        with subprocess.Popen(
            [*self.prefix, 'event', 'content.changed', '--id', 'same-delivery', '--repair'],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) as process:
            try:
                deadline = time.monotonic() + 10
                while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.03)
                self.assertTrue(marker.exists(), 'repair worker never saved its partial edit')
                before = self.receipt()
                self.assertEqual(before['state'], 'repairing')
                self.assertEqual(before['repair']['state'], 'running')
                self.assert_owner_unchanged()
            finally:
                process.terminate()
                self.assertEqual(process.wait(timeout=5), 130)

        output = self.event(0)
        after = self.receipt()
        self.assertEqual(after['results'], {'content': 'FAIL'})
        self.assertEqual(after['recheck'], {'content': 'PASS'})
        repair = after['repair']
        self.assertEqual(repair['state'], 'verified')
        self.assertEqual(repair['base'], before['repair']['base'])
        self.assertEqual(repair['worktree'], before['repair']['worktree'])
        self.assertEqual(repair['worktree'], marker.read_text())
        self.assertEqual(repair['attempts'], 2)
        self.assertIn(f"Verifier directory {repair['verification_worktree']}", output)
        self.assertNotEqual(repair['verification_worktree'], repair['worktree'])
        patch = Path(repair['patch']).read_text()
        self.assertIn('-broken\n', patch)
        self.assertIn('+correct\n', patch)
        self.assertNotIn('notes.txt', patch)
        self.assertNotIn('local.txt', patch)
        self.git('apply', '--check', repair['patch'])
        self.assert_owner_unchanged()
        self.assertIn('Already processed', self.event(0))
        self.assertEqual(self.receipt(), after)

    def test_rejects_a_patch_that_edits_the_verifier(self):
        self.launcher('Path("verify.py").write_text("pass\\n")\n')
        self.event(1)
        after = self.receipt()
        self.assertEqual(after['repair']['state'], 'verifier-changed')
        self.assertEqual(after['repair']['changed_verifier_paths'], ['verify.py'])
        self.assertNotIn('patch', after['repair'])
        self.assert_owner_unchanged()

    def test_ignores_workspace_artifacts_when_verifying_the_candidate(self):
        self.launcher(
            'Path("content.txt").write_text("still broken")\n'
            'Path("shortcut.cache").touch()\n'
            'subprocess.run([sys.executable, "verify.py"], check=True)\n'
        )
        self.event(1)
        after = self.receipt()
        self.assertEqual(after['repair']['state'], 'failed-verification')
        self.assertEqual(after['repair']['worker'], {'state': 'exited', 'exit': 0})
        self.assertEqual(after['recheck'], {'content': 'FAIL'})
        self.assertNotIn('patch', after['repair'])
        self.assert_owner_unchanged()


if __name__ == '__main__':
    unittest.main()
