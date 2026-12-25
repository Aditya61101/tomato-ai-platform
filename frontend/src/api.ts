import { createContext, useContext } from "react";
import { useQuery } from "@tanstack/react-query";
export type Team = {
  updated_at: string;
  id: string;
  name: string;
  active: boolean;
  default_routing_policy: string;
  budget_tokens: number | null;
  budget_inr: string | null;
  blocked_topics: string[];
};
export type Key = {
  id: string;
  name: string;
  prefix: string;
  rpm: number;
  active: boolean;
  expires_at: string | null;
};
export type Resource = {
  id: string;
  name: string;
  identifier: string;
  production_version?: number | null;
};
export type Version = {
  id: string;
  version: number;
  messages: unknown[];
  variables: unknown[];
  case_count: number;
};
export type Trace = {
  request_id: string;
  team_id: string;
  occurred_at: string;
  provider: string | null;
  route: string | null;
  http_status: number;
  error_code: string | null;
  latency_ms: number;
  cache_hit: boolean;
  fallback: boolean;
};
export type Page<T> = { items: T[]; next_offset: number | null };
export type Metrics = {
  requests: number;
  errors: number;
  error_rate: number | null;
  confirmed_inr: string | null;
  p50_ms: number | null;
  p95_ms: number | null;
  cache_hit_rate: number | null;
  hits: number;
  fallbacks: number;
  unconfirmed_attempts: number;
  teams: { team_id: string; requests: number; confirmed_inr: string | null }[];
  providers: {
    provider: string;
    accounting_attempts: number;
    confirmed_inr: string | null;
  }[];
  next_offset: number | null;
};
export type Run = {
  team_id: string;
  id: string;
  status: string;
  created_at: string;
  spec: { models: string[]; versions: number[] };
  progress: Record<string, number>;
};
export type Group = {
  model: string;
  prompt_version: number;
  correct: number;
  expected: number;
  end_to_end_accuracy: number;
  p95_latency_ms: number | null;
  confirmed_inr: string | null;
};
export type Cell = {
  case_identifier: string;
  prompt_version: number;
  model: string;
  status: string;
  correct: boolean | null;
  score_reason: string | null;
  failure: string | null;
  request_id: string;
};
export class ApiError extends Error {
  readonly code?: string;
  readonly referenceId?: string;
  readonly gatewayRequestIds: string[];
  constructor(message: string, result: unknown) {
    super(message);
    this.name = "ApiError";
    const value = result as {error?: {code?: unknown; reference_id?: unknown}; gateway_request_ids?: unknown} | null;
    this.code = typeof value?.error?.code === "string" && /^[a-z0-9_]{1,64}$/.test(value.error.code)
      ? value.error.code : undefined;
    this.referenceId = typeof value?.error?.reference_id === "string" && /^[a-f0-9]{32}$/.test(value.error.reference_id)
      ? value.error.reference_id : undefined;
    this.gatewayRequestIds = Array.isArray(value?.gateway_request_ids)
      ? value.gateway_request_ids.filter((id): id is string => typeof id === "string" && /^[a-f0-9]{32}$/.test(id))
      : [];
  }
}
export function client(token: string, demo = false) {
  async function request<T>(
    path: string,
    method = "GET",
    data?: unknown,
    key?: string,
  ): Promise<T> {
    const res = await fetch((demo ? "/admin/mcp/demo" : "/admin") + path, {
      method,
      signal: AbortSignal.timeout(path === "/mcp/chat" ? 75000 : 25000),
      cache: "no-store",
      redirect: "error",
      headers: {
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
        ...(key ? { "Idempotency-Key": key } : {}),
      },
      body: JSON.stringify(data),
    });
    const result = await res.json().catch(() => null);
    if (!res.ok)
      throw new ApiError(
        res.status === 401
          ? demo ? "Demo session expired. Sign in again." : "Check your administrator token."
          : result?.error?.message || (res.status === 503 ? "Control service unavailable. Try again later." : res.status === 429 ? "Request limit reached. Try again later." : "") ||
              "Request failed (HTTP " +
                res.status +
                "). Check the input and control service.",
        result,
      );
    if (result === null && res.status !== 204)
      throw Error(
        "Expected JSON from the control service. Check the /admin proxy.",
      );
    return result;
  }
  async function list<T>(path: string) {
    const items: T[] = [];
    let offset: number | null = 0;
    do {
      const page: Page<T> = await request(path + "?limit=100&offset=" + offset);
      items.push(...page.items);
      offset = page.next_offset;
    } while (offset != null && offset <= 10000);
    return items;
  }
  return { request, list, demo };
}
export const Api = createContext<ReturnType<typeof client>>(null!);
export function useRead<T>(path: string, interval = false) {
  const api = useContext(Api);
  return useQuery({
    queryKey: [path],
    queryFn: () => api.request<T>(path),
    enabled: !!path,
    refetchInterval: interval ? 5000 : false,
  });
}
export function useList<T>(path: string, interval = false) {
  const api = useContext(Api);
  return useQuery({
    queryKey: [path, "all"],
    queryFn: () => api.list<T>(path),
    enabled: !!path,
    refetchInterval: interval ? 5000 : false,
  });
}
export const money = (v: string | null) =>
  v == null
    ? "—"
    : "₹" +
      Number(v).toLocaleString("en-IN", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 8,
      });
export const pct = (v: number | null) =>
  v == null ? "—" : (100 * v).toFixed(1) + "%";
export const ms = (v: number | null) =>
  v == null ? "—" : Math.round(v).toLocaleString() + " ms";
export const provider = (v: string | null) =>
  v === "azure_openai"
    ? "Azure OpenAI"
    : v === "gemini"
      ? "Gemini"
      : v === "openai"
        ? "OpenAI"
        : v || "—";
