/**
 * CPVIEW-01 stage D: the what-if page, against the committed golden and the committed sandbox
 * fixture (every 5th iteration of the golden run's own sample; scripts/make_sandbox_fixture.py).
 *
 * Certified figures are read from the golden at run time; what-if and baseline figures are
 * computed here by the same pure functions the worker runs, then compared with the page.
 * jsdom has no Worker, so the page runs the worker's handler in place: one code path.
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { goldenPeriod, routeState } from "./setup";
import { PeriodProvider, usePeriodContext } from "@/lib/PeriodContext";
import { PageNav } from "@/components/PageNav";
import { GuidanceStrip } from "@/components/GuidanceStrip";
import { AskBox } from "@/components/AskBox";
import { ASK_CONFIG } from "@/lib/askConfig";
import WhatIfPage from "@/app/what-if/page";
import { evaluate, projectStart, type Levers, type Sandbox } from "@/lib/sandbox/cpm";
import { formatAudMillions, formatLongDate, formatPercent } from "@/lib/formatters";

const FIXTURE = path.resolve(__dirname, "..", "..", "tests", "fixtures", "cpview01", "sandbox_wind.json");
const fixture = (): Sandbox => JSON.parse(readFileSync(FIXTURE, "utf-8"));

/** Serve `sandbox` (or a 404) at the sandbox URL the golden names, over the harness's fetch. */
function serveSandbox(sandbox: Sandbox | null) {
  const name = (goldenPeriod() as any).critical_path.sandbox_file as string;
  const real = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    if (!String(input).endsWith(`/${name}`)) return real(input);
    return sandbox
      ? new Response(JSON.stringify(sandbox), { status: 200 })
      : new Response("not found", { status: 404 });
  }) as typeof fetch;
}

function renderPage() {
  routeState.pathname = "/what-if/";
  return render(
    <PeriodProvider>
      <WhatIfPage />
    </PeriodProvider>,
  );
}

function expected(levers: Levers) {
  const sb = fixture();
  const cp = (goldenPeriod() as any).critical_path;
  return evaluate(sb, levers, projectStart(cp.planned_finish, sb.network.deterministic_finish_working_days));
}

const cell = (testId: string, i: number) =>
  within(screen.getByTestId(testId)).getAllByRole("cell")[i].textContent;

describe("the what-if page", () => {
  it("keeps the banner, the sample note and Reset on screen, and starts at the sample baseline", async () => {
    serveSandbox(fixture());
    const g = goldenPeriod() as any;
    const cp = g.critical_path;
    renderPage();
    await screen.findByTestId("whatif-results");

    expect(screen.getByTestId("whatif-banner").textContent).toContain("What-if, not the certified figure");
    const note = screen.getByTestId("sample-note").textContent ?? "";
    expect(note).toContain(`${fixture().iterations.toLocaleString("en-AU")} of the period run`);
    expect(screen.getByTestId("whatif-reset")).toBeInTheDocument();

    const base = expected({});
    // What-if equals baseline before any lever moves.
    expect(cell("row-p80-finish", 1)).toBe(formatLongDate(base.p80Finish));
    expect(cell("row-p80-finish", 2)).toBe(formatLongDate(base.p80Finish));
    expect(cell("row-p80-delay", 1)).toBe(base.p80DelayDays.toFixed(1));
    expect(cell("row-chance", 1)).toBe(formatPercent(base.chanceOnPlan, 1));
    expect(cell("row-contingency", 1)).toBe(formatAudMillions(base.contingencyP80 as number));
    // The certified column is the golden's own.
    expect(cell("row-p80-finish", 3)).toBe(formatLongDate(cp.p80_finish));
    expect(cell("row-p80-delay", 3)).toBe(cp.p80_delay_working_days.toFixed(1));
    expect(cell("row-chance", 3)).toBe(formatPercent(cp.chance_on_plan, 1));
    expect(cell("row-contingency", 3)).toBe(formatAudMillions(g.integrated.p80_dollars));
  });

  it("dates the sample the engine's way: its plan finish is the golden's", () => {
    const sb = fixture();
    const cp = (goldenPeriod() as any).critical_path;
    const start = projectStart(cp.planned_finish, sb.network.deterministic_finish_working_days);
    const d = new Date(start + Math.floor((sb.network.deterministic_finish_working_days + cp.p80_delay_working_days) * 1.4) * 86_400_000);
    // The golden's P80 finish from its P80 delay, by the same calendar rule.
    expect(d.toISOString().slice(0, 10)).toBe(cp.p80_finish);
  });

  it("halving a probability re-runs on the same draws, and Reset returns to the baseline", async () => {
    serveSandbox(fixture());
    renderPage();
    await screen.findByTestId("whatif-results");
    const sb = fixture();
    const top = (goldenPeriod() as any).critical_path.waterfall.steps[0].risk_id as string;
    const p = sb.risks.find((r) => r.risk_id === top)!.probability;

    fireEvent.click(within(screen.getByTestId(`lever-${top}`)).getAllByRole("button", { name: "Halve" })[0]);
    const want = expected({ [top]: { probability: Math.round(p * 5000) / 10000 } });
    await waitFor(() => expect(cell("row-p80-delay", 1)).toBe(want.p80DelayDays.toFixed(1)));
    expect(cell("row-p80-finish", 1)).toBe(formatLongDate(want.p80Finish));
    expect(cell("row-p80-delay", 2)).toBe(expected({}).p80DelayDays.toFixed(1)); // baseline holds

    fireEvent.click(screen.getByTestId("whatif-reset"));
    await waitFor(() => expect(cell("row-p80-delay", 1)).toBe(expected({}).p80DelayDays.toFixed(1)));
  });

  it("avoiding every risk leaves no delay and no contingency, and an empty removal table", async () => {
    serveSandbox(fixture());
    renderPage();
    await screen.findByTestId("whatif-results");
    for (const r of fixture().risks) fireEvent.click(screen.getByRole("checkbox", { name: `Avoid ${r.risk_id}` }));
    await waitFor(() => expect(cell("row-p80-delay", 1)).toBe("0.0"));
    expect(cell("row-contingency", 1)).toBe(formatAudMillions(0));
    expect(within(screen.getByTestId("removal-table")).getAllByRole("row")).toHaveLength(1);
  });

  it("prints a removal table whose steps add to the what-if P80 delay", async () => {
    serveSandbox(fixture());
    renderPage();
    const table = await screen.findByTestId("removal-table");
    const w = expected({}).waterfall;
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(w.steps.length);
    const printed = rows.reduce((a, r) => a + Number(within(r).getAllByRole("cell")[3].textContent), 0);
    expect(Math.abs(printed - w.p80_delay_working_days)).toBeLessThanOrEqual(0.05 * rows.length);
  });

  it("refuses a network it cannot run, and says why, with the banner still up", async () => {
    const sb = fixture();
    sb.network.link_types = ["FS", "SS"];
    serveSandbox(sb);
    renderPage();
    const na = await screen.findByTestId("whatif-not-available");
    expect(na.textContent).toMatch(/SS links/);
    expect(screen.queryByTestId("whatif-results")).toBeNull();
    expect(screen.getByTestId("whatif-banner")).toBeInTheDocument();
  });

  it("refuses a sample that does not match the engine", async () => {
    const sb = fixture();
    sb.engine_delay_working_days = sb.engine_delay_working_days.map((d) => d + 0.5);
    serveSandbox(sb);
    renderPage();
    expect((await screen.findByTestId("whatif-not-available")).textContent).toMatch(/differs from the engine/);
  });

  it("says it is not available when the sample cannot be loaded", async () => {
    serveSandbox(null);
    renderPage();
    expect((await screen.findByTestId("whatif-not-available")).textContent).toMatch(/could not be loaded/);
  });
});

/** Marks the moment the period has loaded, so an absent Ask box is absent for its own reason. */
function Loaded() {
  const { status } = usePeriodContext();
  return status.kind === "ready" ? <span data-testid="loaded" /> : null;
}

describe("the what-if page in the app's chrome", () => {
  it.each(["/what-if", "/what-if/"])("marks tab 6 active and shows its guidance at %s", (p) => {
    routeState.pathname = p;
    render(
      <>
        <PageNav />
        <GuidanceStrip />
      </>,
    );
    expect(screen.getByRole("link", { current: "page" }).textContent).toBe("6. What if");
    expect(screen.getByText("What this page shows")).toBeInTheDocument();
  });

  it.each(["/what-if", "/what-if/"])("has no Ask box at %s, which the schedule page keeps", async (p) => {
    const on = { ...ASK_CONFIG, enabled: true };
    routeState.pathname = "/schedule/";
    const { unmount } = render(
      <PeriodProvider>
        <AskBox config={on} />
      </PeriodProvider>,
    );
    expect(await screen.findByText("Ask about these figures")).toBeInTheDocument();
    unmount();

    routeState.pathname = p;
    render(
      <PeriodProvider>
        <AskBox config={on} />
        <Loaded />
      </PeriodProvider>,
    );
    await screen.findByTestId("loaded");
    expect(screen.queryByText("Ask about these figures")).toBeNull();
  });
});
