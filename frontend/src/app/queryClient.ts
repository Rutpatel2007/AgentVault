import { QueryClient } from "@tanstack/react-query";
import { ApiError } from "@/services/api/client";

// Reads retry twice on network errors and 5xx only; 4xx answers are final. Mutations never retry (a POST may have
// taken effect even if its response was lost). Polling queries pause while the tab is hidden (TanStack default).
export function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 10_000,
        refetchOnWindowFocus: true,
        retry: (failureCount, error) => {
          if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
          return failureCount < 2;
        },
        retryDelay: (attempt) => Math.min(1000 * 2 ** attempt, 8000),
      },
      mutations: { retry: false },
    },
  });
}
