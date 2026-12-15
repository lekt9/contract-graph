# Codex Stop checks

## Story: Finish a read-only follow-up without repeating successful checks

### Reuse requires a complete pass for the same request

Each key identifies a session, its worktree, the required contracts and the inputs they checked. Starting another check clears the previous result. An explicit check or an active drive always takes precedence.

```quint
type Key = { session: int, tree: int, scope: int, inputs: int }
type StopCheck = { request: Key, result: Key, current: Key, pending: bool,
                   complete: bool, passed: bool, forced: bool, reuse: bool }

pure val emptyKey: Key = { session: 0, tree: 0, scope: 0, inputs: 0 }
pure val keyValues = Set(emptyKey, { ...emptyKey, session: 1 }, { ...emptyKey, tree: 1 },
                         { ...emptyKey, scope: 1 }, { ...emptyKey, inputs: 1 })
pure val initial: StopCheck =
  { request: emptyKey, result: emptyKey, current: emptyKey, pending: false,
    complete: false, passed: false, forced: false, reuse: false }
pure def requestCheck(s: StopCheck, key: Key): StopCheck =
  { ...initial, request: key, pending: true }
pure def canFinish(s: StopCheck, key: Key, complete: bool, allPassed: bool): bool =
  s.pending
pure def finish(s: StopCheck, key: Key, complete: bool, allPassed: bool): StopCheck =
  { ...s, pending: false, result: key, complete: complete, passed: allPassed }
pure def stop(s: StopCheck, key: Key, explicit: bool, activeDrive: bool): StopCheck =
  { ...s, current: key, forced: explicit or activeDrive,
    reuse: s.complete and s.passed and key == s.request and key == s.result and not(explicit or activeDrive) }

pure def alwaysPending(s: StopCheck): bool = s.pending implies not(s.complete)
pure def alwaysComplete(s: StopCheck): bool = s.reuse implies (s.complete and s.passed and not(s.pending))
pure def alwaysScoped(s: StopCheck): bool =
  s.reuse implies (s.result == s.request and s.current.session == s.request.session and s.current.tree == s.request.tree
    and s.current.scope == s.request.scope and s.current.inputs == s.request.inputs)
pure def alwaysHonorChecks(s: StopCheck): bool = s.forced implies not(s.reuse)
pure def sometimesReuse(s: StopCheck): bool = s.reuse
```
