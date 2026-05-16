"use client";

import type { FilterResponse } from "@/lib/types";

const COLUMNS: { key: string; label: string; className?: string }[] = [
  { key: "full_name", label: "Name" },
  { key: "current_position", label: "Title" },
  { key: "company_name", label: "Company" },
  { key: "person_industry", label: "Industry" },
  { key: "person_country", label: "Country" },
  { key: "company_size_from", label: "HQ size", className: "text-right" },
  { key: "email1", label: "Email" },
  { key: "person_linkedin_url", label: "LinkedIn" },
];

type Props = {
  data: FilterResponse | null;
  busy: boolean;
  onPage: (offset: number) => void;
};

export function ResultsTable({ data, busy, onPage }: Props) {
  if (!data) {
    return (
      <div className="flex h-64 items-center justify-center rounded-2xl border border-dashed border-neutral-300 bg-white text-sm text-neutral-500">
        {busy ? "Loading…" : "Apply filters to see matching MQLs."}
      </div>
    );
  }

  const { total, limit, offset, rows } = data;
  const start = total === 0 ? 0 : offset + 1;
  const end = Math.min(offset + rows.length, total);

  return (
    <div className="overflow-hidden rounded-2xl border border-neutral-200 bg-white shadow-sm">
      <div className="flex items-center justify-between border-b border-neutral-200 px-4 py-3">
        <div className="text-sm text-neutral-700">
          <span className="font-medium text-neutral-900">{total.toLocaleString()}</span> matching MQLs
          <span className="ml-2 text-xs text-neutral-500">
            (showing {start.toLocaleString()}–{end.toLocaleString()})
          </span>
        </div>
        <div className="flex items-center gap-1">
          <PagerButton disabled={busy || offset === 0} onClick={() => onPage(Math.max(0, offset - limit))}>
            ← Prev
          </PagerButton>
          <PagerButton disabled={busy || end >= total} onClick={() => onPage(offset + limit)}>
            Next →
          </PagerButton>
        </div>
      </div>

      <div className="max-h-[60vh] overflow-auto">
        <table className="w-full table-auto text-sm">
          <thead className="sticky top-0 bg-neutral-50 text-left">
            <tr>
              {COLUMNS.map((c) => (
                <th
                  key={c.key}
                  className={`whitespace-nowrap border-b border-neutral-200 px-3 py-2 text-xs font-semibold uppercase tracking-wider text-neutral-600 ${c.className ?? ""}`}
                >
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={COLUMNS.length} className="px-3 py-8 text-center text-neutral-500">
                  No matches for the current filters.
                </td>
              </tr>
            ) : (
              rows.map((r, i) => (
                <tr key={i} className="border-b border-neutral-100 last:border-b-0 hover:bg-neutral-50/50">
                  {COLUMNS.map((c) => {
                    const v = r[c.key];
                    if (c.key === "person_linkedin_url" && typeof v === "string" && v) {
                      return (
                        <td key={c.key} className="max-w-[160px] truncate px-3 py-2">
                          <a
                            href={v}
                            target="_blank"
                            rel="noreferrer"
                            className="text-neutral-700 underline-offset-2 hover:underline"
                          >
                            Profile
                          </a>
                        </td>
                      );
                    }
                    return (
                      <td
                        key={c.key}
                        className={`max-w-[260px] truncate px-3 py-2 text-neutral-800 ${c.className ?? ""}`}
                        title={v == null ? "" : String(v)}
                      >
                        {v == null || v === "" ? <span className="text-neutral-400">—</span> : String(v)}
                      </td>
                    );
                  })}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function PagerButton({
  disabled,
  onClick,
  children,
}: {
  disabled: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      disabled={disabled}
      onClick={onClick}
      className="rounded-md border border-neutral-300 bg-white px-2.5 py-1 text-xs font-medium text-neutral-700 hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-40"
    >
      {children}
    </button>
  );
}
