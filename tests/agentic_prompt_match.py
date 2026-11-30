"""A real Codex session is told, at prompt time, the defining file of a related standing contract.

    python3 tests/agentic_prompt_match.py

Builds a scratch project with two standing contracts, installs this checkout's drive-contract plugin into an
isolated Codex home, and runs `codex exec` twice with no Memory Index environment. The address and key come from
files under that home, and the lookup goes to the live index. The session rollout's developer message is what
Codex handed the model:

- a prompt about letting a guest check out names `.contracts/rules/flow.json` (the rule file that defines the
  contract) and does not name the other contract;
- a prompt about adding a button names no standing contract.

Exits 0 when both hold, 1 when a note is wrong, 2 when Codex or the index cannot run. It spends model tokens:
one short turn per prompt.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / 'plugins/drive-contract'
RELATED = 'Let a guest check out. Reply with the single word pong. Do not use tools.'
UNRELATED = 'Add a button. Reply with the single word pong. Do not use tools.'
DEFINING = '.contracts/rules/flow.json'


def index_url():
    """The first Memory Index that answers /health: the environment, the private file, then the two loopbacks."""
    candidates = []
    for address in (os.environ.get('MEMORY_INDEX_URL', '').strip(),):
        if address:
            candidates.append(address.rstrip('/'))
    try:
        filed = (Path.home() / '.config/contract-graph/memory-index-url').read_text().strip().rstrip('/')
    except OSError:
        filed = ''
    if filed and filed not in candidates:
        candidates.append(filed)
    for address in ('http://127.0.0.1:18082', 'http://127.0.0.1:8082'):
        if address not in candidates:
            candidates.append(address)
    for address in candidates:
        try:
            with urlopen(address + '/health', timeout=3) as response:
                if response.status == 200:
                    return address
        except OSError:
            continue
    return None


def developer_notes(rollout):
    """Text Codex placed in developer messages, which is model input, including hook context."""
    notes = []
    for line in Path(rollout).read_text(errors='replace').splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        payload = event.get('payload') or {}
        if event.get('type') != 'response_item' or payload.get('type') != 'message' or payload.get('role') != 'developer':
            continue
        for part in payload.get('content') or []:
            text = part.get('text') or ''
            if text:
                notes.append(text)
    return notes


def standing_notes(notes):
    return [text for text in notes if 'Standing contracts that may apply to this prompt:' in text]


def build_project(root):
    rules = root / '.contracts/rules'
    regressions = root / '.contracts/regressions'
    rules.mkdir(parents=True)
    regressions.mkdir(parents=True)
    (rules / 'flow.json').write_text(json.dumps({
        'cases': ['guest'],
        'claim': 'A {case} can check out without creating an account',
        'test': ['true'],
    }))
    (regressions / 'tape-backup.json').write_text(json.dumps({
        'claim': 'The Sunday tape-backup window starts at 03:00 and names the offsite robot',
        'test': ['true'],
    }))
    subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
    subprocess.run(['git', 'add', '-A'], cwd=root, check=True)
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'start'], cwd=root, check=True)


def prepare_home(home, url):
    config = home / '.config/contract-graph'
    config.mkdir(parents=True, mode=0o700)
    source = Path.home() / '.config/contract-graph/memory-index-api-key'
    if not source.is_file():
        raise OSError(f'no Memory Index key at {source}')
    key = config / 'memory-index-api-key'
    key.write_bytes(source.read_bytes())
    key.chmod(0o600)
    (config / 'memory-index-url').write_text(url + '\n')


def child_env(home, codex_home):
    env = os.environ.copy()
    for name in ('MEMORY_INDEX_URL', 'MEMORY_INDEX_API_KEY'):
        env.pop(name, None)
    env['HOME'] = str(home)
    env['CODEX_HOME'] = str(codex_home)
    return env


def run_checked(command, env, cwd):
    done = subprocess.run(command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or '').strip()
        raise RuntimeError(f'{command[0]} {" ".join(command[1:3])} exited {done.returncode}: {detail[-500:]}')


def install_plugin(env, repo):
    run_checked(['codex', 'plugin', 'marketplace', 'add', str(repo)], env, repo)
    run_checked(['codex', 'plugin', 'add', 'drive-contract@contract-archive'], env, repo)
    hooks = list(Path(env['CODEX_HOME']).glob('plugins/cache/contract-archive/drive-contract/*/hooks/codex.json'))
    scripts = list(Path(env['CODEX_HOME']).glob(
        'plugins/cache/contract-archive/drive-contract/*/scripts/semantic_intake.py'))
    if not hooks or 'UserPromptSubmit' not in hooks[0].read_text() or len(scripts) != 1:
        raise RuntimeError('the installed Codex plugin has no UserPromptSubmit hook')
    return scripts[0].parent


def warm(env, project, scripts):
    """Fill the hook's own embedding cache from the live index before the turn.

    The prompt hook allows the lookup 3 seconds. A cold embed can miss that and the turn then
    carries no note. The cache key includes the installed adapter, so this uses that adapter.
    """
    code = (
        'import sys\n'
        'sys.path.insert(0, sys.argv[1])\n'
        'from pathlib import Path\n'
        'from semantic_intake import DEFAULT_MODEL, default_adapter, match\n'
        'project = Path(sys.argv[2])\n'
        'adapter = default_adapter()\n'
        'for prompt in sys.argv[3:]:\n'
        '    match(project, prompt[:8000], None, DEFAULT_MODEL, adapter, 3, timeout=30)\n'
    )
    done = subprocess.run(
        ['python3', '-c', code, str(scripts), str(project), RELATED, UNRELATED],
        env=env, cwd=project, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    if done.returncode != 0:
        raise RuntimeError(f'embedding warmup failed: {(done.stderr or done.stdout)[-400:]}')


def ask(env, project, prompt):
    done = subprocess.run(
        ['codex', 'exec', '--json', '--skip-git-repo-check', '--dangerously-bypass-hook-trust',
         '--sandbox', 'read-only', '-c', 'model_reasoning_effort="low"', '-C', str(project), prompt],
        env=env, cwd=project, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
    thread = None
    for line in done.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get('type') == 'thread.started':
            thread = event.get('thread_id')
            break
    if not thread:
        raise RuntimeError(f'codex produced no thread (exit {done.returncode}): {(done.stderr or done.stdout)[-400:]}')
    found = list(Path(env['CODEX_HOME']).glob(f'sessions/**/*{thread}.jsonl'))
    if not found:
        raise RuntimeError(f'no rollout for thread {thread} (exit {done.returncode})')
    return found[0]


def judge(label, rollout, expect):
    """'pass', 'missing' (no note at all), or 'wrong' (a note that names the wrong file)."""
    notes = standing_notes(developer_notes(rollout))
    if expect:
        if not notes:
            print(f'FAIL {label}: expected the defining file {DEFINING} and not the other contract, got: none')
            return 'missing'
        if len(notes) != 1 or DEFINING not in notes[0] or '.contracts/regressions/' in notes[0] or 'tape-backup' in notes[0]:
            print(f'FAIL {label}: expected the defining file {DEFINING} and not the other contract, '
                  f'got: {notes[0].splitlines()[0]}')
            return 'wrong'
        print(f'PASS {label}: developer note names {DEFINING}')
        return 'pass'
    if notes:
        print(f'FAIL {label}: unrelated prompt was given a standing contract: {notes[0].splitlines()[0]}')
        return 'wrong'
    print(f'PASS {label}: no standing-contract note')
    return 'pass'


def main():
    if shutil.which('codex') is None:
        print('codex is not on PATH')
        return 2
    url = index_url()
    if not url:
        print('the Memory Index did not answer /health')
        return 2
    auth = Path.home() / '.codex/auth.json'
    if not auth.is_file():
        print(f'codex auth is missing at {auth}')
        return 2
    try:
        with tempfile.TemporaryDirectory(prefix='prompt-match-') as directory:
            root = Path(directory)
            project = root / 'proj'
            home = root / 'home'
            codex_home = root / 'codex'
            project.mkdir()
            home.mkdir()
            codex_home.mkdir()
            build_project(project)
            prepare_home(home, url)
            (codex_home / 'auth.json').symlink_to(auth)
            env = child_env(home, codex_home)
            scripts = install_plugin(env, REPO)
            warm(env, project, scripts)
            related = ask(env, project, RELATED)
            verdict = judge('related', related, True)
            if verdict == 'missing':
                print('retry related: the first session had no standing-contract note')
                related = ask(env, project, RELATED)
                verdict = judge('related', related, True)
            if verdict != 'pass':
                return 1
            unrelated = ask(env, project, UNRELATED)
            if judge('unrelated', unrelated, False) != 'pass':
                return 1
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f'codex did not run: {error}')
        return 2
    print('PASS prompt-match-reaches-the-agent: related developer note names .contracts/rules/flow.json; '
          'unrelated prompt has no standing-contract note')
    return 0


if __name__ == '__main__':
    sys.exit(main())
