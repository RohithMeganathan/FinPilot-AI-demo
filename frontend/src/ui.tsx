import { ReactNode } from "react";

export const inr = (n: number | null | undefined) => (n == null ? "-" : `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`);
export const when = (iso: string | null | undefined) => (iso ? new Date(iso.replace(" ", "T") + (iso.includes("Z") ? "" : "Z")).toLocaleString() : "-");

const STATUS_ICON: Record<string, string> = { ok: "✓", executed: "✓", approved: "✓", paid: "✓", pending: "●", running: "●", rejected: "✕", failed: "!", error: "!", blocked: "!", unpaid: "○" };
const STATUS_TONE: Record<string, string> = { ok: "ok", executed: "ok", approved: "ok", paid: "ok", pending: "warn", running: "warn", unpaid: "warn", rejected: "bad", failed: "bad", error: "bad", blocked: "bad" };

/** Status is always shown as icon + text, never colour alone. */
export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge ${STATUS_TONE[status] ?? "soft"}`}><span aria-hidden="true">{STATUS_ICON[status] ?? "•"}</span> {status}</span>;
}

export function Badge({ children, tone = "", title }: { children: ReactNode; tone?: string; title?: string }) {
  return <span className={`badge ${tone}`} title={title}>{children}</span>;
}

export function ErrorBox({ children }: { children: ReactNode }) {
  return <div className="notice error" role="alert">{children}</div>;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="empty"><p className="empty-title">{title}</p>{children && <p className="muted">{children}</p>}</div>;
}

export function Loading({ label = "Loading..." }: { label?: string }) {
  return <p className="muted" role="status"><span className="spinner" aria-hidden="true" /> {label}</p>;
}

export function PageHeader({ title, subtitle, children }: { title: string; subtitle?: string; children?: ReactNode }) {
  return (
    <div className="page-head">
      <div><h1>{title}</h1>{subtitle && <p className="muted lead">{subtitle}</p>}</div>
      {children && <div className="row">{children}</div>}
    </div>
  );
}

/** Wide tables scroll inside a labelled, keyboard-focusable region instead of scrolling the whole page. */
export function DataTable({ label, columns, rows }: { label: string; columns: string[]; rows: unknown[][] }) {
  return (
    <div className="table-wrap" role="region" aria-label={label} tabIndex={0}>
      <table>
        <thead><tr>{columns.map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => (
          <tr key={i}>{r.map((v, j) => <td key={j}>{typeof v === "number" ? v.toLocaleString("en-IN") : String(v ?? "")}</td>)}</tr>
        ))}</tbody>
      </table>
    </div>
  );
}

export function ConfidenceBar({ value }: { value: number }) {
  const pct = Math.round(value * 100);
  const tone = pct >= 90 ? "ok" : pct >= 60 ? "warn" : "bad";
  return (
    <span className="conf" title={`${pct}% confidence`}>
      <span className="conf-track" aria-hidden="true"><span className={`conf-fill ${tone}`} style={{ width: `${pct}%` }} /></span>
      <span>{pct}% <span className="muted small">{pct >= 90 ? "high" : pct >= 60 ? "check" : "low"}</span></span>
    </span>
  );
}

export function Icon({ name }: { name: "home" | "chat" | "file" | "check" | "activity" | "sun" | "moon" | "plus" }) {
  const paths: Record<string, string> = {
    home: "M3 11l9-8 9 8M5 10v10h5v-6h4v6h5V10",
    chat: "M4 5h16v11H9l-5 4z",
    file: "M7 3h7l5 5v13H7zM14 3v5h5",
    check: "M5 12l5 5 9-10",
    activity: "M3 12h4l3-8 4 16 3-8h4",
    sun: "M12 4V2M12 22v-2M4 12H2M22 12h-2M6 6L4.5 4.5M19.5 19.5L18 18M18 6l1.5-1.5M4.5 19.5L6 18M12 8a4 4 0 100 8 4 4 0 000-8z",
    moon: "M20 14.5A8 8 0 019.5 4 8 8 0 1020 14.5z",
    plus: "M12 5v14M5 12h14",
  };
  return <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>;
}
