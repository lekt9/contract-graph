"""Serve Drive Contract's native Codex footer over local stdio MCP."""

import json
from pathlib import Path
import sys
from unicodedata import category

from viewer import read_snapshot


URI = 'ui://drive-contract/statusline'
TOOL = {
    'name': 'contract_status',
    'title': 'Drive Contract',
    'description': 'Display contract progress and dependencies in the Codex terminal footer.',
    'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    'annotations': {'readOnlyHint': True, 'openWorldHint': False},
    '_meta': {'openai/ui': {'entrypoints': [{'type': 'statusline', 'resourceUri': URI}]}},
}
STATE_KEY = 'com.openai/codex-statusline-state'
COMPLETE = {'pass', 'reused', 'satisfied'}
ORDER = {'fail': 0, 'blocked': 1, 'stale': 2, 'active': 3, 'pending': 4, 'unchecked': 5}
MARKS = {
    'fail': ('×', 'red'), 'blocked': ('■', 'yellow'), 'active': ('◉', 'status-progress'),
    'pending': ('○', 'status-metadata'), 'unchecked': ('○', 'status-metadata'),
    'pass': ('✓', 'green'), 'satisfied': ('✓', 'green'),
    'reused': ('↻', 'green'), 'stale': ('○', 'yellow'),
}


def text(value, color, *, bold=False):
    props = {'color': color}
    if bold:
        props['weight'] = 'bold'
    return {'type': 'text', 'props': props, 'children': [value]}


def row(*children, wrap='wrap'):
    return {'type': 'row', 'props': {'gap': 1, 'wrap': wrap}, 'children': list(children)}


def task_label(node):
    label = node['name'].replace('-', ' ') if node['kind'] == 'standing' else node['claim']
    cleaned = ''.join(char if not category(char).startswith('C') else ' ' for char in label)
    label = ' '.join(cleaned.split())
    return label if len(label) <= 24 else label[:23].rstrip() + '…'


def task_chip(node):
    mark, color = MARKS.get(node['status'], ('○', 'status-metadata'))
    return text(f'{mark} {task_label(node)}', color)


def render(state):
    thread = state.get('thread', {})
    cwd = thread.get('workspace', {}).get('cwd')
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return None
    model = thread.get('model', {}).get('display_name')
    heading = [text(model, 'status-model'), text('·', 'status-metadata')] if model else []
    try:
        graph = read_snapshot(Path(cwd).resolve(), preferred=thread.get('id'),
                              fallback_latest=False, track_inputs=False)
    except (OSError, ValueError):
        return row(*heading, text('Contracts unavailable', 'yellow'))

    nodes = [node for node in graph['nodes'] if node['status'] not in {'merged', 'rejected'}]
    by_id = {node['id']: node for node in nodes}
    # A session task for a standing test is its verification, not a second obligation.
    verified_tasks = {edge['source'] for edge in graph['edges'] if edge['kind'] == 'verifies'}
    counted = [node for node in nodes if node['id'] not in verified_tasks]
    heading.append(text('Contracts', 'status-progress', bold=True))
    if not counted:
        return row(*heading, text('none declared', 'status-metadata'))
    done = sum(node['status'] in COMPLETE for node in counted)
    failures = sum(node['status'] == 'fail' for node in counted)
    blocked = sum(node['status'] == 'blocked' for node in counted)
    heading.append(text(f'{done}/{len(counted)}', 'green' if done == len(counted) else 'primary'))
    if failures:
        heading.append(text(f'{failures} failing', 'red'))
    if blocked:
        heading.append(text(f'{blocked} blocked', 'yellow'))

    queue = sorted(
        (node for node in counted if node['status'] in ORDER),
        key=lambda node: ORDER[node['status']],
    )
    if graph['warnings']:
        heading.append(text('graph warning', 'yellow'))
    if not queue:
        return row(*heading)

    first = queue[0]
    relations = {'blocks', 'requires', 'evidence', 'references', 'inhibits'}
    downstream = next((edge for edge in graph['edges'] if edge['source'] == first['id']
                       and edge['kind'] in relations and edge['target'] in by_id
                       and by_id[edge['target']]['status'] in ORDER), None)
    upstream = next((edge for edge in graph['edges'] if edge['target'] == first['id']
                     and edge['kind'] in relations and edge['source'] in by_id), None)
    separator = text('·', 'status-metadata')
    if downstream or upstream:
        edge = downstream or upstream
        arrow = text('⊣' if edge['kind'] == 'inhibits' else '→', 'status-metadata')
        return row(*heading, separator,
                   row(task_chip(by_id[edge['source']]), arrow, task_chip(by_id[edge['target']]), wrap='nowrap'))
    return row(*heading, separator, *(task_chip(task) for task in queue[:2]))


def respond(method, params):
    if method == 'initialize':
        return {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}, 'resources': {}},
                'serverInfo': {'name': 'drive-contract-status', 'version': '1.0.0'}}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': [TOOL]}
    if method == 'tools/call':
        if params.get('name') != TOOL['name']:
            raise ValueError('Unknown tool')
        return {'content': [{'type': 'text', 'text': 'Choose Drive Contract in /statusline.'}]}
    if method == 'resources/list':
        return {'resources': [{'name': 'Drive Contract footer', 'uri': URI, 'mimeType': 'application/json'}]}
    if method == 'resources/templates/list':
        return {'resourceTemplates': []}
    if method == 'resources/read':
        if params.get('uri') != URI:
            raise ValueError('Unknown statusline resource')
        state = params.get('_meta', {}).get(STATE_KEY, {})
        return {'contents': [{'uri': URI, 'mimeType': 'application/json',
                              'text': json.dumps(render(state), ensure_ascii=False)}]}
    raise KeyError(method)


def main():
    for line in sys.stdin.buffer:
        reply = {'jsonrpc': '2.0', 'id': None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(request.get('method'), str):
                reply['error'] = {'code': -32600, 'message': 'Invalid request'}
            elif 'id' not in request:
                continue
            else:
                reply['id'] = request['id']
                reply['result'] = respond(request['method'], request.get('params', {}))
        except json.JSONDecodeError:
            reply['error'] = {'code': -32700, 'message': 'Parse error'}
        except KeyError:
            reply['error'] = {'code': -32601, 'message': 'Method not found'}
        except (TypeError, ValueError, AttributeError):
            reply['error'] = {'code': -32602, 'message': 'Invalid parameters'}
        print(json.dumps(reply), flush=True)


if __name__ == '__main__':
    main()
