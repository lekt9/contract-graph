"""Domain-agnostic Original Contract -> Generated Witness Contracts planner.

Not every contract is a software build. Given ANY original contract claim
(research, Unbrowse web action, ops monitor, workflow, or software build),
this module infers the contract's kind and real touched surfaces, derives a
chained witness-contract plan against that original contract, and checks
whether a sequence root's satisfied children actually cover the generated
witness roles before the root can be marked satisfied.
"""

from __future__ import annotations

import re
from typing import Iterable


CONTRACT_KINDS = ('research', 'action', 'monitor', 'workflow', 'build', 'custom')
CONTRACT_SURFACES = (
    'unbrowse',
    'http',
    'code',
    'ui',
    'agent',
    'stateful',
    'external-write',
)
WITNESS_ROLES = ('source', 'execution', 'behavioral', 'agentic', 'surface')

ROLE_LABELS = {
    'source': 'L1 · Source / Foundation',
    'execution': 'L2 · Execution / Interface',
    'behavioral': 'L3 · Behavioral / State',
    'agentic': 'L4 · Agentic / Trajectory',
    'surface': 'L5 · Surface / UI',
}

_URL_RE = re.compile(r'https?://[^\s"\'<>]+', re.IGNORECASE)
_API_PATH_RE = re.compile(r'/(?:api|v[0-9]+)/[a-z0-9/_-]+', re.IGNORECASE)
_UI_HINT_RE = re.compile(
    r'\b(ui|browser|chromium|playwright|screen|page|button|modal|sidebar|dashboard|view|dom|frontend)\b',
    re.IGNORECASE,
)
_BUILD_HINT_RE = re.compile(
    r'\b(build|implement|refactor|compile|typecheck|component|endpoint|schema|migration|feature|codebase|library|sdk|plugin)\b',
    re.IGNORECASE,
)
_MONITOR_HINT_RE = re.compile(
    r'\b(monitor|watch|alert|track|poll|schedule|cron|drop|change)\b',
    re.IGNORECASE,
)
_WRITE_HINT_RE = re.compile(
    r'\b(publish|post|tweet|send|book|buy|pay|spend|charge|approve|gate|promote|dispatch|hook)\b',
    re.IGNORECASE,
)
_RESEARCH_HINT_RE = re.compile(
    r'\b(unbrowse|research|find|search|compare|flight|flights|price|pricing|weather|news|hn|hacker news|lookup|check|fetch|scrape|summarize)\b',
    re.IGNORECASE,
)
_HTTP_HINT_RE = re.compile(r'\b(api|http|server|mcp|acp|route|endpoint|rest|webhook)\b', re.IGNORECASE)
_STATE_HINT_RE = re.compile(r'\b(flow|state|gate|cache|restart|hook|idempoten|inhibit|persist|durable)\b', re.IGNORECASE)
_AGENT_HINT_RE = re.compile(r'\b(agent|agentic|llm|model|prompt|psychoscript|trajectory|unbrowse)\b', re.IGNORECASE)


def slugify(text: str, fallback: str = 'contract') -> str:
    clean = re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')[:32].rstrip('-')
    if clean and clean[0].isalnum():
        return clean
    return fallback


def infer_contract_profile(
    claim: str,
    *,
    kind: str | None = None,
    surfaces: Iterable[str] | None = None,
) -> dict:
    """Infer domain kind and real touched surfaces from any original contract claim."""
    if kind is not None and kind not in CONTRACT_KINDS:
        raise ValueError(f'Invalid contract kind: {kind} (choose from {", ".join(CONTRACT_KINDS)})')
    explicit_surfaces = list(dict.fromkeys(surfaces or ()))
    for surface in explicit_surfaces:
        if surface not in CONTRACT_SURFACES:
            raise ValueError(
                f'Invalid contract surface: {surface} (choose from {", ".join(CONTRACT_SURFACES)})'
            )

    has_url = bool(_URL_RE.search(claim))
    has_api_path = bool(_API_PATH_RE.search(claim))
    has_ui_hint = bool(_UI_HINT_RE.search(claim))
    has_build_hint = bool(_BUILD_HINT_RE.search(claim))
    has_monitor_hint = bool(_MONITOR_HINT_RE.search(claim))
    has_write_hint = bool(_WRITE_HINT_RE.search(claim))
    has_research_hint = bool(has_url or _RESEARCH_HINT_RE.search(claim))

    resolved_kind = kind or (
        'build' if has_build_hint
        else 'monitor' if has_monitor_hint
        else 'workflow' if has_write_hint
        else 'research' if has_research_hint
        else 'action'
    )

    if explicit_surfaces:
        return {'kind': resolved_kind, 'surfaces': explicit_surfaces}

    detected: list[str] = []
    if resolved_kind == 'build':
        detected.append('code')
        if has_api_path or _HTTP_HINT_RE.search(claim):
            detected.append('http')
        if has_ui_hint:
            detected.append('ui')
        if _STATE_HINT_RE.search(claim):
            detected.append('stateful')
        if _AGENT_HINT_RE.search(claim):
            detected.append('agent')
        if 'unbrowse' in claim.lower():
            detected.append('unbrowse')
    elif resolved_kind == 'monitor':
        detected.append('http' if (has_api_path and not has_url) else 'unbrowse')
        detected.append('stateful')
        detected.append('agent')
    elif resolved_kind == 'workflow':
        if has_url or 'unbrowse' in claim.lower():
            detected.append('unbrowse')
        if has_api_path:
            detected.append('http')
        detected.extend(['stateful', 'external-write', 'agent'])
    else:
        # research / action / custom: Unbrowse-first + agentic grounding (NO fake build/UI checks!)
        detected.append('http' if (has_api_path and not has_url and 'unbrowse' not in claim.lower()) else 'unbrowse')
        detected.append('agent')
        if has_write_hint:
            detected.append('external-write')

    return {'kind': resolved_kind, 'surfaces': list(dict.fromkeys(detected))}


def derive_witness_plan(
    claim: str,
    *,
    base_name: str | None = None,
    kind: str | None = None,
    surfaces: Iterable[str] | None = None,
    root_id: str | None = None,
) -> dict:
    """Generate chained witness contracts against ANY original contract claim."""
    profile = infer_contract_profile(claim, kind=kind, surfaces=surfaces)
    resolved_kind = profile['kind']
    resolved_surfaces = profile['surfaces']
    surface_set = set(resolved_surfaces)
    prefix = slugify(base_name or claim, fallback='contract')
    url_match = _URL_RE.search(claim)
    target_url = url_match.group(0) if url_match else None
    api_match = _API_PATH_RE.search(claim)
    api_path = api_match.group(0) if api_match else None

    raw_steps: list[dict] = []

    # 1. Source / Foundation
    if 'code' in surface_set:
        raw_steps.append({
            'role': 'source',
            'claim': f'Foundation unit/type check passes in isolation for "{prefix}"',
            'guidance': 'Run fast deterministic unit/typecheck tests covering the changed core logic before higher layers.',
        })
    elif 'unbrowse' in surface_set:
        raw_steps.append({
            'role': 'source',
            'claim': f'Live Unbrowse source/route is reachable and authenticated for "{prefix}"',
            'guidance': 'Verify Unbrowse node/route availability (e.g. unbrowse whoami / route lookup) before running execution checks.',
        })
    elif 'http' in surface_set:
        raw_steps.append({
            'role': 'source',
            'claim': f'Target service health endpoint is reachable before executing "{prefix}"',
            'guidance': 'Verify the live service boots and responds cleanly before endpoint checks.',
        })

    # 2. Execution / Interface
    if 'unbrowse' in surface_set:
        raw_steps.append({
            'role': 'execution',
            'claim': f'Unbrowse executes the real goal{f" on {target_url}" if target_url else ""} and returns non-empty structured data',
            'guidance': 'Run the real Unbrowse route/goal (unbrowse_do or unbrowse_call) and assert structured non-empty fields matching the claim constraints.',
        })
    elif 'http' in surface_set:
        raw_steps.append({
            'role': 'execution',
            'claim': f'Live HTTP/protocol interface ({api_path or "API"}) executes real requests and honors status/payload invariants',
            'guidance': 'Call the real running HTTP/MCP/ACP endpoint and assert status, payload shape, and error handling.',
        })

    # 3. Behavioral / State
    if 'stateful' in surface_set or 'external-write' in surface_set or resolved_kind in {'monitor', 'workflow'}:
        raw_steps.append({
            'role': 'behavioral',
            'claim': f'Multi-step behavioral flow enforces state transitions, idempotency, and fail-closed gates for "{prefix}"',
            'guidance': 'Exercise a >=2-step state sequence (create -> gate/toggle/retry -> recheck/restart) proving no duplicate side-effects and clean inhibition.',
        })

    # 4. Agentic / Trajectory
    if 'agent' in surface_set:
        raw_steps.append({
            'role': 'agentic',
            'claim': f'Agent trajectory uses expected tools, avoids forbidden tools, stays within budget, and grounds its answer in real tool output',
            'guidance': 'Run a real agent turn and assert journal-verified tool selection, budget ceiling, and grounding in concrete returned values (no hallucination).',
        })

    # 5. Surface / UI (ONLY when the contract actually touches a browser/UI surface!)
    if 'ui' in surface_set:
        raw_steps.append({
            'role': 'surface',
            'claim': f'Real browser UI renders and exercises "{prefix}" end-to-end with 0 console/page errors',
            'guidance': 'Open the real running UI in headless Chromium/Playwright, perform the user interaction, and assert rendered DOM state + 0 console/page errors.',
        })

    if not raw_steps:
        raw_steps.append({
            'role': 'execution',
            'claim': f'Executable witness verifies "{claim[:140]}"',
            'guidance': 'Run a real command verifying the contract outcome directly.',
        })

    witnesses: list[dict] = []
    prev_name: str | None = None
    for step in raw_steps:
        role = step['role']
        suggested_name = f'{prefix}-{role}'
        requires = [prev_name] if prev_name else []
        parent_flag = f' --parent {root_id}' if root_id else ''
        req_flags = f' --requires {prev_name} --uses-evidence-from {prev_name}' if prev_name else ''
        declare_hint = (
            f'contract.py declare "{step["claim"]}"'
            f' --name {suggested_name} --role {role}{parent_flag}{req_flags} --test <cmd...>'
        )
        witnesses.append({
            'role': role,
            'layer': ROLE_LABELS[role],
            'suggested_name': suggested_name,
            'requires': requires,
            'uses_evidence_from': list(requires),
            'claim': step['claim'],
            'guidance': step['guidance'],
            'declare_hint': declare_hint,
        })
        prev_name = suggested_name

    return {
        'claim': claim,
        'kind': resolved_kind,
        'surfaces': resolved_surfaces,
        'base_name': prefix,
        'root_id': root_id,
        'witnesses': witnesses,
    }


def infer_witness_role(
    claim: str,
    *,
    name: str | None = None,
    test_cmd: Iterable[str] | None = None,
    explicit_role: str | None = None,
) -> str:
    """Classify a child contract into its verification role."""
    if explicit_role in WITNESS_ROLES:
        return explicit_role
    haystack = ' '.join(
        part for part in [name or '', claim or '', ' '.join(test_cmd or ())] if part
    ).lower()
    if re.search(r'\b(ui|browser|chromium|playwright|dom|frontend|surface)\b', haystack):
        return 'surface'
    if re.search(r'\b(agentic|trajectory|grounding|live-llm|mustcalltools|hallucinat)\b', haystack):
        return 'agentic'
    if re.search(r'\b(behavioral|behavioural|multi-step|workflow|idempoten|restart|gate|stateful)\b', haystack):
        return 'behavioral'
    if re.search(r'\b(api|http|mcp|acp|curl|endpoint|unbrowse|execution|route)\b', haystack):
        return 'execution'
    return 'source'


def check_witness_coverage(plan: dict, children: Iterable[dict]) -> dict:
    """Compare required witness roles from the original contract plan against satisfied children."""
    required_roles = [w['role'] for w in plan.get('witnesses', [])]
    covered_by: dict[str, list[str]] = {}
    for child in children:
        role = infer_witness_role(
            child.get('claim', ''),
            name=child.get('name'),
            test_cmd=child.get('test'),
            explicit_role=child.get('role'),
        )
        covered_by.setdefault(role, []).append(child.get('name') or child.get('id') or 'child')

    covered_roles = [role for role in required_roles if role in covered_by]
    missing_roles = [role for role in required_roles if role not in covered_by]
    extra_roles = [role for role in covered_by if role not in required_roles]
    ok = len(missing_roles) == 0
    if ok:
        summary = f'All {len(required_roles)} generated witness role(s) covered ({", ".join(required_roles)})'
    else:
        summary = (
            f'Missing {len(missing_roles)} generated witness role(s): {", ".join(missing_roles)} '
            f'(covered: {", ".join(covered_roles) or "none"})'
        )
    return {
        'ok': ok,
        'required_roles': required_roles,
        'covered_roles': covered_roles,
        'missing_roles': missing_roles,
        'extra_roles': extra_roles,
        'covered_by': covered_by,
        'summary': summary,
    }


def format_witness_plan(plan: dict, *, enforced: bool = False) -> str:
    root_suffix = f' (against {plan["root_id"]})' if plan.get('root_id') else ''
    mode = 'ENFORCED on root mark' if enforced else 'advisory — pass --enforce-witnesses to gate root mark'
    lines = [
        f'=== GENERATED WITNESS CONTRACTS{root_suffix} ===',
        f'  kind:     {plan["kind"]}  ({mode})',
        f'  surfaces: {", ".join(plan["surfaces"])}',
    ]
    for idx, witness in enumerate(plan['witnesses'], start=1):
        req = f' <- {", ".join(witness["requires"])}' if witness['requires'] else ''
        lines.append(f'  {idx}. [{witness["role"]}] {witness["layer"]}{req}')
        lines.append(f'     claim: {witness["claim"]}')
        lines.append(f'     run:   {witness["declare_hint"]}')
    return '\n'.join(lines)
