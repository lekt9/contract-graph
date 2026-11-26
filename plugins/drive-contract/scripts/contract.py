#!/usr/bin/env python3
"""Run the original contract CLI with an explicit project ledger."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

from drive_session import Run, RUNTIME, SATISFIED, core, latest, node, rows
import regressions


def run_archive(args, ledger, *, codex):
    script = RUNTIME / 'historical/contract'
    if not script.is_file():
        raise ValueError(f'archived CLI is missing at {script}')

    global_paths = [Path.home() / '.contracts', Path.home() / '.claude/hooks']
    profile = '(version 1) (allow default)' + ''.join(
        f' (deny file-read* file-write* (subpath {json.dumps(str(path))}))'
        for path in global_paths
    )
    environment = dict(os.environ)
    environment.pop('CONTRACT_REMOTE', None)
    environment.pop('CONTRACT_CALLER_CHAIN', None)
    environment.update(
        CONTRACTS_STORE=str(ledger), CONTRACT_SELF_TEST='1', CONTRACT_QUIET_CONTEXT='1',
        CONTRACT_DECLARE_NO_AUTO_ITERATE='1', CONTRACT_AGENT='drive-contract',
        PYTHONDONTWRITEBYTECODE='1',
    )
    command = ['/bin/bash', str(script), *args]
    with TemporaryDirectory(prefix='witness-', dir=ledger.parent) as scratch:
        environment['DRIVE_CONTRACT_ACTION_OUT'] = str(Path(scratch) / 'output')
        if codex:
            # A Codex command already inherits the host sandbox on macOS.
            # An empty archive home keeps legacy hooks and ledgers out of scope.
            environment['DRIVE_CONTRACT_WITNESS_HOME'] = str(Path.home())
            environment['HOME'] = scratch
        else:
            sandbox = '/usr/bin/sandbox-exec'
            if not Path(sandbox).is_file():
                raise ValueError('The Claude wrapper requires macOS sandbox-exec')
            command = [sandbox, '-p', profile, *command]
        return subprocess.run(
            command, env=environment, stdin=subprocess.DEVNULL, check=False,
        ).returncode


def drive_control(run, args):
    with run.lock():
        state = run.load()
        if args.verb == 'arm':
            contract = node(args.id)
            if contract['parent_id'] or contract['status'] in SATISFIED | {'rejected'}:
                raise ValueError('Arm an open top-level contract')
            if state.get('root') and state['root'] != args.id:
                raise ValueError(f"Disarm {state['root']} before arming another contract")
            run.save({'root': args.id, 'cursor': len(rows(run.ledger))})
            print(f'Contract drive armed for {args.id}. Ledger: {run.ledger}')
        else:
            if state.get('root'):
                run.state_file.unlink()
            if regressions.definitions(run.project):
                run.save({'disarmed': True}, run.regression_file)
            print('Contract drive disarmed')


def run_command(run, args):
    if args.verb in {'arm', 'disarm'}:
        drive_control(run, args)
        return 0
    with run.lock():
        return run_locked(run, args)


def run_locked(run, args):
    if getattr(args, 'id', None):
        node(args.id)
    if args.verb == 'wrap':
        return wrap_contracts(run, args)
    if args.verb == 'resolve':
        return resolve_wrap(run, args.id)
    if args.verb == 'hold':
        for blocker in args.blocked_by:
            node(blocker)
        if args.id in args.blocked_by:
            raise ValueError('A contract cannot block itself')
        core.record_event('judged', args.id, verdict='HOLD',
                          blocked_by=args.blocked_by, reason=args.reason)
        print(f'{args.id} held for {", ".join(args.blocked_by)}')
        return 0
    if args.verb == 'corroborate':
        node(args.other)
        if args.id == args.other:
            raise ValueError('A corroboration needs two different contracts')
        core.corroborate(args.id, args.other)
        print(f'{args.id} corroborates {args.other}')
        return 0
    if args.verb == 'declare' and args.test is not None:
        with regressions.mutation_lock(run.project):
            return archive_command(run, args)
    return archive_command(run, args)


def wrap_contracts(run, args):
    if not args.claim.strip() or not (args.all_standing or args.standing or args.ref):
        raise ValueError('Give wrap a claim and select standing contracts or session references')
    names = tuple(dict.fromkeys(args.standing or ()))
    if args.all_standing or names:
        active = regressions.load(run.project)
        regressions.order(active)
        if args.all_standing:
            names = tuple(active)
        if not names:
            raise ValueError('No active standing contracts to wrap')
        regressions.order(active, names)

    references = tuple(dict.fromkeys(args.ref))
    for reference in references:
        node(reference)

    root = core.declare(args.claim, 'sequence', intent='Verify the caller-selected contract evidence')
    children = []
    if names:
        action = shlex.join([sys.executable, str(Path(__file__).resolve()),
                             '--project', str(run.project), 'check', *names])
        children.append(core.declare('Fresh standing checks for ' + ', '.join(names), action, parent_id=root))
    for reference in references:
        children.append(core.declare(f'Require satisfied session evidence {reference}',
                                     f'contract:{reference}', parent_id=root))
    core.record_event('wrapped', root, children=children)
    print(f'Wrap root: {root}', flush=True)
    result = resolve_wrap(run, root)
    if result:
        print(f'Wrap remains open. Resume with: {run.command("resolve", root)}')
    return result


def resolve_wrap(run, root):
    wrapper = latest(rows(run.ledger), 'wrapped').get(root)
    parent = node(root)
    if wrapper is None or parent['children'] != wrapper['children']:
        raise ValueError(f'{root} is not an intact wrap')
    if parent['status'] in SATISFIED:
        print(f'Wrap satisfied: {root}')
        return 0

    # Re-run every witness before closing the parent, including after a failed attempt.
    for child in wrapper['children']:
        result = archive_command(run, argparse.Namespace(verb='iterate', id=child))
        if result:
            return result
    for cid in (*wrapper['children'], root):
        if cid == root:
            result = archive_command(run, argparse.Namespace(verb='iterate', id=root))
            if result:
                return result
        result = archive_command(run, argparse.Namespace(
            verb='mark', id=cid, proof=f'Explicit wrap {root} verified. See {run.ledger}.',
            scope_note='Checked the selected standing tests and satisfied session references',
        ))
        if result:
            return result
    print(f'Wrap satisfied: {root}', flush=True)
    return 0


def project_command(project, args, session):
    if args.verb == 'remove':
        with regressions.mutation_lock(project):
            regressions.remove(project, args.name)
        return 0
    registry = regressions.load_registry(project)
    replaced_by = regressions.replacements(registry)
    contracts = regressions.active_contracts(registry, replaced_by)
    for name in args.names:
        if name in replaced_by:
            raise ValueError(f'{name} was superseded by {replaced_by[name]}')
    all_contracts = regressions.order(contracts)
    selected = regressions.order(contracts, args.names) if args.names else all_contracts
    if args.verb == 'graph':
        for contract in selected:
            dependencies = ', '.join(contract.requires) or '(none)'
            evidence = ', '.join(contract.uses_evidence_from)
            events = ', '.join(contract.on)
            supersedes = ', '.join(contract.supersedes)
            print(f'{contract.name} <- {dependencies}'
                  + (f' [evidence: {evidence}]' if evidence else '')
                  + (f' [events: {events}]' if events else '')
                  + (f' [supersedes: {supersedes}]' if supersedes else ''))
        return 0
    from check_plan import make_plan, print_plan
    if args.affected and args.names:
        raise ValueError('--affected considers the entire graph. Omit contract names.')
    try:
        history = regressions.read_check_history(project) if args.affected else {}
    except (OSError, ValueError) as error:
        print(f'Check history unavailable: {error}', file=sys.stderr)
        history = {}
    plan = make_plan(project, selected, history, affected=args.affected)
    if args.plan:
        print_plan(plan, history)
        return 0
    results = regressions.check(project, plan, affected=args.affected, whole_workspace=not args.names)
    if session and not args.names:
        run = Run(project, session, codex=args.codex)
        with run.lock():
            state = run.load(run.regression_file)
            state['results'] = results
            run.save(state, run.regression_file)
    return int(any(status != 'PASS' for status in results.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=Path.cwd(), help='agent startup directory')
    parser.add_argument('--session', help='agent session UUID')
    parser.add_argument('--codex', action='store_true', help='use the Codex session and sandbox')
    commands = parser.add_subparsers(dest='verb', required=True)
    declare = commands.add_parser('declare')
    declare.add_argument('claim')
    declare.add_argument('--name', help='stable name for a standing test')
    declare.add_argument('--requires', action='append', default=[], help='another standing contract name')
    declare.add_argument('--uses-evidence-from', action='append', default=[],
                         help='prerequisite whose evidence this contract consumes')
    declare.add_argument('--input', action='append', default=[], help='project-relative file or glob')
    declare.add_argument('--cache', action='store_true', help='allow reuse for deterministic checks')
    declare.add_argument('--on', action='append', default=[], help='event topic that rechecks this contract')
    declare.add_argument('--scope', default='', help='stable scope for the guarantee')
    declare.add_argument('--match-phrase', action='append', default=[], help='alternate phrasing for semantic lookup')
    declare.add_argument('--source', action='append', default=[], help='prompt or issue reference')
    declare.add_argument('--supersedes', action='append', default=[], help='standing contract this explicitly replaces')
    declare.add_argument('--repair-path', action='append', default=[], help='file or glob an isolated repair may change')
    witness = declare.add_mutually_exclusive_group(required=True)
    witness.add_argument('--action', help='sequence or contract:<session-id> composition')
    witness.add_argument('--test', nargs=argparse.REMAINDER,
                         help='test command and arguments, after all declaration flags')
    declare.add_argument('--parent')
    intent = declare.add_mutually_exclusive_group()
    intent.add_argument('--intent')
    intent.add_argument('--intent-skip')
    declare.add_argument('--inhibits', action='append', default=[])
    commands.add_parser('arm').add_argument('id')
    commands.add_parser('disarm')
    hold = commands.add_parser('hold')
    hold.add_argument('id')
    hold.add_argument('--blocked-by', action='append', required=True)
    hold.add_argument('--reason', required=True)
    corroborate = commands.add_parser('corroborate')
    corroborate.add_argument('id')
    corroborate.add_argument('other')
    commands.add_parser('iterate').add_argument('id')
    mark = commands.add_parser('mark')
    mark.add_argument('id')
    mark.add_argument('--proof', required=True)
    mark.add_argument('--scope-note', help='explain the scope of an archived global layer gate')
    commands.add_parser('status').add_argument('id')
    wrap = commands.add_parser('wrap', help='create and verify a sequence from explicitly selected contracts')
    wrap.add_argument('claim')
    selections = wrap.add_mutually_exclusive_group()
    selections.add_argument('--standing', action='append', metavar='NAME', help='run this standing check and its prerequisites')
    selections.add_argument('--all-standing', action='store_true', help='select all current active standing contracts')
    wrap.add_argument('--ref', action='append', default=[], metavar='ID', help='require satisfied evidence from this session')
    commands.add_parser('resolve', help='rerun and close an open wrap').add_argument('id')
    check = commands.add_parser('check')
    check.add_argument('--affected', action='store_true', help='reuse current passing evidence where possible')
    check.add_argument('--plan', action='store_true', help='explain decisions without running tests')
    check.add_argument('names', nargs='*')
    commands.add_parser('graph').add_argument('names', nargs='*')
    commands.add_parser('remove').add_argument('name')
    match = commands.add_parser('match', help='rank related active contracts for review')
    match.add_argument('claim')
    match.add_argument('--scope', help='only search this exact scope')
    match.add_argument('--model', help='embedding model and revision used for caching')
    match.add_argument('--limit', type=int, default=5)
    match.add_argument('--embed', nargs=argparse.REMAINDER,
                       help='adapter argv, last; reads a JSON string array and returns vectors')
    view = commands.add_parser('view', help='open the live contract graph and task list')
    view.add_argument('--open', action='store_true', help='open the viewer in your browser')
    event = commands.add_parser('event', help='recheck contracts subscribed to an event')
    event.add_argument('topic')
    event.add_argument('--id', help='upstream delivery identifier for deduplication')
    event.add_argument('--repair', action='store_true', help='start Codex on a new failure')
    watch = commands.add_parser('watch', help='recheck contracts when their declared inputs change')
    watch.add_argument('--interval', type=float, default=1.0, help='poll interval in seconds')
    watch.add_argument('--repair', action='store_true', help='start Codex on a new failure')
    daemon = commands.add_parser('daemon', help='process durable deliveries through contract workers')
    daemon.add_argument('--once', action='store_true', help='drain pending deliveries and exit')
    daemon.add_argument('--repair', action='store_true', help='allow scoped Codex repairs in detached worktrees')
    daemon.add_argument('--interval', type=float, default=1.0, help='queue and Git polling interval in seconds')
    enqueue = commands.add_parser('enqueue', help='queue a named delivery for the daemon')
    enqueue.add_argument('topic')
    enqueue.add_argument('--id', required=True, help='stable delivery identifier')
    commands.add_parser('daemon-status', help='show persisted daemon deliveries as JSON')
    improve = commands.add_parser('improve', help='build or repair a committed app milestone and verify its patch')
    improve.add_argument('topic')
    improve.add_argument('--id', required=True, help='stable improvement delivery identifier')
    observe = commands.add_parser('observe', help='check an environment and queue repair after confirmed failure')
    observe.add_argument('journey')
    observe.add_argument('--id', required=True, help='stable observation identifier')
    recover = commands.add_parser('verify-recovery', help='require a passing journey on the expected deployment')
    recover.add_argument('journey')
    recover.add_argument('--revision', required=True, help='full Git revision expected in the environment')
    recover.add_argument('--id', required=True, help='stable observation identifier')
    commands.add_parser('journey-status', help='show incident and recovery history').add_argument('journey')
    from pr_lifecycle import add_commands, run as run_pr
    add_commands(commands.add_parser('pr', help='sponsor and reconcile a batch of GitHub pull requests'))
    args = parser.parse_args()
    session = args.session or (os.environ.get('CODEX_THREAD_ID') if args.codex else None)
    try:
        if args.verb == 'pr':
            return run_pr(args.project.resolve(strict=True), args)
        if args.verb in {'observe', 'verify-recovery', 'journey-status'}:
            import feedback
            project = args.project.resolve(strict=True)
            if args.verb == 'journey-status':
                print(json.dumps(feedback.status(project, args.journey), indent=2))
                return 0
            answer, code = feedback.process(project, args.journey, args.id, getattr(args, 'revision', None))
            print(json.dumps(answer))
            return code
        if args.verb in {'daemon', 'enqueue', 'daemon-status', 'improve'}:
            from daemon import enqueue_event, improve, serve_daemon, status
            project = args.project.resolve(strict=True)
            if args.verb == 'enqueue':
                print(json.dumps(enqueue_event(project, args.topic, args.id)))
                return 0
            if args.verb == 'daemon-status':
                print(json.dumps(status(project), indent=2))
                return 0
            if args.verb == 'improve':
                receipt = improve(project, args.topic, args.id)
                print(json.dumps(receipt))
                return receipt['exit']
            return serve_daemon(project, args)
        if args.verb in {'event', 'watch'}:
            from monitor import run_event, watch_files
            project = args.project.resolve(strict=True)
            if args.verb == 'event':
                return run_event(project, args.topic, delivery=args.id, repair=args.repair)
            return watch_files(project, interval=args.interval, repair=args.repair)
        if args.verb == 'view':
            from viewer import serve
            return serve(args.project.resolve(strict=True), session=session, open_browser=args.open)
        if args.verb == 'match':
            from semantic_intake import DEFAULT_MODEL, default_adapter, match
            if args.embed is not None and not args.model:
                raise ValueError('Use --model <model-and-revision> with a custom --embed command')
            adapter = args.embed if args.embed is not None else default_adapter()
            model = args.model or DEFAULT_MODEL
            results = match(args.project.resolve(strict=True), args.claim, args.scope, model, adapter, args.limit)
            print(json.dumps(results, indent=2))
            return 0
        if args.verb in {'check', 'graph', 'remove'}:
            return project_command(args.project.resolve(strict=True), args, session)
        if not session:
            parser.error('provide --session or run --codex inside a Codex thread')
        run = Run(args.project, session, codex=args.codex)
        os.chdir(run.project)
        return run_command(run, args)
    except (OSError, ValueError) as error:
        print(f'Input or runtime error: {error}', file=sys.stderr)
        return 2


def archive_command(run, args):
    ledger = run.ledger
    before = rows(ledger)
    if args.verb == 'declare':
        if args.test is not None:
            if not args.name:
                raise ValueError('Give the standing regression a stable --name before --test')
            declaration = regressions.validate_declaration(run.project, args.name, {
                'claim': args.claim, 'test': args.test, 'requires': args.requires,
                'uses_evidence_from': args.uses_evidence_from, 'inputs': args.input,
                'cache': args.cache, 'on': args.on, 'scope': args.scope,
                'sources': args.source, 'supersedes': args.supersedes, 'match_phrases': args.match_phrase,
                'repair_paths': args.repair_path,
            })
            action = standing_action(run, args.name)
        else:
            action = args.action
            if action != 'sequence' and not action.startswith('contract:'):
                raise ValueError('Use --name and --test to declare a unit or behavioral regression')
            if (args.name or args.requires or args.uses_evidence_from or args.input or args.cache
                    or args.on or args.scope or args.source or args.supersedes or args.match_phrase or args.repair_path):
                raise ValueError('Standing test declaration flags require --test')
        command = ['declare', args.claim, '--action', action, '--no-drive']
        if args.parent:
            node(args.parent)
            command += ['--parent', args.parent]
        for target in args.inhibits:
            node(target)
            command += ['--inhibits', target]
        if args.intent is not None:
            command += ['--intent', args.intent]
        if args.intent_skip is not None:
            command += ['--intent-skip', args.intent_skip]
        if action.startswith('contract:'):
            node(action.split(':', 1)[1])
        expected_event = 'declared'
    elif args.verb == 'iterate':
        name = validate_registered_witness(run, args.id)
        if name:
            action = standing_action(run, name)
            if node(args.id)['action'] != action:
                core.revise(args.id, action, reason='Use the current Drive Contract installation')
        command = ['iterate', args.id, '--no-cache']
        expected_event = 'iterated'
    elif args.verb == 'mark':
        validate_registered_witness(run, args.id)
        if node(args.id)['status'] in SATISFIED:
            print(f'{args.id} is already satisfied')
            return 0
        hold = latest(before, 'judged').get(args.id, {})
        blocked_by = [cid for cid in hold.get('blocked_by', [])
                      if node(cid)['status'] not in SATISFIED]
        if blocked_by:
            raise ValueError(f"{args.id} is still held for {', '.join(blocked_by)}")
        last_check = latest(before, 'iterated').get(args.id)
        if last_check is None or last_check.get('action_exit') != 0:
            print('FAIL: run the check and obtain a passing result before marking.', file=sys.stderr)
            return 1
        proof = args.proof.strip()
        if not proof:
            raise ValueError('Give the evidence for the judgment in --proof')
        if args.scope_note:
            proof += f' | Archived global layer scope: {args.scope_note}'
        command = ['_mark', args.id, 'satisfied', '--proof', proof]
        if args.scope_note:
            command.append('--no-layer-guard')
        expected_event = 'satisfied'
    else:
        return run_archive(['status', args.id], ledger, codex=run.codex)

    result = run_archive(command, ledger, codex=run.codex)
    if result:
        return result
    evidence = next((row for row in reversed(rows(ledger)[len(before):])
                     if row.get('event') == expected_event
                     and (args.verb == 'declare' or row.get('id') == args.id)), None)
    if evidence is None:
        print(f'Expected a new {expected_event} event in {ledger}', file=sys.stderr)
        return 2
    if args.verb == 'declare' and args.test is not None:
        regressions.register(run.project, declaration)
    if args.verb == 'iterate' and evidence.get('action_exit') != 0:
        return 1
    return 0


def validate_registered_witness(run, cid):
    name = regressions.witness_name(node(cid)['action'])
    if name and name not in regressions.load(run.project):
        raise ValueError(f'{name} is no longer an active standing contract')
    return name


def standing_action(run, name):
    return regressions.archive_action(name, [
        sys.executable, str(Path(__file__).resolve()), '--project', str(run.project), 'check', name,
    ])


if __name__ == '__main__':
    sys.exit(main())
