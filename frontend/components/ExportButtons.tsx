"use client";

import { useState } from "react";
import { downloadExport } from "@/lib/api";
import type { ExportFormat, FilterCriteria } from "@/lib/types";

const FORMATS: { format: ExportFormat; label: string }[] = [
  { format: "csv", label: "Download CSV" },
  { format: "xlsx", label: "Download Excel" },
  { format: "pdf", label: "Download PDF" },
];

export function ExportButtons({ criteria, disabled }: { criteria: FilterCriteria; disabled: boolean }) {
  const [busy, setBusy] = useState<ExportFormat | null>(null);
  const [err, setErr] = useState<string | null>(null);

  async function go(format: ExportFormat) {
    setBusy(format);
    setErr(null);
    try {
      await downloadExport(criteria, format);
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "Export failed.");
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      {FORMATS.map(({ format, label }) => (
        <button
          key={format}
          onClick={() => go(format)}
          disabled={disabled || busy !== null}
          className="rounded-md border border-neutral-300 bg-white px-3 py-1.5 text-xs font-medium text-neutral-700 hover:bg-neutral-50 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy === format ? `Preparing ${format.toUpperCase()}…` : label}
        </button>
      ))}
      {err && <span className="text-xs text-red-600">{err}</span>}
    </div>
  );
}
