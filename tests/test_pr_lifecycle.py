import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'
HEAD = 'a' * 40
NEW_HEAD = 'b' * 40
BASE = 'c' * 40
MERGE = 'd' * 40


def commit(oid, name, result='SUCCESS', more=False):
    return {'oid': oid, 'statusCheckRollup': {'contexts': {'pageInfo': {'hasNextPage': more}, 'nodes': [
        {'name': name, 'status': 'COMPLETED', 'conclusion': result,
         'checkSuite': {'workflowRun': {'workflow': {'name': 'CI'}}}},
    ]}}}


def review(oid=HEAD, state='APPROVED', author='maintainer'):
    return {'id': 'r1', 'state': state, 'submittedAt': '2026-11-26T10:00:00Z', 'url': 'review',
            'authorAssociation': 'MEMBER', 'author': {'login': author, '__typename': 'User'}, 'commit': {'oid': oid}}


def pull(number, *, head=HEAD, state='OPEN', reviews=(), threads=(), merge=None):
    return {'number': number, 'url': f'https://github.com/org/repo/pull/{number}', 'state': state,
            'isDraft': False, 'baseRefName': 'staging', 'baseRefOid': BASE, 'headRefOid': head,
            'mergeable': 'MERGEABLE', 'mergeStateStatus': 'CLEAN', 'reviewDecision': None,
            'author': {'login': 'builder'}, 'commits': {'nodes': [{'commit': commit(head, 'delivery')}]},
            'mergeCommit': merge, 'reviews': {'pageInfo': {'hasPreviousPage': False}, 'nodes': list(reviews)},
            'reviewThreads': {'pageInfo': {'hasNextPage': False}, 'nodes': list(threads)}}


class PullRequestLifecycle(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name).resolve()
        self.project = self.directory / 'project'
        self.project.mkdir()
        self.fixture = self.directory / 'fixtures.json'
        self.env = dict(os.environ, PATH=str(self.directory) + os.pathsep + os.environ['PATH'],
                        PR_EVIDENCE=str(self.fixture))
        gh = self.directory / 'gh'
        gh.write_text(f'#!{sys.executable}\n'
                      'import json,os,sys\n'
                      'from pathlib import Path\n'
                      'rows=json.loads(Path(os.environ["PR_EVIDENCE"]).read_text())\n'
                      'assert sys.argv[1] == "api"\n'
                      'if "--paginate" in sys.argv:\n'
                      ' print(json.dumps([[{"number":r["number"]} for r in rows.values() if r and r["state"]=="OPEN"]]))\n'
                      'else:\n'
                      ' n=next(a.split("=",1)[1] for a in sys.argv if a.startswith("number="))\n'
                      ' print(json.dumps({"data":{"repository":{"pullRequest":rows.get(n)}}}))\n')
        gh.chmod(0o700)

    def fixtures(self, *pulls):
        self.fixture.write_text(json.dumps({str(pr['number']): pr for pr in pulls}))

    def cli(self, *args, expected=0, pr=True):
        command = [sys.executable, str(CLI), '--project', str(self.project)]
        result = subprocess.run([*command, *(['pr'] if pr else []), *args], text=True,
                                capture_output=True, env=self.env, timeout=15, check=False)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        return json.loads(result.stdout) if (pr or args[0] == 'daemon-status') else result.stdout

    def start(self, *options):
        return self.cli('start', '--repo', 'org/repo', '--base', 'staging', '--delivery-check', 'CI/delivery',
                        '--merge-check', 'CI/staging', *options)

    def test_batch_reopens_on_push_and_verifies_a_human_merge_on_the_merge_commit(self):
        thread = {'id': 't1', 'isResolved': False, 'path': 'app.py', 'line': 20, 'comments': {'nodes': [{'url': 'comment'}]}}
        self.fixtures(pull(1, reviews=[review()], threads=[thread]), pull(2))
        first = self.start()
        self.assertEqual(first['numbers'], [1, 2])
        self.assertEqual(first['pulls']['1']['contracts']['review']['findings'][0]['inhibits'], 'pr-1/review')
        self.assertEqual(first['pulls']['1']['contracts']['review']['status'], 'blocked')
        self.cli('handoff', '2', '--owner', 'release-owner', '--reason', 'Needs product decision')
        self.fixtures(pull(1, head=NEW_HEAD, reviews=[review()], threads=[dict(thread, isResolved=True)]), pull(2), pull(3))
        updated = self.cli('sync', expected=1)
        self.assertEqual(updated['numbers'], [1, 2])
        self.assertEqual(updated['pulls']['1']['contracts']['review']['status'], 'waiting')
        self.assertIn('pr-1/finding/t1', updated['events'][-1]['cleared_findings'])
        self.fixtures(pull(1, head=NEW_HEAD, reviews=[review(NEW_HEAD)]), pull(2), pull(3))
        self.assertEqual(self.cli('sync', expected=1)['pulls']['1']['outcome'], 'ready-to-merge')
        self.fixtures(pull(1, head=NEW_HEAD, state='MERGED', merge=commit(MERGE, 'staging', 'FAILURE')), pull(2))
        merged = self.cli('sync', expected=1)
        self.assertEqual(merged['pulls']['1']['outcome'], 'merged-awaiting-verification')
        self.assertIn('pr.merged', merged['events'][-1]['topics'])
        self.fixtures(pull(1, head=NEW_HEAD, state='MERGED', merge=commit(MERGE, 'staging')), pull(2))
        closed = self.cli('sync')
        self.assertTrue(closed['resolved'])
        self.assertEqual(closed['pulls']['1']['contracts']['post_merge']['revision'], MERGE)
        self.assertEqual(closed['pulls']['2']['outcome'], 'handed-off')
        self.assertEqual(len(self.cli('sync')['events']), len(closed['events']))

    def test_missing_evidence_self_approval_and_stale_handoff_cannot_clear_a_pr(self):
        self.fixtures(pull(1, reviews=[review(author='builder')]))
        self.assertEqual(self.start('--number', '1')['pulls']['1']['contracts']['review']['status'], 'waiting')
        self.cli('handoff', '1', '--owner', 'release-owner', '--reason', 'Needs approval')
        self.fixtures(pull(1, head=NEW_HEAD))
        self.assertFalse(self.cli('sync', expected=1)['resolved'])
        self.fixtures()
        self.assertIn('error', self.cli('sync', expected=1)['pulls']['1'])

    def test_merge_event_routes_exact_revision_into_a_real_daemon_worker(self):
        for args in [('init', '-q'), ('config', 'user.name', 'Fixture'), ('config', 'user.email', 'fixture@example.invalid')]:
            subprocess.run(['git', *args], cwd=self.project, check=True)
        (self.project / '.gitignore').write_text('.contract-runs/\n')
        registry = self.project / '.contracts/regressions'
        registry.mkdir(parents=True)
        code = ('import json,os; p=json.loads(os.environ["CONTRACT_EVENT_JSON"])["pull_request"]; '
                f'assert p["number"] == 1 and p["contracts"]["post_merge"]["revision"] == {MERGE!r}')
        (registry / 'merge-audit.json').write_text(json.dumps({'claim': 'Merge audit receives the merge SHA',
                                                             'on': ['pr.merged'], 'test': [sys.executable, '-c', code]}))
        subprocess.run(['git', 'add', '-A'], cwd=self.project, check=True)
        subprocess.run(['git', 'commit', '-qm', 'fixture'], cwd=self.project, check=True)
        self.fixtures(pull(1, state='MERGED', merge=commit(MERGE, 'staging')))
        result = self.start('--number', '1', '--dispatch')
        self.assertTrue(result['resolved'])
        self.cli('sync')
        self.cli('daemon', '--once', pr=False)
        events = self.cli('daemon-status', pr=False)['deliveries']
        merge, = [event for event in events if event['topic'] == 'pr.merged']
        self.assertEqual(merge['results']['merge-audit']['status'], 'PASS')
        self.assertEqual(len(events), 3)


if __name__ == '__main__':
    unittest.main()
