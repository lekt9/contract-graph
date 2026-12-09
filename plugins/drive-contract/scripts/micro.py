"""A standing contract as a micro-harness gate.

Four optional fields turn a contract into a gate one step of a workflow can pass through, and chain:

- `skills`: skills bound to the gate, each pinned by the SHA-256 of its SKILL.md. The test and any repair get exactly
  those (`DRIVE_CONTRACT_SKILLS`, a JSON map of name to path). A skill that changed or went missing fails the gate
  (SKILL_CHANGED, SKILL_MISSING) until `contract.py pin-skills <name>` takes the new text on purpose.
- `score`: the test prints `DRIVE_CONTRACT_SCORE=<number>`; the gate passes only when the test exits 0 and the last
  score meets `threshold` (or stays under it with `higher_is_better: false`). No score is a failure (SCORE_MISSING).
- `calibration`: a JSONL file of `{"id", "case", "expect": "pass"|"fail"}`. Before a scored gate counts, its test
  scores every case (handed one at a time as `DRIVE_CONTRACT_CASE`, a JSON file of the case), and the gate counts
  only if it agrees with at least `min_agreement` of the known-good cases and, separately, of the known-bad ones. This is seen-red for a
  judge: one that passes a known-bad case is a rubber stamp (JUDGE_UNCALIBRATED). The result is kept per digest of
  the definition, calibration file, skills and verifier files, so it reruns only when one of them changes.
- `outputs`: project-relative files the test writes. After a pass each must exist (OUTPUT_MISSING) and its hash goes
  into the receipt; a dependent gets them as `DRIVE_CONTRACT_UPSTREAM` (contract -> path -> sha256) and fails when a
  file changed since its producer passed (UPSTREAM_OUTPUT_CHANGED).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from tempfile import NamedTemporaryFile

SCORE_LINE = re.compile(r'^DRIVE_CONTRACT_SCORE=(-?[0-9]+(?:\.[0-9]+)?)\s*$', re.M)
CALIBRATION_DIR = Path('.contract-runs/calibration')
CASE_TIMEOUT = 900
DEFAULT_AGREEMENT = 0.8


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()


def project_relative(value):
    path = PurePosixPath(value)
    return (isinstance(value, str) and bool(path.parts) and not path.is_absolute() and '..' not in path.parts
            and '\0' not in value and path.parts[0] not in {'.git', '.contract-runs'})


# -- parsing -----------------------------------------------------------------------------------------------------

def parse_fields(name, data):
    """Validate the micro-harness fields of a definition; return them in the dataclass's shape."""
    values = {}
    skills = data.get('skills', [])
    if (not isinstance(skills, list)
            or not all(isinstance(s, dict) and set(s) == {'name', 'sha256'} and isinstance(s['name'], str)
                       and re.fullmatch(r'[0-9a-f]{64}', str(s['sha256'])) for s in skills)):
        raise ValueError(f'{name} skills must be a list of {{"name", "sha256"}} pins (declare with --skill)')
    values['skills'] = tuple((s['name'], s['sha256']) for s in skills)
    score = data.get('score')
    if score is not None:
        if (not isinstance(score, dict) or set(score) - {'threshold', 'higher_is_better', 'min_agreement'}
                or not isinstance(score.get('threshold'), (int, float)) or isinstance(score.get('threshold'), bool)
                or not isinstance(score.get('higher_is_better', True), bool)
                or not 0 < float(score.get('min_agreement', DEFAULT_AGREEMENT)) <= 1):
            raise ValueError(f'{name} score must be {{"threshold": number, "higher_is_better"?: bool, '
                             '"min_agreement"?: (0, 1]}}')
        score = tuple(sorted(score.items()))
    values['score'] = score
    calibration = data.get('calibration', '')
    if calibration and (not project_relative(calibration) or score is None):
        raise ValueError(f'{name} calibration must be a project-relative file, and needs a score threshold')
    values['calibration'] = calibration
    outputs = data.get('outputs', [])
    if not isinstance(outputs, list) or not all(project_relative(o) and not any(c in o for c in '*?[') for o in outputs):
        raise ValueError(f'{name} outputs must be project-relative file paths (no globs)')
    values['outputs'] = tuple(dict.fromkeys(outputs))
    return values


def definition_fields(contract):
    data = {}
    if contract.skills:
        data['skills'] = [{'name': n, 'sha256': s} for n, s in contract.skills]
    if contract.score is not None:
        data['score'] = dict(contract.score)
    if contract.calibration:
        data['calibration'] = contract.calibration
    if contract.outputs:
        data['outputs'] = list(contract.outputs)
    return data


# -- skills ------------------------------------------------------------------------------------------------------

def find_skill(project, name):
    from skills_index import discover_skills
    for skill in discover_skills(Path(project)):
        if skill['name'] == name:
            return Path(skill['path'])
    return None


def pin(project, names):
    pins = []
    for name in dict.fromkeys(names):
        path = find_skill(project, name)
        if path is None:
            raise ValueError(f'No installed skill is named {name}: `contract.py skills "{name}"` lists near matches')
        pins.append({'name': name, 'sha256': sha256_file(path)})
    return pins


def skill_paths(project, contract):
    """(name -> path for the bound skills, problems). A problem is SKILL_MISSING or SKILL_CHANGED."""
    paths, problems = {}, []
    for name, pinned in contract.skills:
        path = find_skill(project, name)
        if path is None:
            problems.append(f'SKILL_MISSING {name}: no installed SKILL.md has this name')
            continue
        now = sha256_file(path)
        if now != pinned:
            problems.append(f'SKILL_CHANGED {name}: pinned {pinned[:12]}, now {now[:12]} ({path}). Read the change, '
                            f'then `contract.py pin-skills {contract.name}` to take it')
            continue
        paths[name] = str(path)
    return paths, problems


# -- scores and calibration --------------------------------------------------------------------------------------

def score_of(output):
    found = SCORE_LINE.findall(output or '')
    return float(found[-1]) if found else None


def passes(contract, score):
    cfg = dict(contract.score)
    if cfg.get('higher_is_better', True):
        return score >= cfg['threshold']
    return score < cfg['threshold']


def verdict(contract, code, output):
    """None when a scored test passed; else the reason. Unscored contracts pass on exit 0 alone."""
    if contract.score is None:
        return None if code == 0 else f'exit {code}'
    score = score_of(output)
    if score is None:
        return 'SCORE_MISSING: the test printed no DRIVE_CONTRACT_SCORE=<number> line'
    if code != 0:
        return f'exit {code} (score {score})'
    if not passes(contract, score):
        cfg = dict(contract.score)
        op = '<' if cfg.get('higher_is_better', True) else '>='
        return f'SCORE_BELOW {score:g} {op} {cfg["threshold"]:g}'
    return None


def load_cases(project, contract):
    path = Path(project) / contract.calibration
    if not path.is_file() or path.is_symlink():
        raise ValueError(f'{contract.name} calibration file is missing: {contract.calibration}')
    cases = []
    for number, line in enumerate(path.read_text().split('\n'), 1):
        if not line.strip():
            continue
        case = json.loads(line)
        if not isinstance(case, dict) or case.get('expect') not in ('pass', 'fail') or 'case' not in case:
            raise ValueError(f'{contract.calibration}:{number} must be {{"id", "case", "expect": "pass"|"fail"}}')
        cases.append({'id': str(case.get('id', number)), 'case': case['case'], 'expect': case['expect']})
    if not any(c['expect'] == 'fail' for c in cases):
        raise ValueError(f'JUDGE_UNCALIBRATED {contract.name}: the calibration set has no known-bad case '
                         '("expect": "fail"), so nothing shows the judge can fail')
    if not any(c['expect'] == 'pass' for c in cases):
        raise ValueError(f'JUDGE_UNCALIBRATED {contract.name}: the calibration set has no known-good case')
    return cases


def calibration_key(project, contract):
    from regressions import definition_digest
    parts = [definition_digest(contract), sha256_file(Path(project) / contract.calibration)]
    for pattern in contract.verifier_inputs or ():
        for path in sorted(Path(project).glob(pattern)):
            if path.is_file():
                parts.append(f'{pattern}:{sha256_file(path)}')
    for word in contract.test:
        path = Path(project) / word
        if project_relative(word) and path.is_file():
            parts.append(f'{word}:{sha256_file(path)}')
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def run(cwd, argv, env=None, timeout=CASE_TIMEOUT):
    try:
        done = subprocess.run(list(argv), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors='replace', timeout=timeout,
                              env=env, check=False)
        return done.returncode, done.stdout
    except subprocess.TimeoutExpired:
        return 124, f'timed out after {timeout}s'
    except (OSError, ValueError) as error:
        return 127, str(error)


def calibrate(project, contract, env, *, reuse=True):
    """Score every calibration case; return the record. `ok` is False for a judge that disagrees too often."""
    project = Path(project)
    key = calibration_key(project, contract)
    kept = project / CALIBRATION_DIR / f'{contract.name}.json'
    if reuse and kept.is_file() and not kept.is_symlink():
        try:
            record = json.loads(kept.read_text())
            if record.get('key') == key:
                return {**record, 'reused': True}
        except ValueError:
            pass
    cases = load_cases(project, contract)
    rows = []
    for case in cases:
        with NamedTemporaryFile('w', suffix='.json', delete=False) as handle:
            json.dump(case['case'], handle)
        try:
            code, output = run(project, contract.test, env={**env, 'DRIVE_CONTRACT_CASE': handle.name})
        finally:
            os.unlink(handle.name)
        score = score_of(output)
        said = None if score is None else ('pass' if passes(contract, score) else 'fail')
        rows.append({'id': case['id'], 'expect': case['expect'], 'score': score, 'said': said})
    agree = sum(1 for r in rows if r['said'] == r['expect']) / len(rows)
    need = float(dict(contract.score).get('min_agreement', DEFAULT_AGREEMENT))

    def share(label):
        same = [r for r in rows if r['expect'] == label]
        return sum(1 for r in same if r['said'] == label) / len(same)

    # Agreement must hold for each label on its own: otherwise a judge that rejects everything clears the bar
    # whenever the set has more bad cases than good ones.
    good, bad = share('pass'), share('fail')
    record = {'key': key, 'agreement': round(agree, 4), 'good_agreement': round(good, 4), 'bad_agreement': round(bad, 4),
              'min_agreement': need, 'cases': rows, 'ok': good >= need and bad >= need}
    kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    kept.write_text(json.dumps(record, indent=1) + '\n')
    return record


def describe_calibration(contract, record):
    if record['ok']:
        return f'CALIBRATED agreement {record["agreement"]:.2f} on {len(record["cases"])} cases'
    wrong = [f'{r["id"]} (expected {r["expect"]}, said {r["said"]}, score {r["score"]})'
             for r in record['cases'] if r['said'] != r['expect']]
    return (f'JUDGE_UNCALIBRATED {contract.name}: known-good agreement {record["good_agreement"]:.2f}, known-bad '
            f'agreement {record["bad_agreement"]:.2f}, each must reach {record["min_agreement"]:.2f}; wrong on: '
            f'{", ".join(wrong) or "none"}')


# -- outputs -----------------------------------------------------------------------------------------------------

def output_digests(project, contract):
    """(path -> sha256, problems) for the declared outputs, read after the test passed."""
    found, problems = {}, []
    for rel in contract.outputs:
        path = Path(project) / rel
        if not path.is_file() or path.is_symlink():
            problems.append(f'OUTPUT_MISSING {rel}: the test passed without writing it')
            continue
        found[rel] = sha256_file(path)
    return found, problems


def upstream(project, contract, produced, history):
    """(contract -> path -> sha256 of each prerequisite's outputs, problems for any that changed since it passed)."""
    handed, problems = {}, []
    for dependency in contract.prerequisites:
        outputs = produced.get(dependency)
        if outputs is None:
            outputs = (history.get(dependency) or {}).get('outputs')
        if not outputs:
            continue
        handed[dependency] = outputs
        for rel, sha in outputs.items():
            path = Path(project) / rel
            now = sha256_file(path) if path.is_file() else 'missing'
            if now != sha:
                problems.append(f'UPSTREAM_OUTPUT_CHANGED {dependency} {rel}: {sha[:12]} when it passed, now '
                                f'{now[:12]}')
    return handed, problems


def environment(skills=None, handed=None, base=None):
    env = dict(os.environ if base is None else base)
    if skills is not None:
        env['DRIVE_CONTRACT_SKILLS'] = json.dumps(skills)
    if handed:
        env['DRIVE_CONTRACT_UPSTREAM'] = json.dumps(handed)
    return env


def is_gate(contract, produced=None, history=None):
    """A contract runs as a gate when it declares gate fields, or a prerequisite handed it outputs."""
    if contract.skills or contract.score is not None or contract.outputs:
        return True
    if produced is None:
        return False
    return any(produced.get(dep) or (history or {}).get(dep, {}).get('outputs') for dep in contract.prerequisites)


def run_gate(project, contract, label, *, produced, history, run_logged):
    """Run one micro-harness gate the way `check` runs any contract; return (status, detail, log text, evidence)."""
    lines, evidence = [], {}
    skills, problems = skill_paths(project, contract)
    handed, changed = upstream(project, contract, produced, history)
    problems += changed
    env = environment(skills if contract.skills else None, handed)
    if not problems and contract.calibration:
        try:
            record = calibrate(project, contract, env)
        except (OSError, ValueError) as error:
            problems.append(str(error))
        else:
            lines.append(describe_calibration(contract, record))
            evidence['calibration'] = {'agreement': record['agreement'], 'cases': len(record['cases'])}
            if not record['ok']:
                problems.append(lines[-1])
    if problems:
        text = f'CHECK {contract.name} {label}\n' + ''.join(f'{line}\n' for line in lines + problems)
        text += f'FAIL {contract.name} gate\n'
        print(text, end='', flush=True)
        return 'FAIL', f' ({problems[0].split(":")[0]})', text, evidence
    print(f'CHECK {contract.name} {label}', flush=True)
    code, text = run_logged(project, contract.name, contract.test, label, env=env, extra=lines, verdict=False)
    reason = verdict(contract, code, text)
    score = score_of(text)
    tail = []
    if score is not None:
        evidence['score'] = score
        tail.append(f'SCORE {score:g}')
    if reason is None and contract.outputs:
        found, missing = output_digests(project, contract)
        if missing:
            reason = missing[0]
            tail += missing
        else:
            evidence['outputs'] = found
            tail += [f'OUTPUT {rel} {sha}' for rel, sha in found.items()]
    if reason is not None and not reason.startswith('exit') and reason not in tail:
        tail.append(reason)
    status = 'PASS' if reason is None else 'FAIL'
    tail.append(f'{status} {contract.name} gate')
    addition = ''.join(f'{line}\n' for line in tail)
    print(addition, end='', flush=True)
    text += addition
    return status, '' if reason is None else f' ({reason.split(":")[0]})', text, evidence


def qualify(project, contract):
    """Seen-red for a calibrated judge: the qualified record, or ValueError naming the cases it got wrong."""
    from datetime import datetime, timezone
    skills, problems = skill_paths(project, contract)
    if problems:
        raise ValueError('; '.join(problems))
    record = calibrate(project, contract, environment(skills if contract.skills else None), reuse=False)
    if not record['ok']:
        raise ValueError(describe_calibration(contract, record))
    known_bad = sum(1 for r in record['cases'] if r['expect'] == 'fail')
    return {'by': 'calibration', 'agreement': str(record['agreement']), 'known_bad': known_bad,
            'at': datetime.now(timezone.utc).isoformat()}
