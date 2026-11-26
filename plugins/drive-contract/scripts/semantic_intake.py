"""Rank standing contracts using a caller-selected embedding model."""

from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import subprocess
import sys

import regressions


DEFAULT_MODEL = 'memory-index/embeddinggemma-300m/document-v1'


def default_adapter():
    return [sys.executable, str(Path(__file__).with_name('embed_memory_index.py').resolve())]


def normalize(vector):
    if (not isinstance(vector, list) or not vector
            or any(type(value) not in (int, float) or not math.isfinite(value) for value in vector)):
        raise ValueError('The embedding adapter must return finite numeric vectors')
    length = math.hypot(*vector)
    if not length or not math.isfinite(length):
        raise ValueError('The embedding adapter returned an invalid vector norm')
    return [value / length for value in vector]


def embed(adapter, texts, timeout):
    try:
        result = subprocess.run(adapter, input=json.dumps(texts), text=True, capture_output=True,
                                check=True, timeout=timeout)
        vectors = json.loads(result.stdout)
    except (subprocess.SubprocessError, ValueError) as error:
        raise ValueError('Embedding adapter failed or returned invalid JSON. '
                         'For the local Memory Index adapter, verify the daemon and MEMORY_INDEX_API_KEY.') from error
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise ValueError('The embedding adapter must return one vector per input')
    return [normalize(vector) for vector in vectors]


def cache_key(model, adapter, text):
    payload = json.dumps([1, model, adapter, text]).encode()
    return hashlib.sha256(payload).hexdigest()


def embeddings(project, model, adapter, texts, timeout):
    directory = project / '.contract-runs'
    path = directory / 'semantic-embeddings.sqlite3'
    if directory.is_symlink() or path.is_symlink():
        raise ValueError('The semantic cache must be local to the project')
    directory.mkdir(mode=0o700, exist_ok=True)
    keys = {cache_key(model, adapter, text): text for text in texts}
    try:
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS embeddings (key TEXT PRIMARY KEY, vector TEXT NOT NULL)')
            found = {}
            for key in keys:
                row = db.execute('SELECT vector FROM embeddings WHERE key = ?', (key,)).fetchone()
                if row:
                    found[key] = normalize(json.loads(row[0]))
            missing = [key for key in keys if key not in found]
            if missing:
                vectors = embed(adapter, [keys[key] for key in missing], timeout)
                found.update(zip(missing, vectors))
            if len({len(vector) for vector in found.values()}) != 1:
                raise ValueError('Embedding dimensions changed. Use a new model revision for this adapter.')
            with db:
                db.executemany('INSERT OR IGNORE INTO embeddings VALUES (?, ?)',
                               [(key, json.dumps(found[key])) for key in missing])
    except sqlite3.Error as error:
        raise ValueError(f'Unable to read or write the semantic cache: {error}') from error
    return {text: found[key] for key, text in keys.items()}


def match(project, claim, scope, model, adapter, limit, *, timeout=120):
    if not claim.strip() or not model.strip() or not adapter or limit < 1:
        raise ValueError('Provide a claim, a model revision, an embedding command, and a positive limit')
    contracts = regressions.load(project)
    regressions.order(contracts)
    if not contracts:
        return []
    candidates = [contract for contract in contracts.values() if scope is None or scope == contract.scope]
    if not candidates:
        return []
    query = claim.strip()
    texts = [query, *(phrase for contract in candidates
                       for phrase in (contract.claim, *contract.match_phrases))]
    vectors = embeddings(project, model, adapter, texts, timeout)
    ranked = []
    for contract in candidates:
        score, phrase = max(
            ((math.fsum(a * b for a, b in zip(vectors[query], vectors[text])), text)
             for text in (contract.claim, *contract.match_phrases)),
            key=lambda match: match[0],
        )
        result = {
            'name': contract.name, 'claim': contract.claim, 'scope': contract.scope,
            'sources': contract.sources, 'similarity': max(-1.0, min(1.0, score)),
        }
        if phrase != contract.claim:
            result['matched_phrase'] = phrase
        ranked.append(result)
    return sorted(ranked, key=lambda result: (-result['similarity'], result['name']))[:limit]
