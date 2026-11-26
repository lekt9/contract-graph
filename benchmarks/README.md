# Daemon vs. vanilla Codex

Run from the repository root with an authenticated Codex CLI.

```sh
python3 benchmarks/compare_codex.py --out .contract-runs/daemon-vs-vanilla.json
python3 benchmarks/compare_codex.py --verify .contract-runs/daemon-vs-vanilla.json
```

Both arms get identical committed fixtures, existing tests, and sandbox settings. Vanilla Codex receives the whole task in one session. The daemon receives a named event, starts a Codex worker for each repairable failure, and records the results before progressing. The experiment covers two repairable dependency chains and one incompatible guarantee. Both patches are scored by an independent check on a fresh copy with additional inputs. The harness records a false pass if an arm claims success and its patch fails that check.

Before running, we expect both arms to handle the two small repairs. The daemon should prevent an impossible chain from finishing green. Extra agent starts may cost more time or tokens. The test suite separately kills and restarts the daemon between checks to measure whether completed work is preserved. This comparison does not measure vanilla Codex session resumption after a crash.

The fixture set is small and synthetic. Use the raw wall times, reported usage, and per-case outcomes as a smoke comparison. They do not establish a general performance advantage.

## First paired run

Codex CLI 0.172.0, implementation `38314a1`. Times sum the individual case durations for each arm. Input tokens include cache reads.

| Measure | Vanilla Codex | Contract daemon |
| --- | ---: | ---: |
| Verified repairs | 2/2 | 2/2 |
| False passes | 0/3 | 0/3 |
| Codex sessions | 3 | 6 |
| Sum of case times | 68.22 s | 132.32 s |
| Input tokens | 1,169,972 | 2,303,654 |
| Uncached input tokens | 120,116 | 195,622 |
| Output tokens | 2,925 | 4,678 |

Both arms left the incompatible case unresolved. The daemon used about twice the elapsed time on these cases and produced per-contract receipts and independently replayable patches. The separate interruption test confirmed that it resumes without rerunning a recorded upstream check. [Per-case measurements](results/daemon-vs-vanilla.json)
