"""A local, read-only view of contract graphs, sessions and event receipts."""

from datetime import datetime, timezone
from heapq import nlargest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
import webbrowser

from drive_session import PLUGIN, SATISFIED, core, latest
import regressions


STATIC = {
    '': ('index.html', 'text/html; charset=utf-8'),
    'graph.js': ('graph.js', 'text/javascript; charset=utf-8'),
    'graph.css': ('graph.css', 'text/css; charset=utf-8'),
}


def ledger_sessions(project):
    directory = project / '.contract-runs'
    if directory.is_symlink():
        raise ValueError(f'Contract sessions must be local to the project: {directory}')
    sessions = []
    for path in directory.glob('*.jsonl'):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            session = str(UUID(path.stem))
            modified = path.stat().st_mtime
        except (ValueError, FileNotFoundError):
            continue
        if session == path.stem:
            sessions.append((modified, session, path))
    return sorted(sessions, reverse=True)


def read_snapshot(project, requested=None, preferred=None, *, fallback_latest=True, track_inputs=True):
    if not project.is_dir():
        raise ValueError(f'Expected a project directory: {project}')
    sessions = ledger_sessions(project)
    paths = {session: path for _, session, path in sessions}
    if requested and requested != 'standing' and requested not in paths:
        raise ValueError('This contract session is unavailable in the selected project')
    fallback = next(iter(paths), 'standing') if fallback_latest else 'standing'
    selected = requested or (preferred if preferred in paths else fallback)
    snapshot = {
        'project': project.name,
        'session': selected,
        'preferred': preferred if preferred in paths else None,
        'sessions': [
            {'id': session, 'modified': datetime.fromtimestamp(modified, timezone.utc).isoformat()}
            for modified, session, _ in sessions
        ],
        'nodes': [], 'edges': [], 'warnings': [],
    }
    edges = set()

    def connect(source, target, kind, label=''):
        if kind == 'corroborates':
            source, target = sorted((source, target))
        key = (source, target, kind)
        if key not in edges:
            edges.add(key)
            snapshot['edges'].append({'source': source, 'target': target, 'kind': kind, 'label': label})

    contracts = {}
    for path in regressions.definitions(project):
        try:
            contracts[path.stem] = regressions.read_contract(project, path)
        except (OSError, ValueError) as error:
            snapshot['warnings'].append(f'{path.name}: {error}')
    for path in regressions.rule_files(project):
        try:
            contracts.update((contract.name, contract) for contract in regressions.expand_rule(project, path))
        except (OSError, ValueError) as error:
            snapshot['warnings'].append(f'{path.name}: {error}')
    replaced_by = {}
    try:
        replaced_by = regressions.replacements(contracts)
        active = regressions.active_contracts(contracts, replaced_by)
        ordered = regressions.order(active)
    except ValueError as error:
        snapshot['warnings'].append(str(error))
        ordered = tuple(contracts.values())
    try:
        history = regressions.read_check_history(project)
    except (OSError, ValueError) as error:
        snapshot['warnings'].append(f'Check history unavailable: {error}')
        history = {}
    freshness = {}
    if track_inputs and not snapshot['warnings'] and any(contract.cache for contract in ordered):
        from check_plan import make_plan
        plan = make_plan(project, ordered, history, affected=True, compare_runner=False)
        freshness = {entry.contract.name: entry for entry in plan.entries}
    ordered_names = {contract.name for contract in ordered}
    historical = (contracts[name] for name in sorted(replaced_by.keys() - ordered_names))
    for contract in (*ordered, *historical):
        check = history.get(contract.name, {})
        current = check.get('definition') == regressions.definition_digest(contract)
        status = check['status'].lower() if current else 'unchecked'
        entry = freshness.get(contract.name)
        reason = None
        if check.get('status') == 'PASS' and (not current or (contract.cache and entry and not entry.reuse)):
            status = 'stale'
            reason = entry.reason if current and entry else 'contract definition changed'
        elif status == 'pass' and check.get('reused'):
            status = 'reused'
        if replacement := replaced_by.get(contract.name):
            status, reason = 'superseded', f'Replaced by {replacement}'
            connect(f'test:{replacement}', f'test:{contract.name}', 'supersedes')
        snapshot['nodes'].append({
            'id': f'test:{contract.name}', 'name': contract.name, 'claim': contract.claim,
            'kind': 'standing', 'status': status, 'reason': reason,
            'checked': check.get('checked'), 'test': list(contract.test),
        })
        for dependency in contract.prerequisites:
            if dependency in contracts:
                kind = 'evidence' if dependency in contract.uses_evidence_from else 'requires'
                connect(f'test:{dependency}', f'test:{contract.name}', kind)

    if selected == 'standing':
        return snapshot

    events = core._rows_from_path(paths[selected])
    tasks = {
        cid: core.get(cid, events=events)
        for cid in latest(events, 'declared')
    }
    iterations = latest(events, 'iterated')
    judgments = latest(events, 'judged')
    proofs = latest(events, 'satisfied')
    for cid, task in tasks.items():
        ident = f'task:{cid}'
        check = iterations.get(cid, {})
        hold = judgments.get(cid, {})
        status = task['status']
        blocked_by = [blocker for blocker in hold.get('blocked_by', []) if blocker in tasks]
        active_inhibitor = any(t['status'] == 'satisfied' and cid in t.get('inhibits', []) for t in tasks.values())
        if status not in SATISFIED | {'rejected'}:
            if active_inhibitor or (hold.get('verdict') == 'HOLD'
                                    and any(tasks[blocker]['status'] not in SATISFIED for blocker in blocked_by)):
                status = 'blocked'
            elif check.get('action_exit') not in (None, 0):
                status = 'fail'
        name = regressions.witness_name(task['action'])
        snapshot['nodes'].append({
            'id': ident, 'name': name or cid, 'claim': task['plan'], 'kind': 'session',
            'status': status, 'checked': check.get('ts'), 'wave': task['wave'],
            'layer': task['layer_name'], 'proof': proofs.get(cid, {}).get('proof'),
        })
        if task['parent_id'] in tasks:
            connect(f"task:{task['parent_id']}", ident, 'contains')
        if name in contracts:
            connect(ident, f'test:{name}', 'verifies')
        reference = re.fullmatch(r'contract:([0-9a-f]{8})', task['action'])
        if reference and reference[1] in tasks:
            connect(f'task:{reference[1]}', ident, 'references')
        if hold.get('verdict') == 'HOLD':
            for blocker in blocked_by:
                connect(f'task:{blocker}', ident, 'blocks', hold.get('reason', ''))
        for target in task.get('inhibits', []):
            if target in tasks:
                connect(ident, f'task:{target}', 'inhibits')
        if task.get('merged_into') in tasks:
            connect(f"task:{task['merged_into']}", ident, 'supersedes')

    for row in events:
        if row.get('event') == 'corroborated' and row.get('id') in tasks and row.get('corroborates') in tasks:
            connect(f"task:{row['id']}", f"task:{row['corroborates']}", 'corroborates', row.get('label', ''))
    return snapshot


def read_runs(project):
    state = project / '.contract-runs'
    directory = state / 'events'
    if state.is_symlink() or directory.is_symlink():
        raise ValueError('Event receipts must be local to the project')
    candidates = []
    for path in directory.glob('*.json'):
        if not re.fullmatch(r'[a-f0-9]{64}', path.stem) or path.is_symlink() or not path.is_file():
            continue
        try:
            candidates.append((path.stat().st_mtime_ns, path))
        except FileNotFoundError:
            continue

    from monitor import read_state
    runs, warnings = [], []
    for _, path in nlargest(30, candidates):
        try:
            receipt = read_state(path)
            if receipt:
                runs.append(summarize_run(project, path, receipt))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            warnings.append(f'Could not read event receipt {path.name}.')
    return {'project': project.name, 'runs': runs, 'warnings': warnings}


def summarize_run(project, path, receipt):
    state = receipt['state']
    results = receipt.get('results', {})
    repair = receipt.get('repair', {})
    recheck = repair.get('recheck', {})
    if state != 'completed':
        outcome = state
    elif not receipt['checks']:
        outcome = 'no-match'
    elif receipt['exit']:
        outcome = 'fail'
    else:
        outcome = 'pass'

    checks = []
    for name in receipt['checks']:
        check = {'name': name, 'status': recheck.get(name, results.get(name))}
        if name in recheck and recheck[name] != results.get(name):
            check['initial'] = results.get(name)
        checks.append(check)
    return {
        'id': path.stem, 'receipt': path.relative_to(project).as_posix(),
        'topic': receipt['topic'], 'delivery': receipt['delivery'], 'outcome': outcome,
        'started': receipt['started'], 'finished': receipt.get('finished'),
        'triggers': receipt['targets'], 'checks': checks, 'repair': repair.get('state'),
    }


def product_preview(project):
    directory = project / '.contract-runs'
    path = directory / 'product-preview.json'
    if directory.is_symlink() or path.is_symlink() or not path.is_file():
        return None
    try:
        with path.open('rb') as source:
            record = json.loads(source.read(4097))
        url = record['url']
        if not isinstance(url, str) or len(url) > 2048 or any(char.isspace() or ord(char) < 32 for char in url):
            return None
        parsed = urlsplit(url)
        if parsed.scheme == 'http' and parsed.port and parsed.netloc == f'127.0.0.1:{parsed.port}':
            return url
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def serve(project, *, session=None, open_browser=False, tab='map'):
    if not project.is_dir():
        raise ValueError(f'Expected a project directory: {project}')
    token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def reply(self, status, mime, body):
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy',
                             "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlsplit(self.path)
            prefix = f'/{token}/'
            if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}' or not path.path.startswith(prefix):
                self.reply(404, 'text/plain', b'Not found')
                return
            route = path.path[len(prefix):]
            if route in STATIC:
                file, mime = STATIC[route]
                self.reply(200, mime, (PLUGIN / 'viewer' / file).read_bytes())
            elif route in {'graph', 'runs'}:
                try:
                    if route == 'runs':
                        data = read_runs(project)
                    else:
                        selection = parse_qs(path.query).get('session', [None])[0]
                        data = read_snapshot(project, selection, preferred=session)
                except (OSError, ValueError) as error:
                    self.reply(400, 'application/json', json.dumps({'error': str(error)}).encode())
                else:
                    data['productPreview'] = product_preview(project)
                    self.reply(200, 'application/json', json.dumps(data).encode())
            else:
                self.reply(404, 'text/plain', b'Not found')

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        fragment = '' if tab == 'map' else f'#{tab}'
        url = f'http://127.0.0.1:{server.server_port}/{token}/{fragment}'
        print(url, flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
