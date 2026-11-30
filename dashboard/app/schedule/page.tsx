/**
 * PM Page 2 - When we'll finish (CPVIEW-01 stage C).
 *
 * Three questions, each answered by the engine on the period run's own iterations and read here
 * from `critical_path` (contract 1.8); the page formats only.
 * - When will we finish? The finish curve from the status date, with plan, P50 and P80.
 * - Which way does it go late? One lane per driving-path group.
 * - What is the schedule contingency made of? Sequential removal at P80.
 *
 * Days on this page are working days, always labelled; one line ties them to the calendar days
 * page 1 quotes (Director C-2, 12/11/2026). A period without the block says so and shows nothing
 * else.
 */

"use client";

import { Card } from "@/components/Card";
import { FinishCurve } from "@/components/charts/FinishCurve";
import { PathLane, pathDomain } from "@/components/charts/PathLanes";
import { PeriodGate } from "@/components/PeriodGate";
import { RemovalTable } from "@/components/RemovalTable";
import { formatLongDate, formatPercent } from "@/lib/formatters";
import { usePeriodContext } from "@/lib/PeriodContext";

const NOT_AVAILABLE_TEXT =
  "The critical path views are not available for this period.";

export default function SchedulePage() {
  return (
    <PeriodGate>
      <SchedulePageContent />
    </PeriodGate>
  );
}

function SchedulePageContent() {
  const { status } = usePeriodContext();
  if (status.kind !== "ready") return null;
  const { critical_path: cp, headline, distribution, risks } = status.data;

  const header = (
    <header>
      <h2 className="text-xl font-semibold">When we&apos;ll finish</h2>
      <p className="text-sm mt-1" style={{ color: "var(--color-muted)" }}>
        When the project is likely to finish, which way it goes late, and what the schedule
        contingency is made of.
      </p>
    </header>
  );

  if (!cp) {
    return (
      <main className="px-4 sm:px-6 py-6 space-y-5 max-w-7xl mx-auto">
        {header}
        <section
          className="bg-white rounded-md border p-6 text-sm"
          style={{ borderColor: "var(--color-card-border)", color: "var(--color-muted)" }}
          data-testid="schedule-not-available"
        >
          {NOT_AVAILABLE_TEXT}
        </section>
      </main>
    );
  }

  const titles = new Map(risks.map((r) => [r.risk_id, r.title]));
  const title = (id: string) => titles.get(id) ?? "";
  const domain = pathDomain(cp.groups, cp.status_date);
  const p80Delay = cp.p80_delay_working_days.toFixed(0);

  return (
    <main className="px-4 sm:px-6 py-6 space-y-5 max-w-7xl mx-auto">
      {header}

      <section
        className="rounded-md text-white p-5"
        style={{ background: "var(--color-header)" }}
      >
        <div className="text-xs uppercase tracking-wider opacity-70 mb-1">Finish (P80)</div>
        <div className="text-2xl font-bold" data-testid="schedule-p80">
          {formatLongDate(cp.p80_finish)}
        </div>
        <p className="text-sm opacity-85 mt-1" data-testid="schedule-tie-line">
          P80 finish {formatLongDate(cp.p80_finish)}: {p80Delay} working days (
          {headline.p80_days_behind_plan} calendar days) after the plan finish{" "}
          {formatLongDate(cp.planned_finish)}.
        </p>
      </section>

      <ul className="text-xs space-y-1" style={{ color: "var(--color-muted)" }}>
        <li>
          Event risks only. Shared drivers and uncertainty in the base durations are not in these
          dates; the owner-view P80 finish that includes them is on page 1.
        </li>
        <li>
          Progress to date is not yet reflected: each period re-runs the schedule from the start
          of construction.
        </li>
      </ul>

      <Card title="When will we finish?">
        <FinishCurve
          points={distribution.s_curve_points}
          marks={{
            statusDate: cp.status_date,
            planFinish: cp.planned_finish,
            p50Finish: cp.p50_finish,
            p80Finish: cp.p80_finish,
          }}
        />
        <p className="text-sm mt-2" data-testid="finish-summary">
          P50 {formatLongDate(cp.p50_finish)}, {cp.p50_working_days_from_status} working days from
          the status date ({formatLongDate(cp.status_date)}). P80 {formatLongDate(cp.p80_finish)},{" "}
          {cp.p80_working_days_from_status} working days from it. The chance of finishing by the
          plan date, {formatLongDate(cp.planned_finish)}, is {formatPercent(cp.chance_on_plan, 1)}.
        </p>
      </Card>

      <Card title="Which way does it go late?">
        <p className="text-sm mb-3" style={{ color: "var(--color-muted)" }}>
          Each iteration is traced back from its finish date to the path that set it, and to the
          risk that added the most delay on that path. Light bars are sections of the planned
          critical path; dark bars are where the path leaves it. Markers show where risks bite;
          the red strip is the P50 to P90 finish for that group.
        </p>
        <div className="space-y-3">
          {cp.groups.map((g) => (
            <PathLane
              key={g.rank}
              group={g}
              domain={domain}
              statusDate={cp.status_date}
              title={title}
            />
          ))}
        </div>
        {cp.other_count > 0 && (
          <p className="text-xs mt-3" style={{ color: "var(--color-muted)" }} data-testid="other-paths">
            The remaining {formatPercent(cp.other_share, 0)} of iterations fall across{" "}
            {cp.other_count} smaller groups.
          </p>
        )}
      </Card>

      <Card title="What is the schedule contingency made of?">
        <p className="text-sm mb-3" style={{ color: "var(--color-muted)" }}>
          Risks are removed one at a time, each time taking out the one that cuts the P80 finish
          delay most once the earlier ones are gone. The steps add up to the whole P80 delay of{" "}
          {cp.waterfall.p80_delay_working_days.toFixed(1)} working days. Order matters: where
          paths compete, a risk can save little until the risk on the other path is out.
        </p>
        <RemovalTable waterfall={cp.waterfall} title={title} />
      </Card>
    </main>
  );
}
