import { getStoredEmail } from "./auth";
import type { FilterCriteria, FilterResponse, Metadata, ExportFormat } from "./types";

const BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "";

function authHeaders(): HeadersInit {
  const email = getStoredEmail();
  if (!email) throw new Error("Not authenticated — please re-enter your @ascendo.ai email.");
  return {
    "Content-Type": "application/json",
    "X-User-Email": email,
  };
}

async function unwrap(res: Response) {
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j?.detail) detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {}
    throw new Error(detail);
  }
  return res;
}

export async function fetchMetadata(): Promise<Metadata> {
  const res = await fetch(`${BASE}/mastersheet/metadata`, { headers: authHeaders() });
  return (await unwrap(res)).json();
}

export async function fetchIcpPreset(): Promise<FilterCriteria> {
  const res = await fetch(`${BASE}/mastersheet/icp-preset`, { headers: authHeaders() });
  return (await unwrap(res)).json();
}

export async function fetchFilter(
  criteria: FilterCriteria,
  limit = 50,
  offset = 0,
): Promise<FilterResponse> {
  const res = await fetch(`${BASE}/mastersheet/filter?limit=${limit}&offset=${offset}`, {
    method: "POST",
    headers: authHeaders(),
    body: JSON.stringify(criteria),
  });
  return (await unwrap(res)).json();
}

export async function downloadExport(criteria: FilterCriteria, format: ExportFormat): Promise<void> {
  const res = await fetch(`${BASE}/mastersheet/export?format=${format}`, {
    method: "POST",
    headers: authHeaders(),
    body: JSON.stringify(criteria),
  });
  await unwrap(res);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const filename = res.headers
    .get("content-disposition")
    ?.match(/filename="([^"]+)"/)?.[1]
    ?? `mastersheet_filtered.${format}`;
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
