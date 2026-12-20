export type Account = {
  subject: string;
  account_id: string;
  scopes: string[];
};

export type ImpactRow = {
  change_id: string;
  provider: string;
  change_type: string;
  severity: string;
  title: string;
  deadline_on: string | null;
  days_remaining: number | null;
  repos_affected: number;
  findings_open: number;
  best_confidence: number | null;
};

export type DashboardLoad =
  | { kind: "ready"; me: Account; impact: ImpactRow[] }
  | { kind: "unauthorized" }
  | { kind: "invalid" }
  | { kind: "unreachable" }
  | { kind: "error"; status: number };

export function apiBaseUrl(): string {
  const configured = process.env.DRIFTWATCH_API_BASE_URL?.trim();
  return configured || "http://127.0.0.1:8000";
}

export async function loadDashboard(token: string): Promise<DashboardLoad> {
  const headers = {
    Accept: "application/json",
    Authorization: `Bearer ${token}`,
  };
  let meResponse: Response;
  let impactResponse: Response;
  try {
    [meResponse, impactResponse] = await Promise.all([
      fetch(new URL("/v1/me", apiBaseUrl()), { headers, cache: "no-store" }),
      fetch(new URL("/v1/dashboard/impact", apiBaseUrl()), {
        headers,
        cache: "no-store",
      }),
    ]);
  } catch {
    return { kind: "unreachable" };
  }

  if (meResponse.status === 401 || impactResponse.status === 401) {
    return { kind: "unauthorized" };
  }
  if (!meResponse.ok || !impactResponse.ok) {
    return { kind: "error", status: meResponse.ok ? impactResponse.status : meResponse.status };
  }

  const me: unknown = await meResponse.json();
  const impact: unknown = await impactResponse.json();
  if (!isAccount(me) || !Array.isArray(impact) || !impact.every(isImpactRow)) {
    return { kind: "invalid" };
  }
  return { kind: "ready", me, impact };
}

function isAccount(value: unknown): value is Account {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.subject === "string" &&
    typeof value.account_id === "string" &&
    Array.isArray(value.scopes) &&
    value.scopes.every((scope) => typeof scope === "string")
  );
}

function isImpactRow(value: unknown): value is ImpactRow {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.change_id === "string" &&
    typeof value.provider === "string" &&
    typeof value.change_type === "string" &&
    typeof value.severity === "string" &&
    typeof value.title === "string" &&
    (value.deadline_on === null || typeof value.deadline_on === "string") &&
    (value.days_remaining === null || typeof value.days_remaining === "number") &&
    typeof value.repos_affected === "number" &&
    typeof value.findings_open === "number" &&
    (value.best_confidence === null || typeof value.best_confidence === "number")
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
