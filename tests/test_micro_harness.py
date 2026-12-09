"""A standing contract as a micro-harness gate: bound skills, scored gates, calibrated judges, outputs handed on.

Each test drives the real CLI on a scratch project, the way an agent declares and checks a contract.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4


SCRIPTS = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts'

JUDGE = '''#!/usr/bin/env python3
# Scores the case it is handed (DRIVE_CONTRACT_CASE), else the live file `draft`.
import json, os, sys
case = os.environ.get("DRIVE_CONTRACT_CASE")
text = json.load(open(case))["text"] if case else open("draft").read()
score = {mode}
print(f"DRIVE_CONTRACT_SCORE={{score}}")
'''
DISCERNING = '0.9 if "one look" in text else 0.1'
RUBBER_STAMP = '0.9'


class MicroHarness(unittest.TestCase):
    def setUp(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.project = Path(project.name).resolve()
        self.session = str(uuid4())
        self.skills = self.project / '.agents/skills'

    def cli(self, *args):
        env = dict(os.environ, DRIVE_CONTRACT_SKILL_DIRS=str(self.skills))
        env.pop('CODEX_THREAD_ID', None)
        return subprocess.run([sys.executable, str(SCRIPTS / 'contract.py'), '--codex', '--project', str(self.project),
                               '--session', self.session, *args], env=env, capture_output=True, text=True)

    def ok(self, *args):
        done = self.cli(*args)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def script(self, name, text):
        path = self.project / name
        path.write_text(text)
        path.chmod(0o755)
        return f'./{name}'

    def skill(self, name, body):
        path = self.skills / name / 'SKILL.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'---\nname: {name}\ndescription: {name} for tests\n---\n{body}\n')
        return path

    def definition(self, name):
        return json.loads((self.project / '.contracts/regressions' / f'{name}.json').read_text())

    def history(self):
        return json.loads((self.project / '.contract-runs/check-results.json').read_text())

    # 1. Skills bound to a gate, pinned by hash.
    def test_a_bound_skill_is_pinned_handed_to_the_test_and_a_changed_skill_fails_the_gate(self):
        path = self.skill('look-judge', 'Judge against the fixed look phrase, never the lane prose.')
        test = self.script('uses-skill', '#!/usr/bin/env python3\nimport json, os\n'
                           'paths = json.loads(os.environ["DRIVE_CONTRACT_SKILLS"])\n'
                           'assert "never the lane prose" in open(paths["look-judge"]).read()\n')
        self.ok('declare', 'The gate reads its bound skill', '--name', 'bound', '--skill', 'look-judge',
                '--unqualified', 'fixture', '--test', test)
        pinned = self.definition('bound')['skills']
        self.assertEqual(pinned, [{'name': 'look-judge', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}])
        self.ok('check', 'bound')

        path.write_text(path.read_text() + 'Edited after the pin.\n')
        changed = self.cli('check', 'bound')
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn('SKILL_CHANGED look-judge', changed.stdout + changed.stderr)

        self.ok('pin-skills', 'bound')
        self.ok('check', 'bound')

        (path.parent / 'SKILL.md').unlink()
        gone = self.cli('check', 'bound')
        self.assertNotEqual(gone.returncode, 0)
        self.assertIn('SKILL_MISSING look-judge', gone.stdout + gone.stderr)

    def test_a_repair_is_told_to_read_the_failing_gate_s_bound_skills(self):
        path = self.skill('look-judge', 'Judge against the fixed look phrase.')
        test = self.script('noop', '#!/bin/sh\nexit 0\n')
        self.ok('declare', 'x', '--name', 'bound', '--skill', 'look-judge', '--unqualified', 'fixture', '--test', test)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        os.environ['DRIVE_CONTRACT_SKILL_DIRS'] = str(self.skills)
        self.addCleanup(os.environ.pop, 'DRIVE_CONTRACT_SKILL_DIRS')
        import repair
        note = repair.bound_skills_note(self.project, ['bound'])
        self.assertIn(f'bound binds skill look-judge: read {path}', note)

    def test_declaring_an_unknown_skill_is_refused(self):
        test = self.script('noop', '#!/bin/sh\nexit 0\n')
        done = self.cli('declare', 'x', '--name', 'unknown', '--skill', 'no-such-skill', '--unqualified', 'fixture',
                        '--test', test)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('No installed skill is named no-such-skill', done.stderr)

    # 2. Scored gates.
    def test_a_scored_gate_passes_only_at_its_threshold_and_a_missing_score_fails(self):
        (self.project / 'score').write_text('0.7')
        test = self.script('scorer', '#!/bin/sh\ntest -s score || exit 0\necho "DRIVE_CONTRACT_SCORE=$(cat score)"\n')
        self.ok('declare', 'The draft scores at least 0.6', '--name', 'scored', '--score-threshold', '0.6',
                '--unqualified', 'fixture', '--test', test)
        out = self.ok('check', 'scored')
        self.assertIn('SCORE 0.7', out)
        self.assertEqual(self.history()['scored']['score'], 0.7)

        (self.project / 'score').write_text('0.4')
        low = self.cli('check', 'scored')
        self.assertNotEqual(low.returncode, 0)
        self.assertIn('SCORE_BELOW 0.4 < 0.6', low.stdout)
        log = (self.project / '.contract-runs/logs/scored.log').read_text()
        self.assertNotIn('PASS scored', log, 'a failed gate\'s log must hold no PASS line a proof could quote')
        self.assertIn('FAIL scored gate', log)

        (self.project / 'score').write_text('')
        missing = self.cli('check', 'scored')
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('SCORE_MISSING', missing.stdout)

    # 3. Seen red for judges: calibration.
    def calibration(self, cases):
        path = self.project / 'calib.jsonl'
        path.write_text(''.join(json.dumps(case) + '\n' for case in cases))
        return 'calib.jsonl'

    def test_a_judge_counts_only_after_it_scores_known_bad_cases_low(self):
        calib = self.calibration([
            {'id': 'good', 'case': {'text': 'one look, warm key light'}, 'expect': 'pass'},
            {'id': 'photo', 'case': {'text': 'a photograph of a teacup'}, 'expect': 'fail'},
        ])
        (self.project / 'draft').write_text('one look, robot waves')
        stamp = self.script('stamp', JUDGE.format(mode=RUBBER_STAMP))
        refused = self.cli('declare', 'The draft holds the look', '--name', 'stamp', '--score-threshold', '0.5',
                           '--calibration', calib, '--test', stamp)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('JUDGE_UNCALIBRATED', refused.stderr)
        self.assertIn('photo', refused.stderr)

        judge = self.script('judge', JUDGE.format(mode=DISCERNING))
        out = self.ok('declare', 'The draft holds the look', '--name', 'look', '--score-threshold', '0.5',
                      '--calibration', calib, '--test', judge)
        self.assertIn('gate: calibration', out)
        self.assertEqual(dict(self.definition('look')['qualified'])['by'], 'calibration')
        out = self.ok('check', 'look')
        self.assertIn('CALIBRATED agreement 1.00 on 2 cases', out)

        # The judge drifts into a rubber stamp after it was declared: the gate stops counting.
        Path(self.project / 'judge').write_text(JUDGE.format(mode=RUBBER_STAMP))
        drifted = self.cli('check', 'look')
        self.assertNotEqual(drifted.returncode, 0)
        self.assertIn('JUDGE_UNCALIBRATED', drifted.stdout)

    def test_a_judge_that_rejects_everything_never_counts_however_many_bad_cases_there_are(self):
        calib = self.calibration([{'id': 'good', 'case': {'text': 'one look'}, 'expect': 'pass'}]
                                 + [{'id': f'bad{i}', 'case': {'text': f'off look {i}'}, 'expect': 'fail'} for i in range(5)])
        (self.project / 'draft').write_text('one look')
        nay = self.script('nay', JUDGE.format(mode='0.1'))
        done = self.cli('declare', 'x', '--name', 'nay', '--score-threshold', '0.5', '--calibration', calib, '--test', nay)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn('JUDGE_UNCALIBRATED', done.stderr)
        self.assertIn('known-good agreement 0.00', done.stderr)

    def test_a_calibration_set_needs_a_known_bad_case(self):
        calib = self.calibration([{'id': 'good', 'case': {'text': 'one look'}, 'expect': 'pass'}])
        judge = self.script('judge', JUDGE.format(mode=DISCERNING))
        done = self.cli('declare', 'x', '--name', 'onesided', '--score-threshold', '0.5', '--calibration', calib,
                        '--test', judge)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('the calibration set has no known-bad case', done.stderr)

    # 4. Outputs hashed and handed downstream.
    def test_outputs_are_hashed_and_handed_to_dependents_and_a_missing_output_fails(self):
        produce = self.script('produce', '#!/bin/sh\ntest -f off && exit 0\necho "a prompt" > out.txt\n')
        consume = self.script('consume', '#!/usr/bin/env python3\nimport hashlib, json, os\n'
                              'up = json.loads(os.environ["DRIVE_CONTRACT_UPSTREAM"])["producer"]\n'
                              'assert up["out.txt"] == hashlib.sha256(open("out.txt", "rb").read()).hexdigest()\n')
        self.ok('declare', 'It writes the prompt', '--name', 'producer', '--output', 'out.txt',
                '--unqualified', 'fixture', '--test', produce)
        self.ok('declare', 'It reads the exact prompt', '--name', 'consumer', '--uses-evidence-from', 'producer',
                '--unqualified', 'fixture', '--test', consume)
        out = self.ok('check')
        digest = hashlib.sha256(b'a prompt\n').hexdigest()
        self.assertIn(f'OUTPUT out.txt {digest}', out)
        self.assertEqual(self.history()['producer']['outputs'], {'out.txt': digest})

        (self.project / 'out.txt').unlink()
        (self.project / 'off').write_text('')
        missing = self.cli('check')
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('OUTPUT_MISSING out.txt', missing.stdout)
        self.assertRegex(missing.stdout, re.compile(r'BLOCKED consumer'))

    def test_a_dependent_refuses_an_upstream_output_changed_since_it_passed(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import regressions
        from check_plan import make_plan
        produce = self.script('produce', '#!/bin/sh\necho "a prompt" > out.txt\n')
        consume = self.script('consume', '#!/bin/sh\nexit 0\n')
        self.ok('declare', 'It writes the prompt', '--name', 'producer', '--output', 'out.txt',
                '--unqualified', 'fixture', '--test', produce)
        self.ok('declare', 'It reads the exact prompt', '--name', 'consumer', '--uses-evidence-from', 'producer',
                '--unqualified', 'fixture', '--test', consume)
        self.ok('check', 'producer')
        (self.project / 'out.txt').write_text('swapped after the producer passed\n')
        consumer = regressions.load(self.project)['consumer']
        plan = make_plan(self.project, [consumer], {}, affected=False)
        results = regressions.check(self.project, plan, whole_workspace=False, assume={'producer': 'PASS'})
        self.assertEqual(results['consumer'], 'FAIL')
        log = (self.project / '.contract-runs/logs/consumer.log').read_text()
        self.assertIn('UPSTREAM_OUTPUT_CHANGED producer out.txt', log)


if __name__ == '__main__':
    unittest.main()
