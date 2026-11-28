"""Discover and rank installed agent skills relevant to a contract claim or query."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re

IGNORED_SKILLS = {'drive', 'swarm_monitor', 'swarm_pane'}

STOPWORDS = {
    'a', 'an', 'and', 'any', 'are', 'as', 'at', 'be', 'by', 'can', 'do', 'does', 'for',
    'from', 'has', 'have', 'how', 'in', 'into', 'is', 'it', 'its', 'more', 'not', 'of',
    'on', 'only', 'or', 'out', 'pass', 'passes', 'run', 'runs', 'should', 'that', 'the',
    'their', 'them', 'then', 'this', 'to', 'under', 'use', 'used', 'using', 'via', 'was',
    'when', 'where', 'which', 'who', 'will', 'with', 'without', 'work', 'works', 'your',
}

EXTENSION_HINTS = {
    '.tsx': 'ui frontend react component design layout typography accessibility interface',
    '.jsx': 'ui frontend react component design layout interface',
    '.css': 'ui css styling design typography spacing animation motion polish layout',
    '.scss': 'ui css styling design typography spacing animation layout',
    '.html': 'ui html web design accessibility metadata layout',
    '.vue': 'ui frontend component design interface',
    '.svelte': 'ui frontend component design interface',
    '.browser.ts': 'browser playwright e2e qa testing screenshot ui',
    '.spec.ts': 'testing e2e playwright unit test',
    '.test.ts': 'testing unit test verification',
    '.py': 'python testing performance',
    '.sol': 'solidity smart contract security audit vulnerability',
}

DOMAIN_SYNONYMS = {
    'ui': ['interface', 'design', 'visual', 'typography', 'layout', 'polish', 'frontend', 'component', 'animation'],
    'ux': ['interface', 'design', 'usability', 'accessibility', 'visual', 'interaction'],
    'frontend': ['ui', 'react', 'css', 'design', 'accessibility', 'web'],
    'css': ['design', 'ui', 'typography', 'spacing', 'motion', 'animation', 'polish'],
    'design': ['ui', 'visual', 'typography', 'layout', 'spacing', 'polish', 'anti-slop'],
    'tweet': ['social', 'post', 'x', 'copy', 'hook', 'virality', 'writing'],
    'tweets': ['social', 'post', 'x', 'copy', 'hook', 'virality', 'writing'],
    'ugc': ['video', 'seedance', 'ad', 'creative', 'hook', 'short-form'],
    'launch': ['video', 'trailer', 'film', 'product', 'promo', 'shipping'],
    'video': ['seedance', 'film', 'motion', 'hyperframes', 'launch', 'remotion', 'media'],
    'browser': ['playwright', 'e2e', 'cdp', 'chromium', 'qa', 'web'],
    'e2e': ['playwright', 'browser', 'testing', 'qa'],
    'chromium': ['playwright', 'browser', 'e2e', 'qa'],
    'mobile': ['responsive', 'layout', 'ui', 'viewport', 'design'],
    'harness': ['agent', 'memory', 'permission', 'orchestration', 'workflow', 'hooks'],
    'agent': ['harness', 'memory', 'skills', 'orchestration', 'tools'],
    'security': ['audit', 'vulnerability', 'owasp', 'review'],
    'seo': ['metadata', 'schema', 'search', 'aeo', 'geo'],
}


def tokenize(text: str) -> list[str]:
    raw = re.findall(r'[a-z0-9][a-z0-9_-]{1,}', text.lower())
    tokens: list[str] = []
    for tok in raw:
        if tok not in STOPWORDS:
            tokens.append(tok)
        if '-' in tok or '_' in tok:
            for part in re.split(r'[-_]+', tok):
                if len(part) >= 2 and part not in STOPWORDS:
                    tokens.append(part)
    return tokens


def default_skill_dirs(project: Path | None = None) -> list[Path]:
    override = os.environ.get('DRIVE_CONTRACT_SKILL_DIRS')
    if override is not None:
        return [Path(p).expanduser() for p in override.split(os.pathsep) if p.strip()]
    dirs: list[Path] = []
    if project is not None:
        root = Path(project).resolve()
        dirs.extend([
            root / '.agents' / 'skills',
            root / '.claude' / 'skills',
            root / 'skills',
        ])
    home = Path.home()
    dirs.extend([
        home / '.agents' / 'skills',
        home / '.claude' / 'skills',
        home / '.codex' / 'skills',
        home / '.gemini' / 'config' / 'skills',
    ])
    return dirs


def parse_skill_md(path: Path) -> dict | None:
    try:
        text = path.read_text(encoding='utf-8', errors='replace')[:4096]
    except OSError:
        return None
    name = path.parent.name
    description = ''
    triggers = ''
    if text.startswith('---'):
        end = text.find('\n---', 3)
        front = text[3:end] if end != -1 else text[3:1500]
        # Extract YAML scalar or folded block fields simply with stdlib
        lines = front.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            m = re.match(r'^([a-zA-Z0-9_-]+):\s*(.*)$', line)
            if not m:
                i += 1
                continue
            key, val = m.group(1).lower(), m.group(2).strip()
            if val in {'>', '|', '>-', '|-'}:
                buf = []
                i += 1
                while i < len(lines) and (lines[i].startswith(' ') or lines[i].startswith('\t') or not lines[i].strip()):
                    buf.append(lines[i].strip())
                    i += 1
                val = ' '.join(x for x in buf if x)
            else:
                val = val.strip().strip('"').strip("'")
                i += 1
            if key == 'name' and val:
                name = val
            elif key == 'description' and val:
                description = val
            elif key in {'when_to_use', 'triggers', 'trigger'} and val:
                triggers = (triggers + ' ' + val).strip()
    if not description:
        body = text.split('\n---', 1)[-1]
        for line in body.splitlines():
            s = line.strip()
            if s and not s.startswith('#') and not s.startswith('>'):
                description = s[:260]
                break
    # Also pull inline "Triggers on: ..." from description
    trig_match = re.search(r'triggers?\s+on:\s*([^\n]+)', description, re.I)
    if trig_match:
        triggers = (triggers + ' ' + trig_match.group(1)).strip()
    if not name or name in IGNORED_SKILLS:
        return None
    return {
        'name': name,
        'path': str(path),
        'description': re.sub(r'\s+', ' ', description).strip()[:280],
        'triggers': re.sub(r'\s+', ' ', triggers).strip()[:240],
    }


def discover_skills(project: Path | None = None) -> list[dict]:
    seen_real: set[str] = set()
    seen_names: set[str] = set()
    skills: list[dict] = []
    for base in default_skill_dirs(project):
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for entry in entries:
            skill_md = entry / 'SKILL.md'
            if not skill_md.is_file():
                continue
            try:
                real = str(skill_md.resolve(strict=True))
            except OSError:
                continue
            if real in seen_real:
                continue
            parsed = parse_skill_md(skill_md)
            if not parsed or parsed['name'] in seen_names:
                continue
            seen_real.add(real)
            seen_names.add(parsed['name'])
            skills.append(parsed)
    return skills


def _input_hints(inputs: list[str] | tuple[str, ...]) -> str:
    hints: list[str] = []
    for item in inputs:
        lower = item.lower()
        for suffix, words in EXTENSION_HINTS.items():
            if suffix in lower:
                hints.append(words)
        if 'web/' in lower or 'components/' in lower or 'styles' in lower:
            hints.append('ui frontend design visual layout typography polish')
    return ' '.join(hints)


def match_skills(
    query: str,
    *,
    project: Path | None = None,
    inputs: list[str] | tuple[str, ...] = (),
    topics: list[str] | tuple[str, ...] = (),
    limit: int = 5,
    min_score: float = 2.2,
) -> list[dict]:
    skills = discover_skills(project)
    if not skills or limit <= 0:
        return []

    raw_query = ' '.join(part for part in [query, ' '.join(topics), _input_hints(inputs)] if part).strip()
    if not raw_query:
        return []

    base_tokens = tokenize(raw_query)
    if not base_tokens:
        return []

    # Primary query terms get full weight; domain synonym expansions get soft weight (0.45)
    query_weights: dict[str, float] = {}
    for tok in base_tokens:
        query_weights[tok] = max(query_weights.get(tok, 0.0), 1.0)
        for syn in DOMAIN_SYNONYMS.get(tok, ()):
            query_weights[syn] = max(query_weights.get(syn, 0.0), 0.45)

    # Pre-tokenize documents and compute corpus IDF
    docs = []
    df: dict[str, int] = {}
    for skill in skills:
        name_toks = set(tokenize(skill['name']))
        trig_toks = set(tokenize(skill['triggers']))
        desc_toks = set(tokenize(skill['description']))
        all_toks = name_toks | trig_toks | desc_toks
        for t in all_toks:
            df[t] = df.get(t, 0) + 1
        docs.append((skill, name_toks, trig_toks, desc_toks))

    total = len(docs)
    query_lower = raw_query.lower()
    scored: list[tuple[float, dict]] = []

    for skill, name_toks, trig_toks, desc_toks in docs:
        score = 0.0
        matched_terms: list[str] = []
        for term, q_weight in query_weights.items():
            doc_freq = df.get(term, 0)
            if not doc_freq:
                continue
            idf = math.log(1.0 + (total - doc_freq + 0.5) / (doc_freq + 0.5))
            field_w = 0.0
            if term in name_toks:
                field_w += 3.2
            if term in trig_toks:
                field_w += 2.0
            if term in desc_toks:
                field_w += 1.0
            if field_w > 0:
                score += q_weight * idf * field_w
                if q_weight >= 1.0 and term not in matched_terms:
                    matched_terms.append(term)

        # Direct skill-name phrase match boost
        skill_phrase = skill['name'].replace('-', ' ').replace('_', ' ').lower()
        if len(skill_phrase) >= 4 and (skill_phrase in query_lower or skill['name'].lower() in query_lower):
            score += 6.0
            matched_terms.insert(0, skill['name'])

        if score >= min_score and matched_terms:
            scored.append((score, {
                **skill,
                'score': round(score, 2),
                'matched': matched_terms[:5],
            }))

    scored.sort(key=lambda pair: (-pair[0], pair[1]['name']))
    return [item for _, item in scored[:limit]]


def format_skill_block(matches: list[dict], heading: str = '=== RELEVANT SKILLS ===') -> str:
    if not matches:
        return ''
    lines = [heading]
    for item in matches:
        desc = item['description']
        if len(desc) > 120:
            desc = desc[:117].rsplit(' ', 1)[0] + '...'
        lines.append(f"  · {item['name']} ({item['path']})")
        if desc:
            lines.append(f"      {desc}")
    return '\n'.join(lines)
