"""A real Claude Code session that starts in a project with many failing outside-state contracts hears one short line.

    python3 tests/agentic_session_start.py [--plugin-dir DIR] [--limit 250] [--model haiku]

Builds a scratch project with 12 standing contracts on `contract.tick` that fail, runs one monitor tick (as the
launchd timer would), then starts `claude -p` there with only the given plugin loaded (no user settings), and reads
what the SessionStart hook added to that session's own transcript. Exits 0 when it is one line of at most `--limit`
characters before its detail command (whose length is the install path's), 1 when longer, 2 when claude could not run. Spends one short model turn.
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


def injected(session):
    found = list(CLAUDE_PROJECTS.glob(f'*/{session}.jsonl'))
    if not found:
        return None, None
    texts = []
    for line in found[0].open(errors='replace'):
        if 'SessionStart' not in line:
            continue
        attachment = json.loads(line).get('attachment') or {}
        if attachment.get('hookEvent') == 'SessionStart' and attachment.get('type') == 'hook_additional_context':
            content = attachment.get('content')
            texts.append(content if isinstance(content, str) else '\n'.join(map(str, content or [])))
    return texts, found[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--plugin-dir', type=Path, default=PLUGIN)
    parser.add_argument('--limit', type=int, default=250)
    parser.add_argument('--model', default='haiku')
    args = parser.parse_args()
    plugin = args.plugin_dir.resolve()
    with tempfile.TemporaryDirectory(prefix='session-start-') as directory:
        root = Path(directory).resolve()
        registry = root / '.contracts/regressions'
        registry.mkdir(parents=True)
        for index in range(12):
            (registry / f'staging-release-watch-{index:02d}.json').write_text(json.dumps({
                'claim': f'release check {index} is green', 'on': ['contract.tick'],
                'test': [sys.executable, '-c', f'print("red: run {index} has not finished"); raise SystemExit(1)'],
            }))
        subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
        env = {key: value for key, value in os.environ.items() if not key.startswith('CLAUDE_CODE_') and key not in (
            'CLAUDECODE', 'CLAUDE_PROJECT_DIR', 'CLAUDE_PLUGIN_ROOT')}
        env['CONTRACT_NOTIFY_COMMAND'] = ''
        subprocess.run([sys.executable, str(plugin / 'scripts/contract.py'), '--project', str(root), 'tick',
                        '--every', '600'], cwd=root, env=env, capture_output=True, text=True)
        session = str(uuid.uuid4())
        try:
            done = subprocess.run(
                ['claude', '-p', 'Reply with the single word ready.', '--session-id', session,
                 '--setting-sources', 'project', '--plugin-dir', str(plugin), '--model', args.model,
                 '--max-turns', '2', '--output-format', 'json'],
                cwd=root, env=env, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f'claude did not run: {error}')
            return 2
        texts, transcript = injected(session)
        if texts is None:
            print(f'no transcript for {session}; claude exit {done.returncode}: {(done.stderr or done.stdout)[-300:]}')
            return 2
        report = '\n'.join(text for text in texts if 'contract' in text.lower())
        lines = report.count('\n') + 1 if report else 0
        summary = report.partition(' Detail: ')[0]
        verdict = 'PASS' if report and lines == 1 and len(summary) <= args.limit else 'FAIL'
        print(f'{verdict} session start added {len(report)} characters in {lines} line(s) about contracts, '
              f'{len(summary)} before its detail command (limit {args.limit}, one line); transcript {transcript}')
        print(f'  heard: {report[:600]}')
        return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
