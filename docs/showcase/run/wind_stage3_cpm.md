# Tropic Ridge Wind Farm - Stage 3 CPM-Replay

CPM-replay over the 176-activity WTG schedule, 100,000 iterations, seed 42. **Pure-MC (AACE 65R-11 Mode-independent) basis: apply_mode_multipliers=False** - every Time-Impact risk injects its full sampled PERT delay and the CPM decides what reaches the finish date. Each schedule risk is auto-mapped to a single gating activity, and this is the same run as the integrated headline: one fire decision per risk, shared with the cost arm.

> **What the CPM replay contributes on this schedule, measured on this run.** The plain sum of the injected delays averages 95.2 working days; the CPM replay of the same draws averages 70.1. The two agree on 21% of iterations. The difference is delay the network absorbs: risks gating activities with planned float, or on a parallel path that does not set the finish. Gates with planned float: WT-021 (19 working days), WT-022 (19 working days), WT-026 (19 working days), WT-027 (19 working days), WT-028 (19 working days).

> **And the schedule's own shape flatters it.** This is a synthetic network: it carries no milestones and only finish-to-start logic with no lags, so it has far fewer convergence points than a real programme of the same scope. At a convergence point a successor waits for the *latest* of its predecessors, so a realistically logicked schedule would carry more merge bias than this one - which means the finish distribution above is, if anything, mildly optimistic.

## Project-finish P-bands (working days from project start)

| Metric | Project finish (working days) |
|---|---|
| MEAN | 375.1 |
| P50 | 372.1 |
| P80 | 404.9 |
| P90 | 423.0 |
| P95 | 438.7 |

## Schedule risks -> activities bound

| Risk | Activities bound |
|---|---|
| WT-001 | 11 |
| WT-002 | 1 |
| WT-003 | 1 |
| WT-008 | 11 |
| WT-009 | 1 |
| WT-012 | 1 |
| WT-020 | 10 |
| WT-021 | 1 |
| WT-022 | 1 |
| WT-024 | 1 |
| WT-026 | 1 |
| WT-027 | 1 |
| WT-028 | 1 |
| WT-031 | 11 |
| WT-032 | 10 |

## Deterministic critical path (first 20 activities)

- 1001
- 1002
- 1003
- 1004
- 1005
- 1006
- 1007
- 1008
- 1009
- 1010
- 1011
- 1012
- 1013
- 1014
- 1015
- 1026
- 1027
- 1028
- 1029
- 1030

## Top activities by criticality index

| Activity | Criticality |
|---|---|
| 1001 | 1.000 |
| 1002 | 1.000 |
| 1003 | 1.000 |
| 1004 | 1.000 |
| 1005 | 1.000 |
| 1006 | 1.000 |
| 1026 | 1.000 |
| 1027 | 1.000 |
| 1028 | 1.000 |
| 1029 | 1.000 |
| 1030 | 1.000 |
| 1031 | 1.000 |
| 1032 | 1.000 |
| 1033 | 1.000 |
| 1034 | 1.000 |
