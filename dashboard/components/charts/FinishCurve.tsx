/**
 * Finish curve for the PM schedule page (CPVIEW-01 stage C).
 *
 * The chance of finishing by each date, drawn from the status date, with the plan finish, P50
 * and P80 marked. Points are `distribution.s_curve_points` (quantile dates at 5% steps), the
 * same curve the analyst S-curve draws; the marks are the period's own dates. Nothing is
 * computed here beyond placing those dates on a time axis.
 *
 * The X axis is a true time scale for the reason SCurveChart gives: on a category axis the
 * even 5% steps would draw a straight line for every period.
 */

"use client";

import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { quarterTicks } from "@/components/charts/PathLanes";
import { formatLongDate, formatMonthYear } from "@/lib/formatters";
import type { SCurvePoint } from "@/types/period";

function isoToTs(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  return Date.UTC(y, m - 1, d);
}

function tsToIso(ts: number): string {
  return new Date(ts).toISOString().slice(0, 10);
}

export interface FinishMarks {
  statusDate: string;
  planFinish: string;
  p50Finish: string;
  p80Finish: string;
}

/**
 * `ghost`, when given, is a second curve drawn faint and dashed behind the first: the what-if
 * page (CPVIEW-01 stage D) shows the certified curve there, so a what-if is always read against
 * the figure it is not.
 */
export function FinishCurve({
  points,
  marks,
  ghost,
  ghostLabel = "Certified",
}: {
  points: SCurvePoint[];
  marks: FinishMarks;
  ghost?: SCurvePoint[];
  ghostLabel?: string;
}) {
  const data = points.map((p) => ({ ts: isoToTs(p.date), prob: p.cumulative_prob }));
  const ghostData = (ghost ?? []).map((p) => ({ ts: isoToTs(p.date), prob: p.cumulative_prob }));
  const first = isoToTs(marks.statusDate);
  const lastOf = (d: { ts: number }[]) => (d.length ? d[d.length - 1].ts : isoToTs(marks.p80Finish));
  const last = Math.max(lastOf(data), ghostData.length ? lastOf(ghostData) : 0);
  // Quarter ticks, so every tick is a calendar date with its year, not a data point.
  const ticks = quarterTicks(first, last).map(isoToTs);
  const refs: {
    iso: string;
    label: string;
    colour: string;
    dash?: string;
    pos?: "top" | "insideTopLeft";
  }[] = [
    { iso: marks.statusDate, label: "Status date", colour: "var(--color-muted)", dash: "2 3", pos: "insideTopLeft" },
    { iso: marks.planFinish, label: "Plan", colour: "var(--color-muted)", dash: "4 3" },
    { iso: marks.p50Finish, label: "P50", colour: "var(--color-accent)", dash: "4 3" },
    { iso: marks.p80Finish, label: "P80", colour: "var(--color-behind)" },
  ];

  return (
    <div data-testid="finish-curve">
      <ResponsiveContainer width="100%" height={300}>
        <LineChart margin={{ top: 20, right: 24, bottom: 12, left: 0 }}>
          <CartesianGrid stroke="#f0f2f5" strokeDasharray="3 3" />
          <XAxis
            dataKey="ts"
            type="number"
            scale="time"
            domain={[first, last]}
            ticks={ticks}
            stroke="var(--color-muted)"
            tick={{ fontSize: 11 }}
            tickLine={false}
            tickFormatter={(ts: number) => formatMonthYear(tsToIso(ts))}
          />
          <YAxis
            domain={[0, 1]}
            stroke="var(--color-muted)"
            tick={{ fontSize: 11 }}
            tickFormatter={(v: number) => `${Math.round(v * 100)}%`}
            tickLine={false}
          />
          <Tooltip
            contentStyle={{
              background: "white",
              border: "1px solid var(--color-card-border)",
              borderRadius: 6,
              fontSize: 12,
            }}
            labelFormatter={(ts) => (typeof ts === "number" ? formatLongDate(tsToIso(ts)) : "")}
            formatter={(value, name) => {
              const v = typeof value === "number" ? value : 0;
              const label = name === ghostLabel ? `${ghostLabel}: chance by this date` : "Chance of finishing by this date";
              return [`${(v * 100).toFixed(0)}%`, label];
            }}
          />
          {refs.map((r) => (
            <ReferenceLine
              key={r.label}
              x={isoToTs(r.iso)}
              stroke={r.colour}
              strokeDasharray={r.dash}
              label={{ value: r.label, position: r.pos ?? "top", fontSize: 10, fill: r.colour }}
            />
          ))}
          {ghostData.length > 0 && (
            <Line
              data={ghostData}
              name={ghostLabel}
              type="monotone"
              dataKey="prob"
              stroke="var(--color-muted)"
              strokeOpacity={0.6}
              strokeDasharray="5 4"
              strokeWidth={1.5}
              dot={false}
              isAnimationActive={false}
              activeDot={false}
            />
          )}
          <Line
            data={data}
            type="monotone"
            dataKey="prob"
            stroke="var(--color-accent)"
            strokeWidth={2}
            dot={false}
            isAnimationActive={false}
            activeDot={{ r: 4, fill: "var(--color-accent)" }}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
