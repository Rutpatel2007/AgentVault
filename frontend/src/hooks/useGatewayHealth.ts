import { useQuery } from "@tanstack/react-query";
import { ApiError, api } from "@/services/api/client";
import type { HealthResponse, ReadyResponse } from "@/services/api/types";

/** GET /health/ready answers 503 with the same body when not ready; that is a result, not an error. */
async function fetchReady(signal: AbortSignal): Promise<ReadyResponse> {
  try {
    return await api.get<ReadyResponse>("/health/ready", { signal, anonymous: true, timeoutMs: 5000 });
  } catch (err) {
    if (err instanceof ApiError && err.status === 503 && err.detail && typeof err.detail === "object" && "checks" in err.detail) {
      return err.detail as ReadyResponse;
    }
    throw err;
  }
}

export function useGatewayReady() {
  return useQuery({
    queryKey: ["health", "ready"],
    queryFn: ({ signal }) => fetchReady(signal),
    refetchInterval: 30_000,
    retry: false,
  });
}

export function useGatewayVersion() {
  return useQuery({
    queryKey: ["health", "live"],
    queryFn: ({ signal }) => api.get<HealthResponse>("/health", { signal, anonymous: true, timeoutMs: 5000 }),
    staleTime: 5 * 60_000,
  });
}
