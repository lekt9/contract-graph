"""A standing test is accepted only once it has been seen to fail, and a judgment of it must quote its run.

From exit-zero: a gate that cannot fail proves nothing, and a proof written in the agent's own words is a claim, not
evidence. So `declare --test` qualifies the test before registering it, by the first control that shows a failure:

- pre-work: the test fails now, before the work it guards is done (declare first, then build);
- control: `--control '<shell command>'` breaks a scratch copy of the project, and the test then fails there;
- empty-world: every declared input is emptied in a scratch copy, and the test then fails there.

A test none of these can make fail is refused unless `--unqualified '<reason>'` says why (a watch on outside state
that is green right now, say); the reason is kept in the definition. Every check writes the contract's run log to
`.contract-runs/logs/<name>.log`, and `mark` on a standing contract needs `--proof` to quote at least one whole line of
that log, written after the last iterate.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

LOGS = Path('.contract-runs/logs')
MAX_LOG = 1 << 20
MIN_QUOTE = 12
MAX_COPY = 2 << 30
QUALIFY_TIMEOUT = 1800


def log_path(project, name):
    return Path(project) / LOGS / f'{name}.log'


def write_log(project, name, text):
    path = log_path(project, name)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError(f'Contract logs must be local files: {path}')
    data = text[-MAX_LOG:]
    scratch = path.with_suffix(f'.{os.getpid()}.tmp')
    scratch.write_text(data)
    scratch.replace(path)
    return path


def run_test(cwd, argv):
    try:
        done = subprocess.run(list(argv), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors='replace', timeout=QUALIFY_TIMEOUT,
                              check=False)
        return done.returncode, done.stdout
    except subprocess.TimeoutExpired:
        return 124, f'timed out after {QUALIFY_TIMEOUT}s'
    except (OSError, ValueError) as error:
        return 127, str(error)


def _git_root(project):
    done = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=project, capture_output=True, text=True,
                          check=False)
    return Path(done.stdout.strip()).resolve() if done.returncode == 0 else None


@contextmanager
def scratch_copy(project):
    """A throwaway copy of the project's current files: a Git snapshot worktree in a checkout root, else a plain
    copy (refused past 2 GiB). The original is never touched."""
    project = Path(project).resolve()
    if _git_root(project) == project:
        from repair import RepairWorkspace
        job = RepairWorkspace(project, f'qualify-{uuid4().hex}')
        try:
            with job.verification_checkout(job.pin_base()) as copy:
                yield copy
        finally:
            shutil.rmtree(job.directory, ignore_errors=True)
        return
    total = 0
    for root, directories, files in os.walk(project):
        directories[:] = [entry for entry in directories if entry not in ('.git', '.contract-runs')]
        for entry in files:
            try:
                total += os.lstat(os.path.join(root, entry)).st_size
            except OSError:
                continue
            if total > MAX_COPY:
                raise ValueError('the project is too large to copy for a control run; use --unqualified or '
                                 'declare it in a Git checkout')
    with TemporaryDirectory(prefix='contract-qualify-') as scratch:
        copy = Path(scratch) / project.name
        shutil.copytree(project, copy, symlinks=True, ignore=shutil.ignore_patterns('.git', '.contract-runs'))
        yield copy


def qualify(project, contract, *, control=None, unqualified=None):
    """How the test was seen to fail, as the definition's `qualified` record. Raises when nothing shows it can."""
    at = datetime.now(timezone.utc).isoformat()
    if unqualified is not None:
        if not unqualified.strip():
            raise ValueError('Give the reason with --unqualified "<why no control can make this test fail>"')
        return {'by': 'unqualified', 'reason': unqualified.strip(), 'at': at}
    if contract.calibration:
        # A calibrated judge is seen to fail by scoring its own known-bad cases low (micro.py).
        from micro import qualify as qualify_judge
        return qualify_judge(project, contract)
    code, output = run_test(project, contract.test)
    if contract.score is not None and code == 0:
        from micro import verdict
        if verdict(contract, code, output) is not None:
            return {'by': 'pre-work', 'exit': 1, 'at': at}
    if code != 0:
        return {'by': 'pre-work', 'exit': code, 'at': at}
    tried = ['pre-work (it passes now)']
    if control:
        with scratch_copy(project) as copy:
            broke = subprocess.run(control, shell=True, cwd=copy, capture_output=True, text=True, check=False)
            if broke.returncode != 0:
                raise ValueError(f'--control exited {broke.returncode} in the scratch copy: '
                                 f'{(broke.stderr or broke.stdout).strip()[-300:]}')
            code, _ = run_test(copy, contract.test)
        if code != 0:
            return {'by': 'control', 'control': control, 'exit': code, 'at': at}
        tried.append('your --control (the test still passed)')
    elif contract.inputs:
        with scratch_copy(project) as copy:
            emptied = 0
            for pattern in contract.inputs:
                for path in copy.glob(pattern):
                    if path.is_file() and not path.is_symlink():
                        path.write_bytes(b'')
                        emptied += 1
            code = run_test(copy, contract.test)[0] if emptied else 0
        if emptied and code != 0:
            return {'by': 'empty-world', 'emptied': emptied, 'exit': code, 'at': at}
        tried.append('empty-world (the test passed with its inputs emptied)' if emptied
                     else 'empty-world (no declared input exists)')
    raise ValueError(
        f'{contract.name} has not been seen to fail, so it may be unable to: tried {", ".join(tried)}. Declare it '
        'before the work so it fails now, give --control "<command that breaks what it guards>", declare the '
        '--input files it reads so an empty-world run can try, or pass --unqualified "<reason>".'
    )


def quoted(project, name, proof, since):
    """None when `proof` quotes a whole line of the contract's run log written at or after `since`; else why not."""
    path = log_path(project, name)
    if not path.is_file():
        return f'{name} has no run log at {path}; iterate it first'
    try:
        stamp = datetime.fromisoformat(since.replace('Z', '+00:00')).timestamp() if since else 0
    except ValueError:
        stamp = 0
    if path.stat().st_mtime + 2 < stamp:
        return f'{path} is older than the last iterate; iterate again'
    lines = {line.strip() for line in path.read_text(errors='replace').splitlines() if len(line.strip()) >= MIN_QUOTE}
    if not any(line in proof for line in lines):
        return (f'--proof must quote at least one whole line (12+ characters) of the run log verbatim, so the '
                f'judgment rests on what ran, not on a description of it. Log: {path}')
    return None
