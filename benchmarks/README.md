# Daemon vs. vanilla Codex

Run from the repository root with an authenticated Codex CLI.

```sh
python3 benchmarks/compare_codex.py --out .contract-runs/daemon-vs-vanilla.json
python3 benchmarks/compare_codex.py --verify .contract-runs/daemon-vs-vanilla.json
```

Both arms get identical committed fixtures, existing tests, and sandbox settings. Vanilla Codex receives the whole task in one session. The daemon receives a named event, starts a Codex worker for each repairable failure, and records the results before progressing. The experiment covers two repairable dependency chains and one incompatible guarantee. Both patches are scored by an independent check on a fresh copy with additional inputs. The harness records a false pass if an arm claims success and its patch fails that check.

Before running, we expect both arms to handle the two small repairs. The daemon should prevent an impossible chain from finishing green. Extra agent starts may cost more time or tokens. The test suite separately kills and restarts the daemon between checks to measure whether completed work is preserved. This comparison does not measure vanilla Codex session resumption after a crash.

The fixture set is small and synthetic. Use the raw wall times, reported usage, and per-case outcomes as a smoke comparison. They do not establish a general performance advantage.
