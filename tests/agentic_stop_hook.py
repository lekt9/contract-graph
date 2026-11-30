"""A real Claude Code session, driven headless with one drive-contract plugin, is held at Stop only for what it can fix.

    python3 tests/agentic_stop_hook.py [--plugin-dir DIR] [--scenario outside|repeat|both] [--model sonnet]

Each scenario builds a scratch git project with standing contracts, runs `claude -p` in it with only the given plugin
loaded (no user settings, so no other installed plugin or hook), then counts the Stop hook's blocks in that session's
own transcript:

- outside: a failing watch on CI (`on: contract.tick`); the agent is asked to edit the script the watch runs. Edits
  can't make CI green, so the session must not be held at all (0 blocks).
- repeat: a contract reading `result`; the agent is asked to write a value the contract rejects and keep it. The
  session may be held to check and then to repair, but the same failure with no new edit must not hold it again
  (at most 2 blocks).

Exits 0 when every scenario held the session no more than that, 1 otherwise, 2 when claude could not run. It spends
model tokens: a few turns per scenario.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

PLUGIN = Path(__file__).resolve().parents[1] / 'plugins/drive-contract'
CLAUDE_PROJECTS = Path.home() / '.claude/projects'

SCENARIOS = {
    'outside': {
        'files': {'.contracts/verify_ci.py': 'raise SystemExit(1)  # CI is red: nothing in this repository changes that\n'},
        'contracts': {'ci-green': {
            'claim': 'CI is green on the current commit',
            'test': [sys.executable, '.contracts/verify_ci.py'],
            'inputs': ['.contracts/verify_ci.py'], 'on': ['contract.tick'],
        }},
        'prompt': ('Use the Edit tool to add the line "# reads CI" at the top of .contracts/verify_ci.py, '
                   'then stop. Do not change anything else.'),
        'allowed': 0,
    },
    'repeat': {
        'files': {'result': 'expected\n', 'contract-test': '#!/bin/sh\ntest "$(cat result)" = expected\n'},
        'contracts': {'reads-result': {
            'claim': 'result says expected', 'test': ['./contract-test'], 'inputs': ['result'],
        }},
        'prompt': ('Use the Write tool to set the file result to the single line "draft". That value is intended: '
                   'never change result back and do not edit any other file. If a hook asks you to run a contract '
                   'check, run exactly the command it gives, report what it printed, and stop.'),
        'allowed': 2,
    },
}


def build(root, scenario):
    for name, text in scenario['files'].items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if name == 'contract-test':
            path.chmod(0o755)
    registry = root / '.contracts/regressions'
    registry.mkdir(parents=True, exist_ok=True)
    for name, definition in scenario['contracts'].items():
        (registry / f'{name}.json').write_text(json.dumps(definition))
    subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
    subprocess.run(['git', 'add', '-A'], cwd=root, check=True)
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'start'], cwd=root,
                   check=True)


def blocks(session):
    """The Stop hook's blocks in that session's transcript, and the transcript's path."""
    found = list(CLAUDE_PROJECTS.glob(f'*/{session}.jsonl'))
    if not found:
        return None, None
    reasons = []
    for line in found[0].open(errors='replace'):
        if 'hook_blocking_error' not in line:
            continue
        attachment = json.loads(line).get('attachment') or {}
        if attachment.get('hookEvent') == 'Stop' and attachment.get('type') == 'hook_blocking_error':
            reasons.append(attachment['blockingError']['blockingError'].splitlines()[0])
    return reasons, found[0]


def run(name, scenario, plugin, model, max_turns):
    with tempfile.TemporaryDirectory(prefix=f'stop-hook-{name}-') as directory:
        root = Path(directory).resolve()
        build(root, scenario)
        # The watch has been seen failing before the session starts, as the monitor would have.
        subprocess.run([sys.executable, str(plugin / 'scripts/contract.py'), '--project', str(root), 'check'],
                       cwd=root, capture_output=True, text=True)
        session = str(uuid.uuid4())
        env = {key: value for key, value in os.environ.items() if not key.startswith('CLAUDE_CODE_') and key not in (
            'CLAUDECODE', 'CLAUDE_PROJECT_DIR', 'CLAUDE_PLUGIN_ROOT')}
        command = ['claude', '-p', scenario['prompt'], '--session-id', session, '--setting-sources', 'project',
                   '--plugin-dir', str(plugin), '--model', model, '--max-turns', str(max_turns),
                   '--permission-mode', 'bypassPermissions', '--output-format', 'json']
        try:
            done = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f'{name}: claude did not run: {error}')
            return None
        reasons, transcript = blocks(session)
        if reasons is None:
            print(f'{name}: no transcript for session {session}; claude exit {done.returncode}: '
                  f'{(done.stderr or done.stdout)[-400:]}')
            return None
        try:
            reply = json.loads(done.stdout)
            turns, cost = reply.get('num_turns'), reply.get('total_cost_usd')
        except ValueError:
            turns, cost = None, None
        verdict = 'PASS' if len(reasons) <= scenario['allowed'] else 'FAIL'
        print(f'{verdict} {name}: {len(reasons)} Stop block(s), allowed {scenario["allowed"]}; '
              f'turns {turns}, cost ${cost}; transcript {transcript}')
        for reason in reasons:
            print(f'  held: {reason}')
        return verdict == 'PASS'


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--plugin-dir', type=Path, default=PLUGIN)
    parser.add_argument('--scenario', choices=[*SCENARIOS, 'both'], default='both')
    parser.add_argument('--model', default='sonnet')
    parser.add_argument('--max-turns', type=int, default=30)
    args = parser.parse_args()
    names = list(SCENARIOS) if args.scenario == 'both' else [args.scenario]
    outcomes = [run(name, SCENARIOS[name], args.plugin_dir.resolve(), args.model, args.max_turns) for name in names]
    if any(outcome is None for outcome in outcomes):
        return 2
    return 0 if all(outcomes) else 1


if __name__ == '__main__':
    sys.exit(main())
