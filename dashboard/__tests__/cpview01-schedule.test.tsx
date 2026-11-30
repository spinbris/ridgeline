/**
 * CPVIEW-01 stage C: the PM schedule page, against the committed golden.
 *
 * Values are read FROM the golden at run time, never retyped (the render-gate rule): the page
 * must show what the engine emitted, formatted only.
 */
import { describe, expect, it } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";

import { goldenPeriod, routeState } from "./setup";
import { PeriodProvider } from "@/lib/PeriodContext";
import { PageNav } from "@/components/PageNav";
import { GuidanceStrip } from "@/components/GuidanceStrip";
import SchedulePage from "@/app/schedule/page";
import { formatLongDate, formatPercent } from "@/lib/formatters";

function renderPage() {
  routeState.pathname = "/schedule/";
  return render(
    <PeriodProvider>
      <SchedulePage />
    </PeriodProvider>,
  );
}

describe("the schedule page, against the committed golden", () => {
  it("leads with the golden's P80 finish and ties working days to calendar days", async () => {
    const g = goldenPeriod() as any;
    const cp = g.critical_path;
    renderPage();
    await waitFor(() => expect(screen.getByTestId("schedule-p80")).toBeInTheDocument());

    expect(screen.getByTestId("schedule-p80").textContent).toBe(formatLongDate(cp.p80_finish));
    const tie = screen.getByTestId("schedule-tie-line").textContent ?? "";
    expect(tie).toContain(`${cp.p80_delay_working_days.toFixed(0)} working days`);
    expect(tie).toContain(`${g.headline.p80_days_behind_plan} calendar days`);
    expect(tie).toContain(formatLongDate(cp.planned_finish));
    // The page cannot disagree with page 1: one P80 finish.
    expect(cp.p80_finish).toBe(g.headline.p80_finish);
  });

  it("states P50, P80 and the chance on plan as the data gives them", async () => {
    const cp = (goldenPeriod() as any).critical_path;
    renderPage();
    const s = (await screen.findByTestId("finish-summary")).textContent ?? "";
    expect(s).toContain(`${cp.p50_working_days_from_status} working days`);
    expect(s).toContain(`${cp.p80_working_days_from_status} working days`);
    expect(s).toContain(formatPercent(cp.chance_on_plan, 1));
    expect(screen.getByTestId("finish-curve")).toBeInTheDocument();
  });

  it("draws one lane per group with its share, P50 and P90 finish and driving risk", async () => {
    const g = goldenPeriod() as any;
    const cp = g.critical_path;
    renderPage();
    await screen.findByTestId("path-lane-1");
    for (const grp of cp.groups) {
      const lane = screen.getByTestId(`path-lane-${grp.rank}`);
      const text = lane.textContent ?? "";
      expect(text).toContain(`In ${formatPercent(grp.share, 0)} of iterations`);
      expect(text).toContain(formatLongDate(grp.p50_finish));
      expect(text).toContain(formatLongDate(grp.p90_finish));
      if (grp.driving_risk_id) expect(text).toContain(grp.driving_risk_id);
      expect(text).toContain(
        grp.leaves_deterministic_path ? `through ${grp.path}` : "on the planned critical path",
      );
      // Every section is named in the lane's accessible label.
      const svg = within(lane).getByRole("img");
      for (const s of grp.sections) expect(svg.getAttribute("aria-label")).toContain(s.section);
    }
    expect(screen.getByTestId("other-paths").textContent).toContain(String(cp.other_count));
  });

  it("prints the removal table as the data gives it, and its steps add to the P80 delay", async () => {
    const cp = (goldenPeriod() as any).critical_path;
    const wf = cp.waterfall;
    renderPage();
    const table = await screen.findByTestId("removal-table");
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(wf.steps.length);
    let printed = 0;
    rows.forEach((row, i) => {
      const cells = within(row).getAllByRole("cell").map((c) => c.textContent);
      const step = wf.steps[i];
      expect(cells[1]).toBe(step.risk_id);
      expect(cells[3]).toBe(step.working_days.toFixed(1));
      expect(cells[4]).toBe(step.p80_after_working_days.toFixed(1));
      printed += Number(cells[3]);
    });
    // Each printed step is rounded to 0.1, so the printed sum is within 0.05 a step of the delay.
    expect(Math.abs(printed - wf.p80_delay_working_days)).toBeLessThanOrEqual(0.05 * rows.length);
    expect(screen.getByTestId("absorbed").textContent).toContain(wf.absorbed.join(", "));
  });

  it("says the views are not available for a period without them, and shows nothing else", async () => {
    const g = goldenPeriod() as any;
    delete g.critical_path;
    const real = globalThis.fetch;
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const res = await real(input);
      if (!String(input).includes("/period_")) return res;
      return new Response(JSON.stringify(g), { status: 200 });
    }) as typeof fetch;
    renderPage();
    expect(await screen.findByTestId("schedule-not-available")).toBeInTheDocument();
    expect(screen.queryByTestId("removal-table")).toBeNull();
    expect(screen.queryByTestId("schedule-p80")).toBeNull();
  });
});

describe("the schedule page in the app's chrome", () => {
  it.each(["/schedule", "/schedule/"])("marks its tab active and shows its guidance at %s", (p) => {
    routeState.pathname = p;
    render(
      <>
        <PageNav />
        <GuidanceStrip />
      </>,
    );
    const active = screen.getByRole("link", { current: "page" });
    expect(active.textContent).toBe("2. When we'll finish");
    expect(screen.getByText("What this page shows")).toBeInTheDocument();
  });
});
