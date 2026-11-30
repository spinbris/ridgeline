/**
 * CPVIEW-01 stage D: the what-if arithmetic, against a committed sandbox fixture.
 *
 * The fixture (tests/fixtures/cpview01/sandbox_wind.json) is every 5th iteration of the period
 * golden's own sandbox sample, written by scripts/make_sandbox_fixture.py and never hand-edited.
 * Its `engine_delay_working_days` is the engine's own replay, so parity here is the D-4 gate.
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import {
  PARITY_TOLERANCE_DAYS,
  fireMatrix,
  parityGap,
  percentile,
  removalSteps,
  runSample,
  unsupported,
  type Levers,
  type Sandbox,
} from "@/lib/sandbox/cpm";

const FIXTURE = path.resolve(__dirname, "..", "..", "tests", "fixtures", "cpview01", "sandbox_wind.json");
const load = (): Sandbox => JSON.parse(readFileSync(FIXTURE, "utf-8"));

describe("the browser forward pass equals the engine", () => {
  it("on every sample iteration, to 0.01 working day", () => {
    expect(parityGap(load())).toBeLessThanOrEqual(PARITY_TOLERANCE_DAYS);
  });

  it("and the event cost it adds up equals the engine's on every iteration, within rounding", () => {
    const sb = load();
    const cost = runSample(sb, {}).eventCost as number[];
    // The side file rounds each risk's cost to the dollar, so the sum can sit half a dollar per
    // fired risk away from the engine's (also rounded) total. Nothing larger is rounding.
    cost.forEach((c, i) => {
      const fired = sb.risks.filter((r) => r.fired[i] === "1").length;
      expect(Math.abs(c - (sb.engine_event_cost_dollars as number[])[i])).toBeLessThanOrEqual(0.5 * fired + 0.5);
    });
  });
});

describe("the levers act exactly on the run's own draws", () => {
  it("halving a probability fires exactly the iterations whose uniform is below half of it", () => {
    const sb = load();
    const k = sb.risks.findIndex((r) => r.schedule);
    const r = sb.risks[k];
    const half = r.probability / 2;
    const fired = fireMatrix(sb, { [r.risk_id]: { probability: half } })[k];
    r.fire_u_millionths.forEach((u, i) => expect(fired[i]).toBe(u / 1e6 < half));
    // And the untouched risks keep the run's own fire decisions.
    const other = sb.risks.findIndex((x, j) => j !== k);
    expect(fireMatrix(sb, { [r.risk_id]: { probability: half } })[other].map((f) => (f ? "1" : "0")).join("")).toBe(
      sb.risks[other].fired,
    );
  });

  it("the original probability reproduces the run's fire decisions", () => {
    const sb = load();
    const levers: Levers = Object.fromEntries(sb.risks.map((r) => [r.risk_id, { probability: r.probability }]));
    fireMatrix(sb, levers).forEach((row, k) => expect(row.map((f) => (f ? "1" : "0")).join("")).toBe(sb.risks[k].fired));
  });

  it("avoiding every risk leaves no delay and no event cost", () => {
    const sb = load();
    const levers: Levers = Object.fromEntries(sb.risks.map((r) => [r.risk_id, { avoid: true }]));
    const run = runSample(sb, levers);
    expect(Math.max(...run.delayDays)).toBe(0);
    expect(Math.max(...(run.eventCost as number[]))).toBe(0);
  });

  it("a full impact cut is the same as avoiding the risk", () => {
    const sb = load();
    const id = sb.risks.find((r) => r.schedule)!.risk_id;
    expect(runSample(sb, { [id]: { impactCut: 1 } })).toEqual(runSample(sb, { [id]: { avoid: true } }));
  });

  it("cutting impact never lengthens the finish", () => {
    const sb = load();
    const base = runSample(sb, {}).delayDays;
    const id = sb.risks.find((r) => r.schedule)!.risk_id;
    runSample(sb, { [id]: { impactCut: 0.5 } }).delayDays.forEach((d, i) => expect(d).toBeLessThanOrEqual(base[i] + 1e-9));
  });
});

describe("the removal table on the sample", () => {
  it("adds up to the what-if P80 delay, with and without a mitigation", () => {
    const sb = load();
    const first = sb.risks.find((r) => r.schedule)!.risk_id;
    for (const levers of [{}, { [first]: { probability: 0 } }] as Levers[]) {
      const { p80, steps } = removalSteps(sb, levers);
      expect(p80).toBeCloseTo(percentile(runSample(sb, levers).delayDays, 80), 9);
      const sum = steps.reduce((a, s) => a + s.working_days, 0);
      expect(Math.abs(sum - p80)).toBeLessThan(1e-6);
    }
  });
});

describe("a network the page cannot run is refused", () => {
  it("names a non finish-to-start link", () => {
    const sb = load();
    sb.network.link_types = ["FS", "SS"];
    expect(unsupported(sb)).toMatch(/SS links/);
  });
  it("names a lag", () => {
    const sb = load();
    sb.network.lags_hours = [0, 8];
    expect(unsupported(sb)).toMatch(/lags/);
  });
  it("accepts the wind network", () => {
    expect(unsupported(load())).toBeNull();
  });
});
