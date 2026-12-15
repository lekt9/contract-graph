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
import skills_index
import witness_plan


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
            if regressions.declaration_files(run.project):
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
            policy = 'command' if isinstance(contract.repair, tuple) else contract.repair
            gate = dict(contract.qualified).get('by') if contract.qualified else 'unproven'
            supersedes = ', '.join(contract.supersedes)
            print(f'{contract.name} <- {dependencies}'
                  + (f' [evidence: {evidence}]' if evidence else '')
                  + (f' [events: {events}]' if events else '')
                  + (f' [repair: {policy}]' if policy else '')
                  + (f' [supersedes: {supersedes}]' if supersedes else '')
                  + f' [gate: {gate}]')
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
    run = Run(project, session, codex=args.codex) if session else None
    if run and run.codex:
        from stop_receipts import begin_check
        checked = begin_check(run, contracts, selected)
    results = regressions.check(project, plan, affected=args.affected, whole_workspace=not args.names)
    if run:
        with run.lock():
            state = run.load(run.regression_file)
            if run.codex and checked:
                state.setdefault('checked', {}).update(checked)
            # A check of named contracts (what the Stop hook asks a session for) adds its results to the session's.
            state['results'] = {**state.get('results', {}), **results} if args.names else results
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
    verifier = declare.add_mutually_exclusive_group()
    verifier.add_argument('--verifier-input', action='append', dest='verifier_inputs',
                          help='project-relative verifier file or glob protected during repair')
    verifier.add_argument('--inline-verifier', action='store_const', const=[], dest='verifier_inputs',
                          help='the test command contains the entire verifier')
    declare.add_argument('--cache', action='store_true', help='allow reuse for deterministic checks')
    declare.add_argument('--on', action='append', default=[], help='event topic that rechecks this contract')
    declare.add_argument('--role', choices=witness_plan.WITNESS_ROLES,
                         help='witness role this standing test plays against its parent contract')
    declare.add_argument('--against', help='original contract name or ID this standing test witnesses')
    declare.add_argument('--kind', choices=witness_plan.CONTRACT_KINDS,
                         help='domain kind for a sequence root (research, action, monitor, workflow, build, custom)')
    declare.add_argument('--surface', action='append', choices=witness_plan.CONTRACT_SURFACES, default=[],
                         help='surface touched by a sequence root (repeatable)')
    gate = declare.add_mutually_exclusive_group()
    gate.add_argument('--control', metavar='COMMAND',
                      help='shell command that breaks a scratch copy of the project, so the test is seen to fail')
    gate.add_argument('--unqualified', metavar='REASON',
                      help='register a test no control can make fail now, with the reason kept in its definition')
    declare.add_argument('--enforce-witnesses', action='store_true',
                         help='require all generated witness roles to be satisfied before marking a sequence root')
    policy = declare.add_mutually_exclusive_group()
    policy.add_argument('--repair-command', metavar='COMMAND', help='quoted command to try before Codex')
    policy.add_argument('--recall-repair', action='store_const', const='recall', dest='repair_policy',
                        help='reuse a verified patch for the exact same failing snapshot')
    policy.add_argument('--review-only', action='store_const', const='review', dest='repair_policy',
                        help='request user review when this check fails')
    declare.add_argument('--skill', action='append', default=[], dest='skills',
                         help='installed skill bound to this gate, pinned by the hash of its SKILL.md (repeatable)')
    declare.add_argument('--score-threshold', type=float,
                         help='the test prints DRIVE_CONTRACT_SCORE=<number>; it passes only at or past this')
    declare.add_argument('--score-lower-is-better', action='store_true',
                         help='pass only when the score stays under the threshold')
    declare.add_argument('--min-agreement', type=float,
                         help='share of calibration cases a judge must agree with (default 0.8)')
    declare.add_argument('--calibration', metavar='JSONL',
                         help='known-good and known-bad cases the scored test must judge right before it counts')
    declare.add_argument('--output', action='append', default=[], dest='outputs',
                         help='project-relative file the test writes, hashed and handed to dependents (repeatable)')
    declare.add_argument('--scope', default='', help='stable scope for the guarantee')
    declare.add_argument('--source', action='append', default=[], help='prompt or issue reference')
    declare.add_argument('--supersedes', action='append', default=[], help='standing contract this explicitly replaces')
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
    mark.add_argument('--witness-note', help='explain why a generated witness role was waived for a sequence root')
    commands.add_parser('status').add_argument('id')
    plan_cmd = commands.add_parser('plan', help='generate domain-appropriate witness contracts against an original contract claim')
    plan_cmd.add_argument('claim', help='original contract claim (build or non-build)')
    plan_cmd.add_argument('--name', help='optional base slug for suggested witness names')
    plan_cmd.add_argument('--kind', choices=witness_plan.CONTRACT_KINDS, help='override inferred contract kind')
    plan_cmd.add_argument('--surface', action='append', choices=witness_plan.CONTRACT_SURFACES, default=[],
                          help='override inferred surfaces (repeatable)')
    plan_cmd.add_argument('--json', action='store_true', dest='as_json', help='print JSON output')
    check = commands.add_parser('check')
    check.add_argument('--affected', action='store_true', help='reuse current passing evidence where possible')
    check.add_argument('--plan', action='store_true', help='explain decisions without running tests')
    check.add_argument('names', nargs='*')
    commands.add_parser('graph').add_argument('names', nargs='*')
    commands.add_parser('remove').add_argument('name')
    commands.add_parser('pin-skills', help="take a bound skill's current text on purpose").add_argument('name')
    match = commands.add_parser('match', help='rank related active contracts for review')
    match.add_argument('claim')
    match.add_argument('--scope', help='only search this exact scope')
    match.add_argument('--model', help='embedding model and revision used for caching')
    match.add_argument('--limit', type=int, default=5)
    match.add_argument('--embed', nargs=argparse.REMAINDER,
                       help='adapter argv, last; reads a JSON string array and returns vectors')
    view = commands.add_parser('view', help='open workflow runs, the contract graph and the task list')
    view.add_argument('--open', action='store_true', help='open the viewer in your browser')
    view.add_argument('--tab', choices=('runs', 'map', 'list'), default='map', help='view to open first')
    event = commands.add_parser('event', help='recheck contracts subscribed to an event')
    event.add_argument('topic')
    event.add_argument('--id', help='upstream delivery identifier for deduplication')
    event.add_argument('--repair', action='store_true', help='propose an isolated, independently verified repair')
    watch = commands.add_parser('watch', help='recheck contracts when their declared inputs change')
    watch.add_argument('--interval', type=float, default=1.0, help='poll interval in seconds')
    watch.add_argument('--repair', action='store_true', help='propose an isolated, independently verified repair')
    watch.add_argument('--settle', type=float, default=0.0,
                       help='check once the inputs have stayed unchanged this many seconds')
    tick = commands.add_parser('tick', help='deliver contract.tick once per window, for contracts on outside state')
    tick.add_argument('--every', type=float, default=600.0, help='window length in seconds (at least 60)')
    tick.add_argument('--repair', action='store_true', help='propose an isolated, independently verified repair')
    service = commands.add_parser('service', help="keep this project's monitor running under launchd")
    service.add_argument('action', choices=('install', 'status', 'remove'))
    service.add_argument('--settle', type=float, default=30.0, help='watcher settle time in seconds')
    service.add_argument('--tick-every', type=float, default=600.0,
                         help='seconds between contract.tick deliveries (0 for no timer)')
    service.add_argument('--repair', action='store_true', help='let the jobs start unattended repairs')
    service.add_argument('--dry-run', action='store_true', help='print the launch agents without loading them')
    skills_cmd = commands.add_parser('skills', help='discover installed skills relevant to a claim, contract ID, or project')
    skills_cmd.add_argument('target', nargs='?', help='claim text, contract ID, or standing contract name')
    skills_cmd.add_argument('--all', action='store_true', help='match skills for every standing contract')
    skills_cmd.add_argument('--limit', type=int, default=5, help='maximum skills to show')
    skills_cmd.add_argument('--json', action='store_true', dest='as_json', help='print JSON output')
    args = parser.parse_args()
    session = args.session or (os.environ.get('CODEX_THREAD_ID') if args.codex else None)
    try:
        if args.verb == 'plan':
            derived = witness_plan.derive_witness_plan(
                args.claim,
                base_name=args.name,
                kind=args.kind,
                surfaces=args.surface or None,
            )
            if args.as_json:
                print(json.dumps(derived, indent=2))
            else:
                print(witness_plan.format_witness_plan(derived, enforced=True))
            return 0
        if args.verb == 'skills':
            return skills_command(args.project.resolve(strict=True), args, session)
        if args.verb in {'event', 'watch', 'tick'}:
            from monitor import run_event, tick, watch_files
            project = args.project.resolve(strict=True)
            if args.verb == 'event':
                return run_event(project, args.topic, delivery=args.id, repair=args.repair)
            if args.verb == 'tick':
                return tick(project, every=args.every, repair=args.repair)
            return watch_files(project, interval=args.interval, repair=args.repair, settle=args.settle)
        if args.verb == 'service':
            import service as launch_agents
            project = args.project.resolve(strict=True)
            if args.action == 'install':
                return launch_agents.install(project, settle=args.settle, tick_every=args.tick_every,
                                             repair=args.repair, dry_run=args.dry_run)
            return launch_agents.status(project) if args.action == 'status' else launch_agents.remove(project)
        if args.verb == 'view':
            from viewer import serve
            return serve(args.project.resolve(strict=True), session=session, open_browser=args.open, tab=args.tab)
        if args.verb == 'match':
            from semantic_intake import DEFAULT_MODEL, default_adapter, match
            if args.embed is not None and not args.model:
                raise ValueError('Use --model <model-and-revision> with a custom --embed command')
            adapter = args.embed if args.embed is not None else default_adapter()
            model = args.model or DEFAULT_MODEL
            results = match(args.project.resolve(strict=True), args.claim, args.scope, model, adapter, args.limit)
            print(json.dumps(results, indent=2))
            return 0
        if args.verb == 'pin-skills':
            return pin_skills(args.project.resolve(strict=True), args.name)
        if args.verb in {'check', 'graph', 'remove'}:
            return project_command(args.project.resolve(strict=True), args, session)
        if not session:
            parser.error('provide --session or run --codex inside a Codex thread')
        run = Run(args.project, session, codex=args.codex)
        os.chdir(run.project)
        return run_command(run, args)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as error:
        print(f'Input or runtime error: {error}', file=sys.stderr)
        return 2


def witness_plans_file(run):
    return run.ledger.with_suffix('.witnesses.json')


def load_witness_plans(run):
    path = witness_plans_file(run)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_witness_plans(run, data):
    path = witness_plans_file(run)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + '\n')


def satisfied_children_of(run, root_id, ledger_rows):
    """Collect satisfied child witness metadata attached to `root_id`."""
    child_ids = []
    declared_by_id = {}
    for row in ledger_rows:
        if row.get('event') == 'declared':
            declared_by_id[row.get('id')] = row
            if row.get('parent_id') == root_id:
                child_ids.append(row.get('id'))
        elif row.get('event') == 'child_added' and row.get('id') == root_id:
            cid = row.get('child_id')
            if cid and cid not in child_ids:
                child_ids.append(cid)
    children = []
    for cid in dict.fromkeys(child_ids):
        try:
            current = node(cid)
        except ValueError:
            continue
        if current.get('status') not in SATISFIED:
            continue
        witness_name = regressions.witness_name(current.get('action', ''))
        role = None
        test_cmd = None
        if witness_name:
            try:
                loaded = regressions.read_contract(run.project, regressions.definition_path(run.project, witness_name))
                role = loaded.role or None
                test_cmd = list(loaded.test)
            except (OSError, ValueError):
                pass
        children.append({
            'id': cid,
            'name': witness_name,
            'claim': current.get('plan') or declared_by_id.get(cid, {}).get('plan', ''),
            'role': role,
            'test': test_cmd,
        })
    return children


def archive_command(run, args):
    ledger = run.ledger
    before = rows(ledger)
    if args.verb == 'declare':
        repair = (shlex.split(args.repair_command)
                  if args.repair_command is not None else args.repair_policy)
        if args.test is not None:
            if not args.name:
                raise ValueError('Give the standing regression a stable --name before --test')
            if args.kind or args.surface or args.enforce_witnesses:
                raise ValueError('--kind, --surface, and --enforce-witnesses apply to --action sequence roots')
            definition = {
                'claim': args.claim, 'test': args.test, 'requires': args.requires,
                'uses_evidence_from': args.uses_evidence_from, 'inputs': args.input,
                'cache': args.cache, 'on': args.on, 'repair': repair, 'scope': args.scope,
                'sources': args.source, 'supersedes': args.supersedes,
                **({'role': args.role} if args.role else {}),
                **({'against': args.against or args.parent} if (args.against or args.parent) else {}),
            }
            if args.verifier_inputs is not None:
                definition['verifier_inputs'] = args.verifier_inputs
            definition.update(gate_definition(run.project, args))
            declaration = regressions.validate_declaration(run.project, args.name, definition)
            from dataclasses import replace
            from gates import qualify
            qualified = qualify(run.project, declaration, control=args.control, unqualified=args.unqualified)
            declaration = replace(declaration, qualified=tuple(sorted(qualified.items())))
            print(f'gate: {qualified["by"]}' + (f' (exit {qualified["exit"]})' if 'exit' in qualified else ''))
            action = standing_action(run, args.name)
        else:
            action = args.action
            if action != 'sequence' and not action.startswith('contract:'):
                raise ValueError('Use --name and --test to declare a unit or behavioral regression')
            if (args.name or args.requires or args.uses_evidence_from or args.input or args.cache or args.on
                    or args.verifier_inputs is not None or repair is not None or args.role or args.against
                    or args.control or args.unqualified is not None
                    or args.scope or args.source or args.supersedes or gate_flags(args)):
                raise ValueError('Standing test declaration flags require --test')
            if action != 'sequence' and (args.kind or args.surface or args.enforce_witnesses):
                raise ValueError('--kind, --surface, and --enforce-witnesses require --action sequence')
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
        standing = validate_registered_witness(run, args.id)
        current_node = node(args.id)
        if current_node['status'] in SATISFIED:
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
        # Check generated witness coverage against sequence roots
        if current_node.get('action') == 'sequence':
            plans = load_witness_plans(run)
            entry = plans.get(args.id)
            if entry and isinstance(entry.get('plan'), dict):
                children = satisfied_children_of(run, args.id, before)
                coverage = witness_plan.check_witness_coverage(entry['plan'], children)
                if not coverage['ok']:
                    if entry.get('enforced') and not args.witness_note:
                        print(f'FAIL: {coverage["summary"]}', file=sys.stderr)
                        for w in entry['plan'].get('witnesses', []):
                            if w['role'] in coverage['missing_roles']:
                                print(f'  missing [{w["role"]}] -> {w["declare_hint"]}', file=sys.stderr)
                        print('Declare and satisfy the missing witness contract(s), or pass --witness-note "<reason>".', file=sys.stderr)
                        return 1
                    if not args.witness_note:
                        print(f'NOTE: witness coverage advisory for {args.id}: {coverage["summary"]}', file=sys.stderr)
        proof = args.proof.strip()
        if not proof:
            raise ValueError('Give the evidence for the judgment in --proof')
        if standing:
            from gates import quoted
            refusal = quoted(run.project, standing, proof, last_check.get('ts'))
            if refusal:
                print(f'FAIL: {refusal}', file=sys.stderr)
                return 1
        if args.scope_note:
            proof += f' | Archived global layer scope: {args.scope_note}'
        if args.witness_note:
            proof += f' | Witness scope: {args.witness_note}'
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
    if args.verb == 'declare' and args.test is None and args.action == 'sequence':
        root_id = evidence.get('id')
        derived = witness_plan.derive_witness_plan(
            args.claim,
            kind=args.kind,
            surfaces=args.surface or None,
            root_id=root_id,
        )
        enforced = bool(args.enforce_witnesses or args.kind or args.surface)
        plans = load_witness_plans(run)
        plans[root_id] = {'plan': derived, 'enforced': enforced}
        save_witness_plans(run, plans)
        print(witness_plan.format_witness_plan(derived, enforced=enforced))
    if args.verb == 'declare':
        matches = skills_index.match_skills(
            ' '.join(part for part in [args.claim, args.name or '', args.intent or ''] if part),
            project=run.project,
            inputs=args.input,
            topics=args.on,
            limit=4,
        )
        block = skills_index.format_skill_block(matches)
        if block:
            print(block)
    if args.verb == 'iterate' and evidence.get('action_exit') != 0:
        contract = node(args.id)
        witness = regressions.witness_name(contract['action'])
        inputs, topics = [], []
        if witness:
            try:
                loaded = regressions.read_contract(run.project, regressions.definition_path(run.project, witness))
                inputs, topics = list(loaded.inputs), list(loaded.on)
            except (OSError, ValueError):
                pass
        matches = skills_index.match_skills(
            contract.get('plan', ''),
            project=run.project,
            inputs=inputs,
            topics=topics,
            limit=4,
        )
        block = skills_index.format_skill_block(matches, heading='=== RELEVANT SKILLS FOR REPAIR ===')
        if block:
            print(block)
        return 1
    return 0


def skills_command(project, args, session):
    if args.all:
        contracts = regressions.order(regressions.load(project))
        report = {}
        for contract in contracts:
            report[contract.name] = skills_index.match_skills(
                f'{contract.name} {contract.claim}',
                project=project,
                inputs=contract.inputs,
                topics=contract.on,
                limit=args.limit,
            )
        if args.as_json:
            print(json.dumps({'contracts': report}, indent=2))
            return 0
        for name, matches in report.items():
            print(f'[{name}]')
            print(skills_index.format_skill_block(matches) or '  (no strong skill match)')
        return 0

    if not args.target:
        raise ValueError('Provide a query, contract ID, standing contract name, or --all')

    query = args.target
    inputs: list[str] = []
    topics: list[str] = []

    # Check if target is a standing regression name
    reg_path = regressions.definition_path(project, args.target) if '/' not in args.target and ' ' not in args.target else None
    if reg_path is not None and reg_path.is_file():
        loaded = regressions.read_contract(project, reg_path)
        query = f'{loaded.name} {loaded.claim}'
        inputs, topics = list(loaded.inputs), list(loaded.on)
    elif session and len(args.target) == 8 and all(ch in '0123456789abcdef' for ch in args.target):
        run = Run(project, session, codex=args.codex)
        contract = node(args.target)
        query = contract.get('plan', args.target)

    matches = skills_index.match_skills(query, project=project, inputs=inputs, topics=topics, limit=args.limit)
    if args.as_json:
        print(json.dumps({'query': query, 'skills': matches}, indent=2))
        return 0
    block = skills_index.format_skill_block(matches)
    print(block or 'No strong matching skills found.')
    return 0


def validate_registered_witness(run, cid):
    name = regressions.witness_name(node(cid)['action'])
    if name and name not in regressions.load(run.project):
        raise ValueError(f'{name} is no longer an active standing contract')
    return name


def gate_flags(args):
    return bool(args.skills or args.score_threshold is not None or args.score_lower_is_better
                or args.min_agreement is not None or args.calibration or args.outputs)


def gate_definition(project, args):
    """The micro-harness fields of a declaration (micro.py): pinned skills, score, calibration, outputs."""
    import micro
    data = {}
    if args.skills:
        data['skills'] = micro.pin(project, args.skills)
    if args.score_threshold is not None:
        data['score'] = {'threshold': args.score_threshold}
        if args.score_lower_is_better:
            data['score']['higher_is_better'] = False
        if args.min_agreement is not None:
            data['score']['min_agreement'] = args.min_agreement
    elif args.score_lower_is_better or args.min_agreement is not None or args.calibration:
        raise ValueError('--score-lower-is-better, --min-agreement and --calibration need --score-threshold')
    if args.calibration:
        data['calibration'] = args.calibration
        micro.load_cases(project, regressions.parse_contract('calibration', {
            'claim': 'x', 'test': ['true'], 'score': data['score'], 'calibration': args.calibration}))
    if args.outputs:
        data['outputs'] = args.outputs
    return data


def pin_skills(project, name):
    """Re-pin a contract's bound skills to their current SKILL.md, after reading the change."""
    import micro
    with regressions.mutation_lock(project):
        contracts = regressions.load_registry(project)
        if name not in contracts:
            raise ValueError(f'Unknown contract {name}')
        contract = contracts[name]
        if contract.rule:
            raise ValueError(f'{name} is generated by .contracts/rules/{contract.rule}.json; pin there')
        if not contract.skills:
            raise ValueError(f'{name} binds no skills')
        path = regressions.definition_path(project, name)
        data = json.loads(path.read_text())
        before = {n: sha for n, sha in contract.skills}
        data['skills'] = micro.pin(project, list(before))
        path.write_text(json.dumps(data, indent=2) + '\n')
        for pin in data['skills']:
            state = 'unchanged' if before[pin['name']] == pin['sha256'] else f'{before[pin["name"]][:12]} -> {pin["sha256"][:12]}'
            print(f'PINNED {pin["name"]} {state}')
    return 0


def standing_action(run, name):
    return regressions.archive_action(name, [
        sys.executable, str(Path(__file__).resolve()), '--project', str(run.project), 'check', name,
    ])


if __name__ == '__main__':
    sys.exit(main())
