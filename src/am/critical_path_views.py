"""CPVIEW-01 stage A: what the critical path views need, computed once by the engine.

Three answers for the PM's schedule page, all on the period run's own draws (event risk only,
the headline's basis; Director decision 2, 10/11/2026):

* **Which way it goes late** (A2): each iteration's driving chain is traced back from the finish,
  and iterations are grouped by where that chain first leaves the deterministic critical path
  (named by the schedule's own WBS) and by the risk that put the most delay on it.
* **What the schedule contingency is made of** (A3): Hulett's sequential removal at P80. At each
  step the risk whose removal cuts the P80 delay most is removed. The steps sum to the whole P80
  delay by construction.
* **The sandbox sample** (A4): a seeded subsample of the run's iterations, with the uniforms and
  the network the browser needs to re-run the critical path. It is a side file, never the
  certified record.

Everything here is a replay of the run, so it starts by proving it is one: :class:`EventReplay`
rebuilds the run's durations from its own fire decisions and severity uniforms, re-runs the
engine's forward pass, and refuses to go on unless every iteration's finish equals the run's
(:meth:`EventReplay.check_reproduces`). Nothing here draws a number the run did not draw.

Pure data in, pure data out (hard invariant 9): numpy and dicts, working days from the project
start; the period JSON writer turns them into dates.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from src.sra.cpm.cpm_kernel import _build_id_to_idx, _build_predecessor_index, forward_pass
from src.sra.cpm.risk_injection import apply_to_durations, sample_risk_deltas

logger = logging.getLogger(__name__)

#: How many driving-path groups the period JSON names; the rest are rolled into "other".
#: A presentation choice (the wireframe showed five), disclosed in the block as ``top_n``.
TOP_GROUPS = 5

#: A risk is listed against a group when it adds delay on that group's driving chain in at least
#: this share of the group's iterations. Presentation threshold, disclosed as ``share_floor``;
#: the wireframe used 35% and Steve read the views at that setting (10/11/2026).
GROUP_RISK_SHARE_FLOOR = 0.35

#: A WBS section is drawn as part of a group's path when the group's driving chain passes
#: through it in at least this share of the group's iterations.
PATH_SECTION_SHARE_FLOOR = 0.5

#: The P-level the waterfall decomposes (invariant 8: P80 primary).
WATERFALL_P_LEVEL = 80

#: Iterations retained for the what-if sandbox (plan A4). Large enough that a P80 on it is
#: within about a working day of the full run's on the wind showcase, small enough for a phone.
SANDBOX_ITERATIONS = 5_000

#: Iterations per forward-pass chunk: bounds the (chunk, n_activities) working arrays.
_CHUNK = 10_000

#: Label for iterations whose driving chain never leaves the deterministic critical path.
ON_DETERMINISTIC_PATH = "Deterministic critical path"


class ReplayMismatch(RuntimeError):
    """The replay did not reproduce the run, so nothing built on it can be trusted."""


# ---------------------------------------------------------------------------
# The replay
# ---------------------------------------------------------------------------

@dataclass
class EventReplay:
    """The period run's schedule arm, held so it can be replayed under any fire mask.

    Each driver's delta when it fires is computed once by the engine's own
    :func:`~src.sra.cpm.risk_injection.sample_risk_deltas` (fire mask all true, the run's
    severity column), and kept only on the columns it touches. A replay adds them back in the
    driver order the engine adds them, so the float32 sums are the engine's own.
    """

    graph: Any
    activity_ids: tuple[str, ...]
    base_hours: np.ndarray            # (n_act,) float64
    precision: str
    project_start_hours: float
    hours_per_day: float
    deterministic_finish_days: float
    risk_ids: tuple[str, ...]
    risk_cols: list[np.ndarray]       # per risk: the activity columns it moves
    risk_values: list[np.ndarray]     # per risk: (n_iter, len(cols)) delta hours when fired
    fire_mask: np.ndarray             # (n_iter, n_risks) bool, the run's own
    n_iter: int

    @classmethod
    def from_conditional_result(cls, cond_result: Any,
                                deterministic_finish_days: float) -> "EventReplay":
        r = cond_result
        if r.schedule_graph is None or r.schedule_mc_config is None or not r.pinned_drivers:
            raise ValueError("this conditional run carries no replay inputs")
        cfg = r.schedule_mc_config
        graph = r.schedule_graph
        drivers = dict(r.pinned_drivers)
        mode = r.config_summary.get("criticality_measurement_mode", "both")
        # The primary pass's multiplier rule, as run_schedule_mc applies it (SR15, SR10.A).
        if not cfg.apply_mode_multipliers or mode == "mode_independent":
            override: float | None = 1.0
        else:
            override = None
        n_iter = int(cfg.n_iter)
        fire_mask = np.asarray(r.fire_mask, dtype=bool)
        if fire_mask.shape != (n_iter, len(drivers)):
            raise ValueError(f"fire mask {fire_mask.shape} does not match ({n_iter}, "
                             f"{len(drivers)})")
        all_fire = np.ones((n_iter, 1), dtype=bool)
        cols: list[np.ndarray] = []
        values: list[np.ndarray] = []
        for rid, driver in drivers.items():
            sev = np.asarray(r.severity_uniforms_by_risk_id[rid])[:, None]
            full = sample_risk_deltas(
                {rid: driver}, graph, n_iter=n_iter, rng=np.random.default_rng(0),
                severity_uniform=sev, precision=cfg.precision,
                mode_multiplier_override=override, mode_multipliers=cfg.mode_multipliers,
                fire_mask=all_fire)
            touched = np.flatnonzero(np.any(full != 0, axis=0))
            cols.append(touched)
            values.append(np.ascontiguousarray(full[:, touched]))
        activity_ids = tuple(graph.topo_order)
        base = np.asarray([graph.activities[a].original_duration_hours for a in activity_ids],
                          dtype=np.float64)
        return cls(
            graph=graph, activity_ids=activity_ids, base_hours=base, precision=cfg.precision,
            project_start_hours=float(cfg.project_start_hours),
            hours_per_day=float(graph.project_default_calendar.working_hours_per_day),
            deterministic_finish_days=float(deterministic_finish_days),
            risk_ids=tuple(drivers.keys()), risk_cols=cols, risk_values=values,
            fire_mask=fire_mask, n_iter=n_iter)

    # -- core passes ------------------------------------------------------

    def _durations(self, mask: np.ndarray, rows: slice) -> np.ndarray:
        dt = np.dtype(self.precision)
        n = rows.stop - rows.start
        deltas = np.zeros((n, len(self.activity_ids)), dtype=dt)
        zero = dt.type(0.0)
        for k in range(len(self.risk_ids)):
            cols = self.risk_cols[k]
            if cols.size == 0:
                continue
            fired = mask[rows, k]
            vals = self.risk_values[k][rows]
            for j, c in enumerate(cols):
                deltas[:, c] += np.where(fired, vals[:, j], zero).astype(dt, copy=False)
        return apply_to_durations(self.base_hours, deltas, precision=self.precision)

    def _forward(self, durations: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return forward_pass(durations, self.graph, self.graph.project_default_calendar,
                            precision=self.precision, project_start=self.project_start_hours)

    def _chunks(self):
        for start in range(0, self.n_iter, _CHUNK):
            yield slice(start, min(start + _CHUNK, self.n_iter))

    def finish_days(self, mask: np.ndarray | None = None) -> np.ndarray:
        """Project finish in working days, as the engine reports it, under ``mask``."""
        mask = self.fire_mask if mask is None else np.asarray(mask, dtype=bool)
        dt = np.dtype(self.precision)
        out = np.empty(self.n_iter, dtype=dt)
        for rows in self._chunks():
            _, ef = self._forward(self._durations(mask, rows))
            out[rows] = (ef.max(axis=1) / dt.type(self.hours_per_day)).astype(dt, copy=False)
        return out

    def delay_days(self, mask: np.ndarray | None = None) -> np.ndarray:
        """Delay past the zero-risk finish, floored at zero: the period route's own delay."""
        return np.maximum(np.asarray(self.finish_days(mask), dtype=float)
                          - self.deterministic_finish_days, 0.0)

    def check_reproduces(self, run_finish_days: np.ndarray) -> None:
        """Refuse to go on unless the replay equals the run, iteration by iteration, exactly."""
        mine = self.finish_days()
        theirs = np.asarray(run_finish_days)
        if mine.shape != theirs.shape or not np.array_equal(mine, theirs.astype(mine.dtype)):
            bad = int(np.sum(mine != theirs.astype(mine.dtype))) if mine.shape == theirs.shape \
                else -1
            raise ReplayMismatch(
                f"the critical path replay does not reproduce the run ({bad} of {self.n_iter} "
                f"iterations differ); its groups and waterfall would describe another run")

    # -- the driving chain ------------------------------------------------

    def applied_hours(self, rows: slice) -> np.ndarray:
        """(rows, n_risks): each risk's applied delta on its own columns, summed, run's mask."""
        n = rows.stop - rows.start
        out = np.zeros((n, len(self.risk_ids)), dtype=np.float64)
        for k in range(len(self.risk_ids)):
            if self.risk_cols[k].size:
                v = self.risk_values[k][rows].astype(np.float64).sum(axis=1)
                out[:, k] = np.where(self.fire_mask[rows, k], v, 0.0)
        return out

    def driving_chains(self, prefer: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Per iteration: which activities lie on the chain that set the finish.

        Traced back from the activity with the latest early finish. At each activity the driving
        predecessor is the link whose implied start is latest; on an exact tie the one in
        ``prefer`` (the deterministic critical path) wins, then the first in the schedule.

        Returns ``(on_chain (n_iter, n_act) bool, ES (n_iter, n_act) float32, EF ...)``.
        """
        n_act = len(self.activity_ids)
        id_to_idx = _build_id_to_idx(self.graph)
        preds = _build_predecessor_index(self.graph, id_to_idx)
        dt = np.dtype(self.precision)
        on_chain = np.zeros((self.n_iter, n_act), dtype=bool)
        es_all = np.empty((self.n_iter, n_act), dtype=dt)
        ef_all = np.empty((self.n_iter, n_act), dtype=dt)
        for rows in self._chunks():
            dur = self._durations(self.fire_mask, rows)
            es, ef = self._forward(dur)
            es_all[rows], ef_all[rows] = es, ef
            n = rows.stop - rows.start
            cur = np.argmax(ef, axis=1)            # first activity with the latest finish
            alive = np.ones(n, dtype=bool)
            idx = np.arange(n)
            chain = on_chain[rows]
            for _ in range(n_act):
                if not alive.any():
                    break
                chain[idx[alive], cur[alive]] = True
                nxt = cur.copy()
                for a in np.unique(cur[alive]):
                    sel = alive & (cur == a)
                    links = preds[a]
                    if not links:
                        alive[sel] = False
                        continue
                    r = idx[sel]
                    cand = np.empty((len(links), r.size), dtype=dt)
                    for k, (p, link_type, lag) in enumerate(links):
                        lag_w = dt.type(lag)
                        if link_type == "FS":
                            cand[k] = ef[r, p] + lag_w
                        elif link_type == "SS":
                            cand[k] = es[r, p] + lag_w
                        elif link_type == "FF":
                            cand[k] = ef[r, p] + lag_w - dur[r, a]
                        else:  # SF
                            cand[k] = es[r, p] + lag_w - dur[r, a]
                    best = cand.max(axis=0)
                    # A start held only by the project start has no driving predecessor.
                    stops = best < es[r, a]
                    tied = cand == best[None, :]
                    pref = np.array([bool(prefer[p]) for p, _, _ in links])[:, None]
                    choice = np.where((tied & pref).any(axis=0),
                                      np.argmax(tied & pref, axis=0), np.argmax(tied, axis=0))
                    pred_idx = np.array([p for p, _, _ in links])
                    nxt[r] = pred_idx[choice]
                    alive[r[stops]] = False
                cur = nxt
            on_chain[rows] = chain
        return on_chain, es_all, ef_all


# ---------------------------------------------------------------------------
# A2: driving-path groups
# ---------------------------------------------------------------------------

def _pct(arr: np.ndarray, p: float) -> float:
    return float(np.percentile(np.asarray(arr, dtype=float), p))


def driving_path_groups(
    replay: EventReplay,
    *,
    deterministic_critical_path: Sequence[str],
    section_of: dict[str, str],
    top_n: int = TOP_GROUPS,
    share_floor: float = GROUP_RISK_SHARE_FLOOR,
) -> dict[str, Any]:
    """Group iterations by the path that set the finish and the risk that drove it.

    ``section_of`` maps activity id to its WBS section name (the schedule's own). A group is the
    pair (first section where the chain leaves the deterministic critical path, or
    :data:`ON_DETERMINISTIC_PATH`; the risk with the largest applied delay among risks whose
    activities lie on the chain, or ``None``). No project literal.
    """
    acts = replay.activity_ids
    n_act = len(acts)
    det = set(deterministic_critical_path)
    on_det = np.array([a in det for a in acts])
    on_chain, es, ef = replay.driving_chains(on_det)

    # First departure, in schedule (topological) order: the first chain activity off the
    # deterministic path. Its section names the path.
    off = on_chain & ~on_det[None, :]
    has_off = off.any(axis=1)
    first_off = np.argmax(off, axis=1)
    sections = np.array([section_of.get(a) or a for a in acts], dtype=object)
    path_name = np.where(has_off, sections[first_off], ON_DETERMINISTIC_PATH)

    # Each risk's delay applied on the chain: its touched columns that are on the chain.
    n_risks = len(replay.risk_ids)
    applied = np.zeros((replay.n_iter, n_risks), dtype=np.float64)
    for k in range(n_risks):
        cols = replay.risk_cols[k]
        if cols.size == 0:
            continue
        v = replay.risk_values[k].astype(np.float64) * on_chain[:, cols]
        applied[:, k] = np.where(replay.fire_mask[:, k], v.sum(axis=1), 0.0)
    applied_days = applied / replay.hours_per_day
    any_applied = applied_days.max(axis=1) > 0
    dominant = np.where(any_applied, np.argmax(applied_days, axis=1), -1)

    delay = np.maximum(ef.max(axis=1).astype(float) / replay.hours_per_day
                       - replay.deterministic_finish_days, 0.0)

    keys: dict[tuple[str, int], list[int]] = {}
    for i, key in enumerate(zip(path_name.tolist(), dominant.tolist())):
        keys.setdefault(key, []).append(i)
    ranked = sorted(keys.items(), key=lambda kv: (-len(kv[1]), kv[0][0], kv[0][1]))

    groups: list[dict[str, Any]] = []
    for rank, ((name, k), ix_list) in enumerate(ranked[:top_n], start=1):
        ix = np.asarray(ix_list)
        chain = on_chain[ix]
        # The path drawn: sections the chain passes through in at least half the group.
        sect_rows = []
        seen: list[str] = []
        for j in range(n_act):
            if chain[:, j].mean() >= PATH_SECTION_SHARE_FLOOR and sections[j] not in seen:
                seen.append(sections[j])
        for s in seen:
            cols = np.array([j for j in range(n_act) if sections[j] == s])
            in_s = chain[:, cols]
            # On the planned path when every activity the group's chain usually uses here is.
            used = cols[in_s.mean(axis=0) >= PATH_SECTION_SHARE_FLOOR]
            # Mean over the group of the chain's start and finish within this section.
            starts = np.where(in_s, es[ix][:, cols], np.inf).min(axis=1)
            finishes = np.where(in_s, ef[ix][:, cols], -np.inf).max(axis=1)
            ok = np.isfinite(starts)
            sect_rows.append({
                "section": s,
                "on_deterministic_path": bool(used.size and on_det[used].all()),
                "start_working_days": round(float(starts[ok].mean()) / replay.hours_per_day, 1),
                "finish_working_days": round(float(finishes[ok].mean()) / replay.hours_per_day, 1),
            })
        risks = []
        for kk, rid in enumerate(replay.risk_ids):
            hit = applied_days[ix, kk] > 0
            share = float(hit.mean())
            if share < share_floor and kk != k:
                continue
            gate_cols = replay.risk_cols[kk]
            # Where it bites: its touched column that lies on the chain most often in the group.
            gate = int(gate_cols[np.argmax(chain[:, gate_cols].sum(axis=0))]) if gate_cols.size \
                else -1
            risks.append({
                "risk_id": rid,
                "drives_group": kk == k,
                "share": round(share, 4),
                "mean_applied_working_days": round(float(applied_days[ix, kk][hit].mean()), 1)
                if hit.any() else 0.0,
                "activity_id": acts[gate] if gate >= 0 else None,
                "activity_name": replay.graph.activities[acts[gate]].name if gate >= 0 else None,
                "bites_at_working_days": round(float(es[ix, gate].mean()) / replay.hours_per_day,
                                               1) if gate >= 0 else None,
            })
        risks.sort(key=lambda r: (not r["drives_group"], -r["share"], r["risk_id"]))
        groups.append({
            "rank": rank,
            "path": name,
            "leaves_deterministic_path": name != ON_DETERMINISTIC_PATH,
            "driving_risk_id": replay.risk_ids[k] if k >= 0 else None,
            "share": round(len(ix) / replay.n_iter, 4),
            "p50_delay_working_days": round(_pct(delay[ix], 50), 1),
            "p90_delay_working_days": round(_pct(delay[ix], 90), 1),
            "sections": sect_rows,
            "risks": risks,
        })
    other = ranked[top_n:]
    planned: list[str] = []
    for j in range(n_act):
        if on_det[j] and sections[j] not in planned:
            planned.append(sections[j])
    return {
        "deterministic_path_sections": planned,
        "groups": groups,
        "other_share": round(sum(len(v) for _, v in other) / replay.n_iter, 4),
        "other_count": len(other),
        "top_n": top_n,
        "share_floor": share_floor,
        "path_section_share_floor": PATH_SECTION_SHARE_FLOOR,
    }


# ---------------------------------------------------------------------------
# A3: sequential removal at P80 (Hulett)
# ---------------------------------------------------------------------------

def sequential_removal(replay: EventReplay, p_level: int = WATERFALL_P_LEVEL) -> dict[str, Any]:
    """Greedy sequential removal: at each step remove the risk that cuts the P-level delay most.

    The steps telescope, so they sum to the whole P-level delay. A tie (common once the delay
    is absorbed) is broken by the larger cut in mean delay, then by register order. Once the
    P-level delay reaches zero, every remaining risk is listed as absorbed at that P-level.
    """
    mask = replay.fire_mask.copy()
    remaining = list(range(len(replay.risk_ids)))
    current = replay.delay_days(mask)
    total = _pct(current, p_level)
    steps: list[dict[str, Any]] = []
    while remaining and _pct(current, p_level) > 0.0:
        before_p = _pct(current, p_level)
        before_mean = float(current.mean())
        best = None
        for k in remaining:
            trial = mask.copy()
            trial[:, k] = False
            d = replay.delay_days(trial)
            score = (before_p - _pct(d, p_level), before_mean - float(d.mean()))
            if best is None or score > best[0]:
                best = (score, k, trial, d)
        (_, _), k, mask, current = best
        remaining.remove(k)
        after = _pct(current, p_level)
        steps.append({
            "step": len(steps) + 1,
            "risk_id": replay.risk_ids[k],
            "working_days": round(before_p - after, 2),
            "share_of_total": round((before_p - after) / total, 4) if total > 0 else 0.0,
            f"p{p_level}_after_working_days": round(after, 2),
        })
    return {
        "p_level": p_level,
        f"p{p_level}_delay_working_days": round(total, 2),
        "steps": steps,
        "absorbed": [replay.risk_ids[k] for k in remaining],
    }


# ---------------------------------------------------------------------------
# A4: the sandbox sample
# ---------------------------------------------------------------------------

def _u6(a: np.ndarray) -> list[int]:
    """Uniforms as millionths: exact enough for u < p' at any probability typed to 4 places."""
    return np.floor(np.asarray(a, dtype=float) * 1e6).astype(np.int64).tolist()


def sandbox_sample(
    replay: EventReplay,
    *,
    sample_rng: np.random.Generator,
    fire_uniforms: dict[str, np.ndarray],
    severity_uniforms: dict[str, np.ndarray],
    priced_risks: Sequence[Any],
    cost_when_fired: dict[str, np.ndarray],
    run_cost_dollars: np.ndarray | None,
    section_of: dict[str, str],
    period: dict[str, Any],
    n: int = SANDBOX_ITERATIONS,
) -> dict[str, Any]:
    """The side file the browser sandbox re-runs: a seeded sample of this run's own draws.

    Holds, for ``n`` iterations chosen by ``sample_rng`` (its own stream, so the run is
    untouched): every priced risk's fire uniform and fire decision, each schedule risk's applied
    delay hours when it fires, each risk's cost when it fires, and the activity network. The
    sample's engine delay is included so the browser can prove its own CPM equals the engine's
    before it shows anything (the stage D parity test).
    """
    n = min(int(n), replay.n_iter)
    rows = np.sort(sample_rng.choice(replay.n_iter, size=n, replace=False))
    acts = replay.activity_ids
    id_to_idx = _build_id_to_idx(replay.graph)
    preds = _build_predecessor_index(replay.graph, id_to_idx)
    links = sorted({lt for p in preds for _, lt, _ in p})
    lags = sorted({float(lag) for p in preds for _, _, lag in p})
    network = {
        "hours_per_day": replay.hours_per_day,
        "project_start_hours": replay.project_start_hours,
        "deterministic_finish_working_days": replay.deterministic_finish_days,
        "link_types": links,
        "lags_hours": lags,
        "activities": [{
            "id": a,
            "name": replay.graph.activities[a].name,
            "section": section_of.get(a),
            "duration_hours": float(replay.base_hours[j]),
            "predecessors": [acts[p] for p, _, _ in preds[j]],
        } for j, a in enumerate(acts)],
    }
    sched_index = {rid: k for k, rid in enumerate(replay.risk_ids)}
    risks = []
    for r in priced_risks:
        rid = str(getattr(r, "risk_id"))
        u = np.asarray(fire_uniforms[rid])[rows]
        entry: dict[str, Any] = {
            "risk_id": rid,
            "probability": float(getattr(r, "probability") or 0.0),
            "fire_u_millionths": _u6(u),
            "fired": "".join("1" if f else "0" for f in (u < float(getattr(r, "probability") or
                                                              0.0))),
            "severity_u_millionths": _u6(np.asarray(severity_uniforms[rid])[rows]),
            "cost_when_fired": np.round(np.asarray(cost_when_fired.get(rid, np.zeros(
                replay.n_iter)), dtype=float)[rows], 0).astype(np.int64).tolist(),
        }
        k = sched_index.get(rid)
        if k is not None:
            cols = replay.risk_cols[k]
            entry["schedule"] = {
                "activity_ids": [acts[c] for c in cols],
                "hours_when_fired": [np.round(replay.risk_values[k][rows, j].astype(float), 2)
                                     .tolist() for j in range(cols.size)],
            }
            # The decision the run made must be the one the uniform gives, or the browser's
            # "u < p" would re-fire a different run.
            if not np.array_equal(u < entry["probability"], replay.fire_mask[rows, k]):
                raise ReplayMismatch(f"{rid}: the fire uniforms do not reproduce the run's "
                                     f"fire decisions")
        risks.append(entry)
    delay = replay.delay_days()[rows]
    out = {
        "kind": "what-if sandbox sample",
        "not_certified": True,
        "basis": "event_only",
        "period": period,
        "iterations": n,
        "of_iterations": replay.n_iter,
        "network": network,
        "risks": risks,
        "engine_delay_working_days": np.round(delay, 4).tolist(),
        "engine_p80_delay_working_days": round(_pct(delay, 80), 2),
    }
    if run_cost_dollars is not None:
        out["engine_event_cost_dollars"] = np.round(np.asarray(run_cost_dollars, dtype=float)
                                                    [rows], 0).astype(np.int64).tolist()
    return out


# ---------------------------------------------------------------------------
# One entry for the period route
# ---------------------------------------------------------------------------

def wbs_sections(xer_tables: dict[str, Any]) -> dict[str, str]:
    """Activity id -> its WBS node's name, from the schedule's own TASK and PROJWBS tables."""
    task = xer_tables.get("TASK")
    wbs = xer_tables.get("PROJWBS")
    if task is None or wbs is None:
        return {}
    names = {str(row["wbs_id"]).strip(): str(row.get("wbs_name") or "").strip()
             for _, row in wbs.iterrows()}
    out = {}
    for _, row in task.iterrows():
        name = names.get(str(row.get("wbs_id")).strip())
        if name:
            out[str(row["task_id"]).strip()] = name
    return out


def build_critical_path_views(
    cond_result: Any,
    *,
    deterministic_finish_days: float,
    xer_tables: dict[str, Any],
) -> tuple[dict[str, Any], EventReplay]:
    """A2 and A3 for one period run, after proving the replay reproduces it.

    Returns the pure-data views (working days) and the replay, which the sandbox reuses.
    """
    replay = EventReplay.from_conditional_result(cond_result, deterministic_finish_days)
    replay.check_reproduces(cond_result.schedule_result.project_finish_days)
    sections = wbs_sections(xer_tables)
    groups = driving_path_groups(
        replay,
        deterministic_critical_path=cond_result.schedule_result.deterministic_critical_path,
        section_of=sections)
    waterfall = sequential_removal(replay)
    delay = replay.delay_days()
    return {
        "basis": "event_only",
        "iterations": replay.n_iter,
        "reproduced": True,
        "chance_on_plan": round(float(np.mean(delay <= 0.0)), 4),
        "p50_delay_working_days": round(_pct(delay, 50), 2),
        "p80_delay_working_days": round(_pct(delay, 80), 2),
        **groups,
        "waterfall": waterfall,
    }, replay


def stage3_replay_inputs(stage3_result: Any, schedule_mc_config: Any) -> Any:
    """A Stage 3 deliverable run, in the shape :func:`build_critical_path_views` reads.

    CPVIEW-01 stage B: the report has no period run, so its Hulett table is computed on its own
    Stage 3 run. The fire record is the cost arm's (SPEC R-10), projected onto the schedule
    drivers by the same :func:`cost_arm_fire_mask` the report's leave-one-out replays with, and
    the zero-risk finish is the run's own deterministic baseline. Nothing is drawn here.
    """
    from types import SimpleNamespace

    from src.integrated.integrated_simulation_stage3 import cost_arm_fire_mask

    r = stage3_result
    ids = tuple(r.risk_drivers.keys())
    return SimpleNamespace(
        schedule_graph=r.schedule_graph,
        schedule_mc_config=schedule_mc_config,
        pinned_drivers=r.risk_drivers,
        severity_uniforms_by_risk_id=r.severity_uniforms_by_risk_id,
        fire_mask=cost_arm_fire_mask(r.cost_result, ids),
        schedule_result=r.schedule_result,
        config_summary=r.config_summary,
    )


def build_report_critical_path_views(stage3_result: Any, schedule_mc_config: Any) -> dict[str, Any]:
    """The report's groups and waterfall on its own Stage 3 run, or why they are withheld.

    Withheld, not raised: a replay that does not reproduce the run must not print a table, but
    the deliverable's other artefacts are still written (D-11).
    """
    baseline = float(stage3_result.config_summary["deterministic_baseline_days"])
    try:
        views, _ = build_critical_path_views(
            stage3_replay_inputs(stage3_result, schedule_mc_config),
            deterministic_finish_days=baseline, xer_tables=stage3_result.xer_tables)
    except ReplayMismatch as exc:
        logger.error("CPVIEW-01 stage B: %s; the report's Hulett table is withheld.", exc)
        return {"reproduced": False, "withheld": str(exc)}
    return views


def build_sandbox(
    replay: EventReplay,
    cond_result: Any,
    *,
    register_path: Any,
    seed: int,
    integrated_result: Any | None,
    xer_tables: dict[str, Any],
    period: dict[str, Any],
    n: int = SANDBOX_ITERATIONS,
) -> dict[str, Any]:
    """A4: the sandbox side file for one period run (its own seeded stream picks the sample).

    Cost when fired is the cost arm's own sampler on the run's severity uniform, checked equal to
    the cost the run priced on every iteration the risk fired. A register the check fails for
    (event chains or cascades re-price after the fire draw) gets no cost in the sandbox, and the
    file says why, rather than a cost the run did not have.
    """
    from src.am.conditional_runner import period_fire_uniforms
    from src.qra_core import _sample_cost_vec
    from src.rng_streams import sandbox_generator
    from src.v5_register_reader import read_risks_v5

    priced, uniforms = period_fire_uniforms(
        risks=read_risks_v5(register_path), pinned_states=cond_result.pinned_states,
        register_path=register_path, n_iter=replay.n_iter, seed=seed)
    ids = [str(getattr(r, "risk_id")) for r in priced]
    fire_u = {rid: uniforms[:, i] for i, rid in enumerate(ids)}
    sev = cond_result.severity_uniforms_by_risk_id
    cost_when_fired: dict[str, np.ndarray] = {}
    cost_note = None
    for r, rid in zip(priced, ids):
        cost_when_fired[rid] = _sample_cost_vec(
            np.asarray(sev[rid]), float(getattr(r, "opt_cost", 0.0) or 0.0),
            float(getattr(r, "ml_cost", 0.0) or 0.0), float(getattr(r, "pess_cost", 0.0) or 0.0),
            str(getattr(r, "distribution", "PERT") or "PERT"))
    run_cost = None
    if integrated_result is not None and integrated_result.per_risk_cost_array is not None:
        run_cost = np.asarray(integrated_result.cost_dollars_array, dtype=float)
        col = {rid: i for i, rid in enumerate(integrated_result.risk_ids_all)}
        for i, (r, rid) in enumerate(zip(priced, ids)):
            fired = uniforms[:, i] < float(getattr(r, "probability") or 0.0)
            j = col.get(rid)
            priced_cost = (np.asarray(integrated_result.per_risk_cost_array)[:, j]
                           if j is not None else None)
            if priced_cost is None or not np.array_equal(
                    np.where(fired, cost_when_fired[rid], 0.0), priced_cost):
                cost_note = (f"{rid}: the cost the run priced is not the risk's own draw on the "
                             f"shared uniforms, so the sandbox carries no cost")
                cost_when_fired = {}
                run_cost = None
                break
    else:
        cost_note = "the period has no integrated cost arm"
        cost_when_fired = {}
    out = sandbox_sample(
        replay, sample_rng=sandbox_generator(seed), fire_uniforms=fire_u,
        severity_uniforms=sev, priced_risks=priced, cost_when_fired=cost_when_fired,
        run_cost_dollars=run_cost, section_of=wbs_sections(xer_tables), period=period, n=n)
    if integrated_result is not None:
        from src.integrated.run_config_contract import require_day_rate
        out["day_rate"] = require_day_rate(integrated_result.day_rate,
                                           caller="critical_path_views.build_sandbox")
    else:
        out["day_rate"] = None
    if cost_note:
        out["cost_unavailable"] = cost_note
    return out
