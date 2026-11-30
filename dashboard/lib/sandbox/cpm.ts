/**
 * The what-if sandbox's arithmetic (CPVIEW-01 stage D). Pure functions, no DOM, so the worker
 * and the tests share one copy.
 *
 * Rule (D-4): the app computes figures only on the labelled what-if page,
 * from the period's sandbox sample, after `parity` shows this forward pass equals the engine's
 * delay on every sample iteration. Everything else in the app formats the period JSON only.
 *
 * The engine's replay (src/am/critical_path_views.EventReplay, src/sra/cpm/cpm_kernel.forward_pass):
 * - duration = max(0, base hours + sum of each fired risk's applied hours on that activity);
 * - ES = max(project start, max over predecessors of EF) for finish-to-start, zero lag;
 * - finish = max EF; delay = max(0, finish / hours per day - deterministic finish days).
 * The engine works in float32 and this in float64; parity is held to 0.01 working day.
 */

export interface SandboxActivity {
  id: string;
  name: string;
  section: string | null;
  duration_hours: number;
  predecessors: string[];
}

export interface SandboxRisk {
  risk_id: string;
  probability: number;
  fire_u_millionths: number[];
  fired: string;
  severity_u_millionths: number[];
  cost_when_fired: number[];
  schedule?: { activity_ids: string[]; hours_when_fired: number[][] };
}

export interface Sandbox {
  kind: string;
  not_certified: boolean;
  basis: string;
  period: { period_end_date: string; project_key: string; period_file: string | null };
  iterations: number;
  of_iterations: number;
  network: {
    hours_per_day: number;
    project_start_hours: number;
    deterministic_finish_working_days: number;
    link_types: string[];
    lags_hours: number[];
    activities: SandboxActivity[];
  };
  risks: SandboxRisk[];
  engine_delay_working_days: number[];
  engine_event_cost_dollars?: number[];
  day_rate: number | null;
  cost_unavailable?: string;
}

/** One risk's lever. `probability` is the new chance (0-1); `impactCut` the share removed (0-1). */
export interface Lever {
  avoid?: boolean;
  probability?: number;
  impactCut?: number;
}
export type Levers = Record<string, Lever>;

/** Why a sample cannot be run here, or null when it can. Fail closed, never approximate. */
export function unsupported(sb: Sandbox): string | null {
  const links = sb.network.link_types.filter((l) => l !== "FS");
  if (links.length) return `the schedule uses ${links.join(", ")} links, which the what-if page does not run`;
  if (sb.network.lags_hours.some((l) => l !== 0)) return "the schedule uses lags, which the what-if page does not run";
  return null;
}

/**
 * The network and the risks' per-activity hours, indexed once. The removal table re-runs the
 * sample about a hundred times, so nothing here is rebuilt per run.
 */
export interface Prepared {
  sb: Sandbox;
  order: Int32Array;
  predStart: Int32Array;
  predIdx: Int32Array;
  baseHours: Float64Array;
  /** Per risk index: the activity columns it lands on, and hours[column][iteration]. */
  sched: ({ cols: Int32Array; hours: Float64Array[] } | null)[];
}

const cache = new WeakMap<Sandbox, Prepared>();

/** Index the sample once; throws on an unknown predecessor or a cycle. */
export function prepare(sb: Sandbox): Prepared {
  const hit = cache.get(sb);
  if (hit) return hit;
  const acts = sb.network.activities;
  const index = new Map(acts.map((a, i) => [a.id, i]));
  const preds = acts.map((a) =>
    a.predecessors.map((p) => {
      const i = index.get(p);
      if (i === undefined) throw new Error(`activity ${a.id} names unknown predecessor ${p}`);
      return i;
    }),
  );
  const indeg = preds.map((p) => p.length);
  const succ: number[][] = acts.map(() => []);
  preds.forEach((ps, j) => ps.forEach((p) => succ[p].push(j)));
  const queue = indeg.map((d, i) => (d === 0 ? i : -1)).filter((i) => i >= 0);
  const order: number[] = [];
  for (let q = 0; q < queue.length; q++) {
    const i = queue[q];
    order.push(i);
    for (const s of succ[i]) if (--indeg[s] === 0) queue.push(s);
  }
  if (order.length !== acts.length) throw new Error("the schedule network has a cycle");
  const predStart = new Int32Array(acts.length + 1);
  preds.forEach((p, j) => (predStart[j + 1] = predStart[j] + p.length));
  const predIdx = Int32Array.from(preds.flat());
  const sched = sb.risks.map((r) => {
    if (!r.schedule) return null;
    return {
      cols: Int32Array.from(r.schedule.activity_ids, (id) => {
        const i = index.get(id);
        if (i === undefined) throw new Error(`risk ${r.risk_id} names unknown activity ${id}`);
        return i;
      }),
      hours: r.schedule.hours_when_fired.map((h) => Float64Array.from(h)),
    };
  });
  const out: Prepared = {
    sb,
    order: Int32Array.from(order),
    predStart,
    predIdx,
    baseHours: Float64Array.from(acts, (a) => a.duration_hours),
    sched,
  };
  cache.set(sb, out);
  return out;
}

/** Per risk, per iteration: does it fire under the levers? Exact on the kept uniforms. */
export function fireMatrix(sb: Sandbox, levers: Levers): boolean[][] {
  return sb.risks.map((r) => {
    const lv = levers[r.risk_id];
    if (lv?.avoid) return r.fire_u_millionths.map(() => false);
    if (lv?.probability !== undefined) {
      // Stored as floor(u * 1e6), so u < p  <=>  floor(u * 1e6) < p * 1e6 for p to 6 places.
      const cut = Math.round(lv.probability * 1e6);
      return r.fire_u_millionths.map((u) => u < cut);
    }
    return Array.from(r.fired, (c) => c === "1");
  });
}

export interface SandboxRun {
  /** Finish in working days from the project start, per iteration. */
  finishDays: number[];
  /** max(0, finish - deterministic finish), per iteration: the engine's delay. */
  delayDays: number[];
  /** Event cost per iteration, or null when the sample carries none. */
  eventCost: number[] | null;
}

/** Re-run every sample iteration under `levers` (optionally with whole risks removed). */
export function runSample(sb: Sandbox, levers: Levers, removed: Set<string> = new Set()): SandboxRun {
  const pr = prepare(sb);
  const nAct = pr.baseHours.length;
  const n = sb.iterations;
  const fire = fireMatrix(sb, levers);
  const hpd = sb.network.hours_per_day;
  const start = sb.network.project_start_hours;
  const det = sb.network.deterministic_finish_working_days;
  const withCost = sb.engine_event_cost_dollars !== undefined && !sb.cost_unavailable;

  const live: { fire: boolean[]; scale: number; cols: Int32Array; hours: Float64Array[] }[] = [];
  sb.risks.forEach((r, k) => {
    const s = pr.sched[k];
    if (!s || removed.has(r.risk_id)) return;
    live.push({ fire: fire[k], scale: 1 - (levers[r.risk_id]?.impactCut ?? 0), ...s });
  });

  const finishDays = new Array<number>(n);
  const delayDays = new Array<number>(n);
  const dur = new Float64Array(nAct);
  const ef = new Float64Array(nAct);
  const { order, predStart, predIdx } = pr;
  for (let i = 0; i < n; i++) {
    dur.set(pr.baseHours);
    for (const s of live) {
      if (!s.fire[i]) continue;
      for (let c = 0; c < s.cols.length; c++) dur[s.cols[c]] += s.hours[c][i] * s.scale;
    }
    let finish = 0;
    for (let o = 0; o < nAct; o++) {
      const j = order[o];
      let es = start;
      for (let q = predStart[j]; q < predStart[j + 1]; q++) if (ef[predIdx[q]] > es) es = ef[predIdx[q]];
      ef[j] = es + (dur[j] > 0 ? dur[j] : 0);
      if (ef[j] > finish) finish = ef[j];
    }
    finishDays[i] = finish / hpd;
    delayDays[i] = Math.max(0, finishDays[i] - det);
  }
  let eventCost: number[] | null = null;
  if (withCost) {
    const cost = new Array<number>(n).fill(0);
    sb.risks.forEach((r, k) => {
      if (removed.has(r.risk_id)) return;
      const scale = 1 - (levers[r.risk_id]?.impactCut ?? 0);
      for (let i = 0; i < n; i++) if (fire[k][i]) cost[i] += r.cost_when_fired[i] * scale;
    });
    eventCost = cost;
  }
  return { finishDays, delayDays, eventCost };
}

/** The P-th percentile, linear between order statistics (numpy's default), as the engine uses. */
export function percentile(values: number[], p: number): number {
  const v = Float64Array.from(values).sort(); // typed arrays sort numerically
  if (!v.length) return NaN;
  const h = (v.length - 1) * (p / 100);
  const lo = Math.floor(h);
  const hi = Math.ceil(h);
  return v[lo] + (v[hi] - v[lo]) * (h - lo);
}

/** Largest gap, in working days, between this forward pass and the engine on the sample. */
export function parityGap(sb: Sandbox): number {
  const mine = runSample(sb, {}).delayDays;
  let worst = 0;
  mine.forEach((d, i) => {
    worst = Math.max(worst, Math.abs(d - sb.engine_delay_working_days[i]));
  });
  return worst;
}

export const PARITY_TOLERANCE_DAYS = 0.01;

export interface RemovalStep {
  step: number;
  risk_id: string;
  working_days: number;
  share_of_total: number;
  p80_after_working_days: number;
}

/** Greedy sequential removal at P80 under the levers: the engine's A3 rule, on the sample. */
export function removalSteps(sb: Sandbox, levers: Levers): { p80: number; steps: RemovalStep[]; absorbed: string[] } {
  const p80 = percentile(runSample(sb, levers).delayDays, 80);
  const live = sb.risks
    .filter((r) => r.schedule && !levers[r.risk_id]?.avoid)
    .map((r) => r.risk_id);
  const removed = new Set<string>();
  let current = p80;
  const steps: RemovalStep[] = [];
  while (current > 1e-9) {
    let best: { id: string; after: number } | null = null;
    for (const id of live) {
      if (removed.has(id)) continue;
      const trial = new Set(removed);
      trial.add(id);
      const after = percentile(runSample(sb, levers, trial).delayDays, 80);
      if (!best || after < best.after - 1e-9) best = { id, after };
    }
    if (!best || current - best.after <= 1e-9) break;
    removed.add(best.id);
    steps.push({
      step: steps.length + 1,
      risk_id: best.id,
      working_days: current - best.after,
      share_of_total: p80 > 0 ? (current - best.after) / p80 : 0,
      p80_after_working_days: best.after,
    });
    current = best.after;
  }
  return { p80, steps, absorbed: live.filter((id) => !removed.has(id)) };
}

// ---------------------------------------------------------------------------------------------
// Dates. The engine turns working days into dates by a 5-in-7 rule from the project start
// (src/am/json_writer._working_days_to_calendar_date: start + floor(wd * 7 / 5) calendar days).
// The period JSON carries no project start, but its plan finish is that rule applied to the
// deterministic finish, so the start is recovered exactly from the two.
// ---------------------------------------------------------------------------------------------

const DAY_MS = 86_400_000;
const CAL_PER_WORKING = 7 / 5;

function isoTs(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  return Date.UTC(y, m - 1, d);
}

/** The project start, from the period's plan finish and the sample's deterministic finish. */
export function projectStart(plannedFinish: string, deterministicFinishDays: number): number {
  return isoTs(plannedFinish) - Math.floor(deterministicFinishDays * CAL_PER_WORKING) * DAY_MS;
}

/** A finish in working days as the engine's calendar date (ISO). */
export function workingDaysToDate(startTs: number, workingDays: number): string {
  return new Date(startTs + Math.floor(workingDays * CAL_PER_WORKING) * DAY_MS).toISOString().slice(0, 10);
}

/** 21 points, 0% to 100%, as `distribution.s_curve_points` is built. */
export function finishCurve(finishDays: number[], startTs: number): { date: string; cumulative_prob: number }[] {
  return Array.from({ length: 21 }, (_, k) => ({
    date: workingDaysToDate(startTs, percentile(finishDays, k * 5)),
    cumulative_prob: Math.round(k * 5) / 100,
  }));
}

/** Event-risk contingency per iteration: event cost plus delay at the day rate, as `integrated`. */
export function contingency(run: SandboxRun, dayRate: number | null): number[] | null {
  if (!run.eventCost || dayRate === null) return null;
  return run.eventCost.map((c, i) => c + run.delayDays[i] * dayRate);
}

// ---------------------------------------------------------------------------------------------
// One what-if: everything the page shows, from one set of levers.
// ---------------------------------------------------------------------------------------------

export interface WhatIf {
  p50Finish: string;
  p80Finish: string;
  p80DelayDays: number;
  chanceOnPlan: number;
  /** P80 of event cost plus delay at the day rate; null when the sample carries no cost. */
  contingencyP80: number | null;
  curve: { date: string; cumulative_prob: number }[];
  waterfall: { p_level: number; p80_delay_working_days: number; steps: RemovalStep[]; absorbed: string[] };
}

export function evaluate(sb: Sandbox, levers: Levers, startTs: number): WhatIf {
  const run = runSample(sb, levers);
  const cont = contingency(run, sb.day_rate);
  const w = removalSteps(sb, levers);
  return {
    p50Finish: workingDaysToDate(startTs, percentile(run.finishDays, 50)),
    p80Finish: workingDaysToDate(startTs, percentile(run.finishDays, 80)),
    p80DelayDays: percentile(run.delayDays, 80),
    chanceOnPlan: run.delayDays.filter((d) => d <= 0).length / run.delayDays.length,
    contingencyP80: cont ? percentile(cont, 80) : null,
    curve: finishCurve(run.finishDays, startTs),
    waterfall: { p_level: 80, p80_delay_working_days: w.p80, steps: w.steps, absorbed: w.absorbed },
  };
}

/** Why this sample must not be run (unsupported network, or no parity with the engine), or null. */
export function refusal(sb: Sandbox): string | null {
  const why = unsupported(sb);
  if (why) return why;
  if (sb.engine_delay_working_days.length !== sb.iterations) return "the sample is incomplete";
  const gap = parityGap(sb);
  if (!(gap <= PARITY_TOLERANCE_DAYS)) {
    return `this page's re-run of the schedule differs from the engine's by up to ${gap.toFixed(2)} working days on the sample, more than the ${PARITY_TOLERANCE_DAYS} allowed`;
  }
  return null;
}
