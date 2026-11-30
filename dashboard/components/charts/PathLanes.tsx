/**
 * Driving-path lanes for the PM schedule page (CPVIEW-01 stage C).
 *
 * One card per group in `critical_path.groups`: its share of iterations, its P50 to P90 finish,
 * the WBS sections its driving chain passes through drawn on a shared date axis, and where its
 * risks bite. Every value is the period JSON's own; this file only places dates on an axis. The
 * shared axis runs from the earliest section start to the latest P90 finish so lanes compare.
 *
 * Plain SVG (no new dependency), scaled to the card's width, so lanes stack as cards on a phone.
 */

"use client";

import { formatLongDate, formatMonthYear, formatPercent } from "@/lib/formatters";
import type { CriticalPathGroup } from "@/types/period";

const W = 720;
const BAR_Y = 34;
const BAR_H = 16;
const H = 96;
const PAD_L = 8;
const PAD_R = 8;

function ts(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  return Date.UTC(y, m - 1, d);
}

/** First-of-quarter ticks inside the domain, each labelled with its month and year. */
export function quarterTicks(lo: number, hi: number): string[] {
  const out: string[] = [];
  const start = new Date(lo);
  let y = start.getUTCFullYear();
  let m = Math.floor(start.getUTCMonth() / 3) * 3 + 3;
  if (m >= 12) {
    m -= 12;
    y += 1;
  }
  for (;;) {
    const t = Date.UTC(y, m, 1);
    if (t > hi) break;
    out.push(new Date(t).toISOString().slice(0, 10));
    m += 3;
    if (m >= 12) {
      m -= 12;
      y += 1;
    }
  }
  return out;
}

export function pathDomain(groups: CriticalPathGroup[], statusDate: string): [number, number] {
  const starts = groups.flatMap((g) => g.sections.map((s) => ts(s.start_date)));
  const ends = groups.map((g) => ts(g.p90_finish));
  return [Math.min(ts(statusDate), ...starts), Math.max(ts(statusDate), ...ends)];
}

export function groupHeadline(g: CriticalPathGroup, title: (id: string) => string): string {
  const where = g.leaves_deterministic_path
    ? `the finish is set through ${g.path}`
    : "the finish is set on the planned critical path";
  const by = g.driving_risk_id
    ? `, mostly by ${g.driving_risk_id}${title(g.driving_risk_id) ? ` (${title(g.driving_risk_id)})` : ""}`
    : "";
  return `In ${formatPercent(g.share, 0)} of iterations ${where}${by}.`;
}

export function PathLane({
  group,
  domain,
  statusDate,
  title,
}: {
  group: CriticalPathGroup;
  domain: [number, number];
  statusDate: string;
  title: (id: string) => string;
}) {
  const [lo, hi] = domain;
  const x = (iso: string) => PAD_L + ((ts(iso) - lo) / (hi - lo || 1)) * (W - PAD_L - PAD_R);
  const ticks = quarterTicks(lo, hi);
  const shown = group.risks.filter((r) => r.bites_date);

  return (
    <section
      className="bg-white rounded-md border p-4"
      style={{ borderColor: "var(--color-card-border)" }}
      data-testid={`path-lane-${group.rank}`}
    >
      <p className="text-sm font-medium">{groupHeadline(group, title)}</p>
      <p className="text-xs mt-1" style={{ color: "var(--color-muted)" }}>
        Finish between {formatLongDate(group.p50_finish)} (P50) and{" "}
        {formatLongDate(group.p90_finish)} (P90) in these iterations.
      </p>

      {/* On a phone the lane keeps a readable width and scrolls inside its card; the page does not. */}
      <div className="overflow-x-auto mt-2">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width="100%"
        style={{ minWidth: 560 }}
        role="img"
        aria-label={`Driving path: ${group.sections.map((s) => s.section).join(", ")}`}
      >
        {ticks.map((t) => (
          <g key={t}>
            <line x1={x(t)} x2={x(t)} y1={24} y2={H - 18} stroke="#eef0f3" />
            <text x={x(t)} y={H - 4} fontSize={10} textAnchor="middle" fill="var(--color-muted)">
              {formatMonthYear(t)}
            </text>
          </g>
        ))}
        {group.sections.map((s) => (
          <g key={`${s.section}-${s.start_date}`}>
            <rect
              x={x(s.start_date)}
              y={BAR_Y}
              width={Math.max(1, x(s.finish_date) - x(s.start_date))}
              height={BAR_H}
              rx={2}
              fill={s.on_deterministic_path ? "#c9d4e3" : "var(--color-accent)"}
            >
              <title>
                {`${s.section}: ${formatLongDate(s.start_date)} to ${formatLongDate(s.finish_date)}${
                  s.on_deterministic_path ? " (planned critical path)" : " (off the planned path)"
                }`}
              </title>
            </rect>
          </g>
        ))}
        <rect
          x={x(group.p50_finish)}
          y={BAR_Y + BAR_H + 4}
          width={Math.max(1, x(group.p90_finish) - x(group.p50_finish))}
          height={4}
          fill="var(--color-behind)"
        >
          <title>{`P50 to P90 finish: ${formatLongDate(group.p50_finish)} to ${formatLongDate(group.p90_finish)}`}</title>
        </rect>
        <line
          x1={x(statusDate)}
          x2={x(statusDate)}
          y1={16}
          y2={H - 18}
          stroke="var(--color-muted)"
          strokeDasharray="2 3"
        />
        {shown.map((r) => {
          const cx = x(r.bites_date as string);
          return (
            <g key={r.risk_id}>
              <path
                d={`M ${cx - 5} ${BAR_Y - 12} L ${cx + 5} ${BAR_Y - 12} L ${cx} ${BAR_Y - 3} Z`}
                fill={r.drives_group ? "var(--color-behind)" : "var(--color-muted)"}
              >
                <title>
                  {`${r.risk_id}${title(r.risk_id) ? ` ${title(r.risk_id)}` : ""}: at ${
                    r.activity_name ?? "its activity"
                  }, around ${formatLongDate(r.bites_date as string)}; on this path in ${formatPercent(
                    r.share,
                    0,
                  )} of these iterations, adding ${r.mean_applied_working_days} working days on average`}
                </title>
              </path>
              {r.drives_group && (
                <text x={cx} y={BAR_Y - 15} fontSize={10} textAnchor="middle" fill="var(--color-behind)">
                  {r.risk_id}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      </div>

      <details className="mt-2 text-xs">
        <summary className="cursor-pointer select-none" style={{ color: "var(--color-accent-dark)" }}>
          Risks on this path ({shown.length})
        </summary>
      <ul className="mt-1 space-y-0.5" style={{ color: "var(--color-muted)" }}>
        {shown.map((r) => (
          <li key={r.risk_id}>
            <span className="font-medium" style={{ color: "var(--color-body)" }}>
              {r.risk_id}
            </span>
            {title(r.risk_id) ? ` ${title(r.risk_id)}` : ""}: bites at {r.activity_name ?? "its activity"} around{" "}
            {formatLongDate(r.bites_date as string)}, on this path in {formatPercent(r.share, 0)} of these
            iterations, adding {r.mean_applied_working_days} working days on average.
          </li>
        ))}
      </ul>
      </details>
    </section>
  );
}
