"use client";

import { ReactNode } from "react";
import { useUI } from "./Providers";

export interface Bar {
  label: string;      // x-axis label
  value: number;
  tip: ReactNode;
}

function niceMax(v: number): number {
  if (v <= 4) return Math.max(1, Math.ceil(v));
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

/** Vertical bar chart: one series, baseline-anchored bars with rounded data ends, hover tooltip per bar. */
export function BarChart({ data, color, height = 150, labelEvery = 1 }: { data: Bar[]; color: string; height?: number; labelEvery?: number }) {
  const { tip } = useUI();
  const W = 760;
  const padL = 46, padB = 26, padT = 10;
  const H = height;
  const plotH = H - padB - padT;
  const max = niceMax(Math.max(0, ...data.map((d) => d.value)));
  const ticks = [0, max / 2, max];
  const step = (W - padL) / Math.max(1, data.length);
  const barW = Math.max(2, step - 2); // 2px gap between bars
  const y = (v: number) => padT + plotH - (v / max) * plotH;
  return (
    <div className="chart">
      <svg viewBox={`0 0 ${W} ${H}`} role="img">
        <g className="axis">
          {ticks.map((t) => (
            <g key={t}>
              <line className={t === 0 ? "baseline" : "grid-line"} x1={padL} x2={W} y1={y(t)} y2={y(t)} />
              <text x={padL - 6} y={y(t) + 4} textAnchor="end">
                {Number.isInteger(t) ? t.toLocaleString() : t.toFixed(1)}
              </text>
            </g>
          ))}
          {data.map((d, i) =>
            i % labelEvery === 0 ? (
              <text key={i} x={padL + i * step + step / 2} y={H - 6} textAnchor="middle">
                {d.label}
              </text>
            ) : null,
          )}
        </g>
        {data.map((d, i) => {
          const x = padL + i * step + 1;
          const top = y(d.value);
          const h = padT + plotH - top;
          const r = Math.min(4, h, barW / 2);
          const path =
            d.value > 0
              ? `M${x},${top + h} V${top + r} Q${x},${top} ${x + r},${top} H${x + barW - r} Q${x + barW},${top} ${x + barW},${top + r} V${top + h} Z`
              : "";
          return (
            <g key={i} onMouseMove={(e) => tip(e, d.tip)} onMouseLeave={() => tip(null)}>
              <rect className="hit" x={padL + i * step} y={padT} width={step} height={plotH} />
              {path && <path className="bar" d={path} fill={color} />}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

export interface HBarItem {
  key: string;
  name: ReactNode;
  value: number;
  of?: number;          // shows "value (x%)" against this total
  color?: string;
  onClick?: () => void;
  tip?: ReactNode;
}

/** Horizontal bars, labeled directly; clicking a row filters the contact list. */
export function HBars({ items, max }: { items: HBarItem[]; max?: number }) {
  const { tip } = useUI();
  const m = max ?? Math.max(1, ...items.map((i) => i.value));
  return (
    <div className="hbars">
      {items.map((it) => (
        <div
          key={it.key}
          className="hbar"
          onClick={it.onClick}
          onMouseMove={(e) => it.tip && tip(e, it.tip)}
          onMouseLeave={() => tip(null)}
        >
          <div className="name">{it.name}</div>
          <div className="track">
            <div className="fill" style={{ width: `${Math.min(100, (100 * it.value) / m)}%`, background: it.color }} />
          </div>
          <div className="val">
            {it.value.toLocaleString()}
            {it.of ? <span> · {it.of ? ((100 * it.value) / it.of).toFixed(it.value / it.of < 0.1 ? 1 : 0) : 0}%</span> : null}
          </div>
        </div>
      ))}
    </div>
  );
}
