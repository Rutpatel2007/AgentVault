import { useState, type ReactNode } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { AuthProvider } from "@/services/auth/AuthContext";
import { TooltipProvider } from "@/components/ui/tooltip";
import { makeQueryClient } from "./queryClient";
import { WorkspaceProvider } from "./WorkspaceContext";

export function AppProviders({ children }: { children: ReactNode }) {
  const [client] = useState(makeQueryClient);
  return (
    <QueryClientProvider client={client}>
      <AuthProvider>
        <WorkspaceProvider>
          <TooltipProvider>{children}</TooltipProvider>
        </WorkspaceProvider>
      </AuthProvider>
    </QueryClientProvider>
  );
}
