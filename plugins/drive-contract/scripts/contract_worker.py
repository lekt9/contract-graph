"""Run one contract operation over a JSON request and result on stdio."""

import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile


def check_environment(evidence, context=None):
    env = dict(os.environ)
    env.pop('CONTRACT_EVIDENCE_JSON', None)
    if evidence:
        env['CONTRACT_EVIDENCE_JSON'] = json.dumps(evidence)
    env.pop('CONTRACT_EVENT_JSON', None)
    if context is not None:
        env['CONTRACT_EVENT_JSON'] = json.dumps(context)
    return env


def run_check(argv, project, evidence=None, context=None, *, timeout=120, echo=False):
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(argv, cwd=project, env=check_environment(evidence, context), stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=subprocess.STDOUT, timeout=timeout, check=False)
            code = result.returncode
        except subprocess.TimeoutExpired:
            code = 124
        except OSError as error:
            return {'status': 'FAIL', 'output': str(error)}
        output.seek(max(0, output.tell() - 2400))
        tail = output.read().decode(errors='replace')
        if echo:
            output.seek(0)
            shutil.copyfileobj(output, sys.stdout.buffer)
            sys.stdout.flush()
    return {'status': 'PASS' if code == 0 else 'FAIL', 'exit': code, 'output': tail}


def run_codex(project, prompt):
    env = dict(os.environ)
    env.pop('CODEX_THREAD_ID', None)
    command = ['codex', '--ask-for-approval', 'never', '--disable', 'hooks', 'exec',
               '--sandbox', 'workspace-write', '--ephemeral', '--json', '--cd', str(project), '-']
    with tempfile.TemporaryFile(mode='w+t') as output:
        try:
            result = subprocess.run(command, cwd=project, env=env, input=prompt, text=True,
                                    stdout=output, stderr=subprocess.DEVNULL, timeout=600, check=False)
            report = {'state': 'exited', 'exit': result.returncode}
        except subprocess.TimeoutExpired:
            report = {'state': 'timeout', 'exit': 124}
        except OSError:
            return {'state': 'launch-failed', 'exit': 127}
        output.seek(0)
        for line in output:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get('type') == 'turn.completed' and isinstance(event.get('usage'), dict):
                report['usage'] = event['usage']
            if event.get('type') == 'item.completed' and event.get('item', {}).get('type') == 'agent_message':
                message = event['item'].get('text', '')
                if isinstance(message, str):
                    report['message'] = message[-1200:]
    return report


def main():
    request = json.load(sys.stdin)
    project = Path.cwd()
    if request['operation'] == 'check':
        result = run_check(request['test'], project, request.get('evidence'), request.get('context'))
    elif request['operation'] == 'repair':
        result = run_codex(project, request['prompt'])
    else:
        raise ValueError('Unknown contract operation')
    print(json.dumps({'request': request['request'], 'result': result}), flush=True)


if __name__ == '__main__':
    main()
