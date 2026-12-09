"use client";

import { useRouter } from "next/navigation";
import { useApi } from "./Providers";
import { num, pct } from "@/lib/format";
import type { Style, VariantStat } from "@/lib/types";

/** Reply rate per email style, with the counts behind it so small samples are visible. */
export default function StylesCard({ rows }: { rows: VariantStat[] }) {
  const router = useRouter();
  const { data: styles } = useApi<Style[]>("/api/styles");
  const name = (k: string) => styles?.find((s) => s.key === k)?.name || k;
  const delivered = (r: VariantStat) => Math.max(0, r.sent - r.bounced);
  const rate = (r: VariantStat) => (delivered(r) ? r.replied / delivered(r) : 0);
  const best = Math.max(0, ...rows.map(rate));
  const sorted = [...rows].sort((a, b) => rate(b) - rate(a));
  return (
    <div className="card" style={{ marginBottom: 14 }}>
      <h2>Which email style works</h2>
      <div className="sub">
        First emails sent by campaigns, per writing style. Reply rate = people who replied ÷ emails delivered.
        Under ~50 sends per style the differences are mostly noise.
      </div>
      {rows.length === 0 ? (
        <div className="muted">No styled campaigns yet. On “Send emails”, pick “Mix” to rotate styles.</div>
      ) : (
        <table>
          <thead>
            <tr><th>Style</th><th>Sent</th><th>Bounced</th><th>Replied</th><th style={{ width: "34%" }}>Reply rate</th><th>Positive</th><th>Dead ends</th></tr>
          </thead>
          <tbody>
            {sorted.map((r) => (
              <tr key={r.variant} onClick={() => router.push(`/contacts/?variant=${r.variant}`)}>
                <td><strong>{name(r.variant)}</strong>{r.variant === "original" ? <div className="secondary-line">control</div> : null}</td>
                <td className="tnum">{num(r.sent)}</td>
                <td className="tnum">{num(r.bounced)}</td>
                <td className="tnum">{num(r.replied)}</td>
                <td>
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <div style={{ flex: 1, height: 12 }}>
                      <div style={{ height: "100%", width: `${best ? (100 * rate(r)) / best : 0}%`, minWidth: 2, background: "var(--series-1)", borderRadius: "0 4px 4px 0" }} />
                    </div>
                    <span className="tnum small">{pct(r.replied, delivered(r))}</span>
                  </div>
                </td>
                <td className="tnum">{num(r.positive)}</td>
                <td className="tnum">{num(r.dead_end)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
