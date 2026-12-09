import { NavLink } from "react-router";
import { PanelLeft } from "lucide-react";
import { NAV } from "@/components/navigation/nav";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/utils/cn";
import { Logo } from "./Logo";

export function SidebarNav({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  return (
    <nav aria-label="Main" className="flex-1 space-y-0.5 overflow-y-auto px-2 py-3">
      {NAV.map((item) => {
        const link = (
          <NavLink
            key={item.to}
            to={item.to}
            onClick={onNavigate}
            className={({ isActive }) =>
              cn(
                "group relative flex h-9 items-center gap-3 rounded-md px-2.5 text-[13px] font-medium transition-colors",
                isActive ? "bg-card-2 text-fg" : "text-muted hover:bg-card hover:text-fg",
                collapsed && "justify-center px-0",
              )
            }
          >
            {({ isActive }) => (
              <>
                {isActive ? <span className="absolute inset-y-2 left-0 w-0.5 rounded-full bg-accent" aria-hidden /> : null}
                <item.icon className={cn("size-4 shrink-0", isActive ? "text-accent" : "text-subtle group-hover:text-muted")} aria-hidden />
                <span className={cn(collapsed && "sr-only")}>{item.label}</span>
              </>
            )}
          </NavLink>
        );
        return collapsed ? (
          <Tooltip key={item.to} content={item.label} side="right">
            {link}
          </Tooltip>
        ) : (
          link
        );
      })}
    </nav>
  );
}

export function Sidebar({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
  return (
    <aside
      className={cn(
        "hidden shrink-0 flex-col border-r border-line bg-sidebar transition-[width] duration-200 lg:flex",
        collapsed ? "w-[60px]" : "w-60",
      )}
    >
      <div className={cn("flex h-14 items-center border-b border-line px-4", collapsed && "justify-center px-0")}>
        <Logo compact={collapsed} />
      </div>
      <SidebarNav collapsed={collapsed} />
      <div className={cn("border-t border-line p-2", collapsed && "flex justify-center")}>
        <button
          type="button"
          onClick={onToggle}
          className="flex h-8 w-full items-center gap-3 rounded-md px-2.5 text-[13px] text-subtle hover:bg-card hover:text-fg"
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!collapsed}
        >
          <PanelLeft className="size-4 shrink-0" aria-hidden />
          {collapsed ? null : <span>Collapse</span>}
        </button>
      </div>
    </aside>
  );
}
