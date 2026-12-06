"""Embed contract claims through the local Memory Index daemon."""

import json
import os
from pathlib import Path
import stat
import sys
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def memory_index_key():
    key = os.environ.get('MEMORY_INDEX_API_KEY', '').strip()
    if key:
        return key
    path = Path.home() / '.config/contract-graph/memory-index-api-key'
    try:
        permissions = path.stat()
    except FileNotFoundError:
        return ''
    if not stat.S_ISREG(permissions.st_mode) or permissions.st_mode & 0o077:
        raise ValueError(f'Expected a private key file with mode 0600: {path}')
    if permissions.st_uid != os.getuid():
        raise ValueError(f'Expected the local user to own the key file: {path}')
    return path.read_text().strip()


DEFAULT_URL = 'http://127.0.0.1:8082'


def memory_index_url():
    """Where the Memory Index daemon answers: MEMORY_INDEX_URL, else ~/.config/contract-graph/memory-index-url (a hook
    may inherit no environment), else the loopback default."""
    address = os.environ.get('MEMORY_INDEX_URL', '').strip()
    if not address:
        try:
            address = (Path.home() / '.config/contract-graph/memory-index-url').read_text().strip()
        except OSError:
            address = ''
    return (address or DEFAULT_URL).rstrip('/')


def main():
    texts = json.load(sys.stdin)
    key = memory_index_key()
    if not key:
        raise SystemExit('Set MEMORY_INDEX_API_KEY or configure the local Contract Graph key file')
    opener = build_opener(ProxyHandler({}), NoRedirect())
    vectors = []
    for start in range(0, len(texts), 64):
        payload = json.dumps({'texts': texts[start:start + 64], 'kind': 'document'}).encode()
        request = Request(memory_index_url() + '/embed', payload, {
            'Authorization': f'Bearer {key}', 'Content-Type': 'application/json',
        })
        with opener.open(request, timeout=45) as response:
            vectors.extend(json.load(response)['vectors'])
    json.dump(vectors, sys.stdout)


if __name__ == '__main__':
    main()
