"""Reconcile repo-owned PR lifecycle contracts from read-only GitHub evidence."""

from datetime import datetime, timezone
import hashlib
import json
import math
import re
import subprocess
import time

from monitor import monitor_lock, read_state, write_state


REPOSITORY = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
BATCH = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
OID = re.compile(r'[0-9a-f]{40}')
TRUSTED = {'OWNER', 'MEMBER', 'COLLABORATOR'}
QUERY = '''
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      number url state isDraft baseRefName baseRefOid headRefOid reviewDecision mergeable mergeStateStatus closedAt mergedAt
      author { login }
      commits(last: 1) { nodes { commit { ...Checks } } }
      mergeCommit { ...Checks }
      reviews(last: 100) {
        pageInfo { hasPreviousPage }
        nodes { id state submittedAt url authorAssociation author { login __typename } commit { oid } }
      }
      reviewThreads(first: 100) {
        pageInfo { hasNextPage }
        nodes { id isResolved path line comments(first: 1) { nodes { url } } }
      }
    }
  }
}
fragment Checks on Commit {
  oid
  statusCheckRollup {
    contexts(first: 100) {
      pageInfo { hasNextPage }
      nodes {
        ... on CheckRun { name status conclusion detailsUrl checkSuite { workflowRun { workflow { name } } } }
        ... on StatusContext { context state targetUrl }
      }
    }
  }
}
'''


def now():
    return datetime.now(timezone.utc).isoformat()


def github(*args):
    try:
        proc = subprocess.run(['gh', 'api', *args], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f'GitHub transport unavailable ({type(error).__name__})') from error
    if proc.returncode:
        raise ValueError(f'GitHub evidence request failed (gh exit {proc.returncode})')
    result = json.loads(proc.stdout)
    if isinstance(result, dict) and result.get('errors'):
        raise ValueError('GitHub returned incomplete evidence')
    return result


def observe(repo, number):
    owner, name = repo.split('/')
    data = github('graphql', '-f', f'query={QUERY}', '-f', f'owner={owner}', '-f', f'repo={name}', '-F', f'number={number}')
    pr = (data.get('data', {}).get('repository') or {}).get('pullRequest')
    if not pr or pr.get('number') != number or not OID.fullmatch(pr.get('headRefOid', '')):
        raise ValueError('GitHub did not return the requested PR and exact head')
    return pr


def check_contract(commit, expected, required):
    if not commit or commit.get('oid') != expected or not OID.fullmatch(expected or ''):
        return {'status': 'waiting', 'revision': expected, 'reason': 'Exact commit evidence unavailable'}
    contexts = (commit.get('statusCheckRollup') or {}).get('contexts') or {}
    if contexts.get('pageInfo', {}).get('hasNextPage'):
        return {'status': 'waiting', 'revision': expected, 'reason': 'Check evidence exceeds one GitHub page'}
    evidence = {}
    for name in required:
        rows = []
        for item in contexts.get('nodes', []):
            if not item:
                continue
            workflow = (((item.get('checkSuite') or {}).get('workflowRun') or {}).get('workflow') or {}).get('name')
            label = item.get('name') or item.get('context')
            if name != label and (not workflow or name != f'{workflow}/{label}'):
                continue
            result = item.get('state') or (item.get('conclusion') if item.get('status') == 'COMPLETED' else 'PENDING')
            rows.append({'result': result, 'url': item.get('detailsUrl') or item.get('targetUrl')})
        evidence[name] = sorted(rows, key=lambda row: (row['result'] or '', row['url'] or ''))
    failures = {'FAILURE', 'ERROR', 'CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE'}
    if any(row['result'] in failures for rows in evidence.values() for row in rows):
        status = 'blocked'
    elif all(rows and all(row['result'] == 'SUCCESS' for row in rows) for rows in evidence.values()):
        status = 'pass'
    else:
        status = 'waiting'
    return {'status': status, 'revision': expected, 'checks': evidence}


def review_contract(pr, policy):
    reviews, threads = pr['reviews'], pr['reviewThreads']
    if reviews['pageInfo']['hasPreviousPage'] or threads['pageInfo']['hasNextPage']:
        return {'status': 'waiting', 'reason': 'Review evidence exceeds one GitHub page', 'findings': []}
    latest = {}
    author = ((pr.get('author') or {}).get('login') or '').casefold()
    for review in sorted(filter(None, reviews['nodes']), key=lambda row: (row.get('submittedAt') or '', row['id'])):
        identity = review.get('author') or {}
        reviewer = (identity.get('login') or '').casefold()
        if not reviewer or not author or reviewer == author or identity.get('__typename') != 'User':
            continue
        allowed = policy['reviewers']
        if (reviewer in allowed if allowed else review['authorAssociation'] in TRUSTED):
            if review['state'] in {'APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'}:
                latest[reviewer] = review
    accepted = [name for name, row in latest.items() if row['state'] == 'APPROVED'
                and (row.get('commit') or {}).get('oid') == pr['headRefOid']]
    findings = []
    for name, row in latest.items():
        if row['state'] == 'CHANGES_REQUESTED':
            findings.append({'id': row['id'], 'kind': 'changes-requested', 'reviewer': name, 'url': row['url']})
    for thread in filter(None, threads['nodes']):
        if not thread['isResolved']:
            comments = [item for item in thread['comments']['nodes'] if item]
            findings.append({'id': thread['id'], 'kind': 'unresolved-thread', 'path': thread['path'],
                             'line': thread['line'], 'url': comments[0].get('url') if comments else None})
    if findings or pr.get('reviewDecision') == 'CHANGES_REQUESTED':
        state = 'blocked'
    elif len(accepted) >= policy['approvals'] and pr.get('reviewDecision') != 'REVIEW_REQUIRED':
        state = 'pass'
    else:
        state = 'waiting'
    return {'status': state, 'revision': pr['headRefOid'], 'approved_by': sorted(accepted),
            'findings': sorted(findings, key=lambda row: row['id'])}


def reconcile(pr, policy, previous):
    number, revision = pr['number'], pr['headRefOid']
    prefix = f'pr-{number}'
    heads = pr['commits']['nodes']
    delivery = check_contract((heads[0] or {}).get('commit') if heads else None, revision, policy['delivery'])
    review = review_contract(pr, policy)
    verification = {'status': 'awaiting-merge'}
    lifecycle = pr['state']
    handoff = previous.get('handoff')
    outcome = 'awaiting-delivery-and-review'
    if pr['baseRefName'] != policy['base']:
        outcome = 'base-changed'
    elif lifecycle == 'MERGED':
        merged = pr.get('mergeCommit')
        verification = check_contract(merged, (merged or {}).get('oid'), policy['merge'])
        outcome = 'merged-verified' if verification['status'] == 'pass' else 'merged-awaiting-verification'
    elif lifecycle == 'CLOSED':
        outcome = 'closed-without-merge'
    elif lifecycle == 'OPEN' and handoff and handoff['revision'] == revision and handoff['base'] == pr['baseRefOid']:
        outcome = 'handed-off'
    elif (lifecycle == 'OPEN' and not pr['isDraft'] and delivery['status'] == review['status'] == 'pass'
          and pr['mergeable'] == 'MERGEABLE' and pr['mergeStateStatus'] == 'CLEAN'):
        outcome = 'ready-to-merge'
    findings = [{'id': f'{prefix}/finding/{row["id"]}', 'inhibits': f'{prefix}/review', 'status': 'open', **
                 {k: v for k, v in row.items() if k != 'id'}} for row in review['findings']]
    resolved = outcome in {'merged-verified', 'closed-without-merge', 'handed-off'}
    return {'number': number, 'url': pr['url'], 'revision': revision, 'base_revision': pr['baseRefOid'],
            'lifecycle': lifecycle, 'outcome': outcome, 'handoff': handoff, 'resolved': resolved,
            'merge_state': pr['mergeStateStatus'], 'closed_at': pr.get('closedAt'), 'merged_at': pr.get('mergedAt'),
            'contracts': {
                'sponsor': {'id': prefix, 'status': 'pass' if resolved else 'waiting',
                            'requires': [f'{prefix}/delivery', f'{prefix}/review'] if lifecycle == 'OPEN' and not resolved
                            else [f'{prefix}/post-merge'] if lifecycle == 'MERGED' else []},
                'delivery': {'id': f'{prefix}/delivery', **delivery},
                'review': {'id': f'{prefix}/review', **review, 'findings': findings},
                'post_merge': {'id': f'{prefix}/post-merge', **verification},
            }}


def add_commands(parser):
    parser.add_argument('--batch', default='default', help='local name for the batch')
    commands = parser.add_subparsers(dest='pr_command', required=True)
    start = commands.add_parser('start', help='freeze an explicit PR set, or all open PRs into a base')
    start.add_argument('--repo', required=True, help='GitHub owner/repository')
    start.add_argument('--base', required=True)
    start.add_argument('--number', action='append', type=int, default=[])
    start.add_argument('--delivery-check', action='append', required=True)
    start.add_argument('--merge-check', action='append', required=True)
    start.add_argument('--reviewer', action='append', default=[])
    start.add_argument('--approvals', type=int, default=1)
    start.add_argument('--dispatch', action='store_true', help='queue transitions for the project daemon')
    commands.add_parser('sync', help='reconcile every sponsored PR from GitHub')
    commands.add_parser('status', help='print durable sponsor and child states')
    watch = commands.add_parser('watch', help='continuously reconcile until the batch settles')
    watch.add_argument('--interval', type=float, default=60)
    handoff = commands.add_parser('handoff', help='record an owner and reason locally for the current revision')
    handoff.add_argument('number', type=int)
    handoff.add_argument('--owner', required=True)
    handoff.add_argument('--reason', required=True)


def open_numbers(repo, base):
    pages = github('--paginate', '--slurp', '-X', 'GET', f'repos/{repo}/pulls',
                   '-f', 'state=open', '-f', f'base={base}', '-f', 'per_page=100')
    return [row['number'] for page in pages for row in page]


def batch_state(args):
    if (not REPOSITORY.fullmatch(args.repo) or not args.base.strip() or args.approvals < 1
            or any(n < 1 for n in args.number) or any(not name.strip() for name in args.delivery_check + args.merge_check)):
        raise ValueError('Expected a repository, base, positive PR numbers and approvals, and named checks')
    if args.reviewer and args.approvals > len(set(name.casefold() for name in args.reviewer)):
        raise ValueError('Approval count exceeds the reviewer allowlist')
    numbers = sorted(set(args.number or open_numbers(args.repo, args.base)))
    return {'repo': args.repo, 'base': args.base, 'numbers': numbers, 'started': now(),
            'delivery': sorted(set(args.delivery_check)), 'merge': sorted(set(args.merge_check)),
            'reviewers': sorted(set(name.casefold() for name in args.reviewer)), 'approvals': args.approvals,
            'dispatch': args.dispatch, 'pulls': {}, 'events': [], 'outbox': []}


def transition(state, before, current):
    topics = ['pr.changed']
    if current['lifecycle'] == 'MERGED' and (before.get('lifecycle') != 'MERGED'
            or before['contracts']['post_merge'].get('revision') != current['contracts']['post_merge'].get('revision')):
        topics.append('pr.merged')
    review = current['contracts']['review']
    earlier = before.get('contracts', {}).get('review') or {}
    prior_findings = {finding['id'] for finding in earlier.get('findings', [])}
    findings = {finding['id'] for finding in review['findings']}
    if review['status'] == 'blocked' and (review != earlier or before.get('revision') != current['revision']):
        topics.append('pr.review-blocked')
    if current['resolved'] and not before.get('resolved'):
        topics.append('pr.disposed')
    event = {'at': now(), 'number': current['number'], 'before': before.get('outcome'),
             'after': current['outcome'], 'revision': current['revision'], 'topics': topics,
             'opened_findings': sorted(findings - prior_findings),
             'finding_evidence': [row for row in review['findings'] if row['id'] not in prior_findings],
             'cleared_findings': sorted(prior_findings - findings) if 'reason' not in review else []}
    state['events'].append(event)
    if state['dispatch']:
        payload = {'repository': state['repo'], 'base': state['base'], 'pull_request': current}
        key = hashlib.sha256(json.dumps([state['started'], len(state['events']), event]).encode()).hexdigest()
        state['outbox'].extend({'topic': topic, 'id': f'pr-{key}', 'context': payload} for topic in topics)


def flush_outbox(project, path, state):
    if not state['outbox']:
        return
    from daemon import enqueue_event
    for event in state['outbox']:
        enqueue_event(project, event['topic'], event['id'], context=event['context'])
    state['outbox'] = []
    write_state(path, state)


def sync(project, path, state):
    stamp = now()
    for number in state['numbers']:
        key = str(number)
        old = state['pulls'].get(key, {})
        try:
            current = reconcile(observe(state['repo'], number), state, old)
        except (ValueError, KeyError, TypeError) as error:
            state['pulls'][key] = dict(old, number=number, error=str(error), checked=stamp, resolved=False)
            continue
        before = {k: v for k, v in old.items() if k not in {'checked', 'error'}}
        if before != current:
            transition(state, before, current)
        state['pulls'][key] = dict(current, checked=stamp)
    state['checked'] = stamp
    state['resolved'] = all(state['pulls'].get(str(n), {}).get('resolved') for n in state['numbers'])
    write_state(path, state)
    flush_outbox(project, path, state)


def run(project, args):
    if not BATCH.fullmatch(args.batch):
        raise ValueError('Expected a batch name of lowercase letters, digits, dashes, or underscores')
    command = args.pr_command
    if command == 'watch' and (not math.isfinite(args.interval) or args.interval <= 0):
        raise ValueError('Expected a positive, finite poll interval')
    while True:
        with monitor_lock(project, f'pr-{args.batch}') as directory:
            path = directory / f'pr-{args.batch}.json'
            state = read_state(path)
            if command == 'start':
                if state:
                    raise ValueError('This batch already exists. Pick another name or sync it.')
                state = batch_state(args)
                write_state(path, state)
                sync(project, path, state)
            elif not state:
                raise ValueError('Start the PR batch first')
            elif command == 'handoff':
                key = str(args.number)
                if args.number not in state['numbers'] or not args.owner.strip() or not args.reason.strip():
                    raise ValueError('Expected a sponsored PR, owner, and reason')
                pr = observe(state['repo'], args.number)
                if pr['state'] != 'OPEN' or pr['baseRefName'] != state['base']:
                    raise ValueError('Handoff requires a current open PR into the batch base')
                old = state['pulls'].get(key, {})
                handoff = {'owner': args.owner.strip(), 'reason': args.reason.strip(), 'at': now(),
                           'revision': pr['headRefOid'], 'base': pr['baseRefOid']}
                current = reconcile(pr, state, dict(old, handoff=handoff))
                transition(state, old, current)
                state['pulls'][key] = dict(current, checked=now())
                state['resolved'] = all(state['pulls'].get(str(n), {}).get('resolved') for n in state['numbers'])
                write_state(path, state)
                flush_outbox(project, path, state)
            elif command != 'status':
                sync(project, path, state)
            if command != 'watch' or state.get('resolved'):
                print(json.dumps(state, indent=2))
                return int(command == 'sync' and not state.get('resolved'))
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0
