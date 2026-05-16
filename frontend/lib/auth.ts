// Email gate — honor-system. The backend regex on /mastersheet/* is the
// real enforcement; this is just to skip the gate page on return visits.

export const ASCENDO_EMAIL_RE = /^[^@\s]+@ascendo\.ai$/i;
const STORAGE_KEY = "ascendo_email";

export function getStoredEmail(): string | null {
  if (typeof window === "undefined") return null;
  const v = window.localStorage.getItem(STORAGE_KEY);
  return v && ASCENDO_EMAIL_RE.test(v) ? v : null;
}

export function setStoredEmail(email: string): void {
  window.localStorage.setItem(STORAGE_KEY, email.trim().toLowerCase());
}

export function clearStoredEmail(): void {
  window.localStorage.removeItem(STORAGE_KEY);
}
