"use client";

import { CATEGORY_LABEL, STATUS_HELP, STATUS_LABEL, delivery } from "@/lib/format";
import { useUI } from "./Providers";

export function StatusChip({ status, onClick, current }: { status: string; onClick?: () => void; current?: boolean }) {
  const { tip } = useUI();
  return (
    <span
      className={`chip s-${status} ${current ? "current" : ""}`}
      onClick={onClick}
      onMouseMove={(e) => tip(e, STATUS_HELP[status] || status)}
      onMouseLeave={() => tip(null)}
    >
      <span className="dot" />
      {STATUS_LABEL[status] || status}
    </span>
  );
}

export function DeliveryChip({ value, detail }: { value: string | null; detail?: string | null }) {
  const { tip } = useUI();
  const d = delivery(value);
  const tone = d.tone === "good" ? "d-delivered" : d.tone === "replied" ? "d-replied" : d.tone === "bad" ? "d-bad" : d.tone === "warn" ? "d-warn" : "d-none";
  return (
    <span
      className={`chip ${tone}`}
      onMouseMove={(e) =>
        tip(
          e,
          <>
            <strong>{d.label}</strong>
            {detail ? <div style={{ marginTop: 4 }}>Server said: {detail}</div> : null}
          </>,
        )
      }
      onMouseLeave={() => tip(null)}
    >
      <span aria-hidden>{d.icon}</span>
      {d.label}
    </span>
  );
}

export function CategoryChip({ category, sentiment }: { category: string | null; sentiment?: string | null }) {
  if (!category) return null;
  return <span className={`chip c-${sentiment || "neutral"}`}>{CATEGORY_LABEL[category] || category}</span>;
}
