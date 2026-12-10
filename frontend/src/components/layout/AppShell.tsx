import { useState } from "react";
import { Navigate, Outlet, useLocation } from "react-router";
import { Dialog } from "radix-ui";
import { Menu, X } from "lucide-react";
import { useAuth } from "@/services/auth/AuthContext";
import { Sidebar, SidebarNav } from "./Sidebar";
import { Logo } from "./Logo";
import { ProjectSwitcher } from "./ProjectSwitcher";
import { EnvironmentBadge, HealthIndicator } from "./HealthIndicator";
import { NotificationCenter } from "./NotificationCenter";
import { UserMenu } from "./UserMenu";
import { FullPageSpinner } from "./FullPageSpinner";

const COLLAPSE_KEY = "agentvault.sidebar-collapsed";

export function AppShell() {
  const { status, me } = useAuth();
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return window.sessionStorage.getItem(COLLAPSE_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [mobileOpen, setMobileOpen] = useState(false);

  if (status === "loading") return <FullPageSpinner label="Restoring your session" />;
  if (status === "signed_out") return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  if (me?.role === "mfa_setup") return <Navigate to="/setup-2fa" replace />;

  const toggle = () => {
    setCollapsed((c) => {
      try {
        window.sessionStorage.setItem(COLLAPSE_KEY, c ? "0" : "1");
      } catch {
        /* ignore */
      }
      return !c;
    });
  };

  return (
    <div className="flex h-full">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:rounded-md focus:bg-accent focus:px-3 focus:py-2 focus:text-accent-fg">
        Skip to content
      </a>
      <Sidebar collapsed={collapsed} onToggle={toggle} />
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-2 border-b border-line bg-canvas/95 px-3 sm:gap-3 sm:px-5">
          <Dialog.Root open={mobileOpen} onOpenChange={setMobileOpen}>
            <Dialog.Trigger asChild>
              <button type="button" className="flex size-8 items-center justify-center rounded-md text-muted hover:bg-card hover:text-fg lg:hidden" aria-label="Open navigation">
                <Menu className="size-5" aria-hidden />
              </button>
            </Dialog.Trigger>
            <Dialog.Portal>
              <Dialog.Overlay className="fixed inset-0 z-40 bg-black/60 lg:hidden" />
              <Dialog.Content className="fixed inset-y-0 left-0 z-50 flex w-72 flex-col border-r border-line bg-sidebar lg:hidden" aria-describedby={undefined}>
                <div className="flex h-14 items-center justify-between border-b border-line px-4">
                  <Dialog.Title asChild>
                    <div>
                      <Logo />
                    </div>
                  </Dialog.Title>
                  <Dialog.Close className="flex size-8 items-center justify-center rounded-md text-muted hover:bg-card hover:text-fg" aria-label="Close navigation">
                    <X className="size-4" aria-hidden />
                  </Dialog.Close>
                </div>
                <SidebarNav collapsed={false} onNavigate={() => setMobileOpen(false)} />
              </Dialog.Content>
            </Dialog.Portal>
          </Dialog.Root>
          <ProjectSwitcher />
          <div className="ml-auto flex items-center gap-2">
            <EnvironmentBadge />
            <HealthIndicator />
            <NotificationCenter />
            <div className="mx-1 hidden h-6 w-px bg-line sm:block" aria-hidden />
            <UserMenu />
          </div>
        </header>
        <main id="main" className="min-h-0 flex-1 overflow-y-auto">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
