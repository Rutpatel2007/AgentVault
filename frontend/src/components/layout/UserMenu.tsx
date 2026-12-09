import { Link } from "react-router";
import { KeyRound, LogOut, ShieldCheck, User } from "lucide-react";
import { useAuth } from "@/services/auth/AuthContext";
import { ROLE_LABEL } from "@/services/auth/roles";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export function UserMenu() {
  const { me, logout } = useAuth();
  if (!me) return null;
  const initials = me.name.slice(0, 2).toUpperCase();
  const bootstrap = me.auth_method === "bootstrap_token";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className="flex h-8 items-center gap-2 rounded-md pl-1 pr-2 hover:bg-card" aria-label={`Account: ${me.name}`}>
          <span className="flex size-7 items-center justify-center rounded-md bg-accent/15 text-xs font-semibold text-accent">{initials}</span>
          <span className="hidden text-left leading-tight md:block">
            <span className="block max-w-[10rem] truncate text-[13px] text-fg">{me.name}</span>
            <span className="block text-2xs text-muted">{ROLE_LABEL[me.role] ?? me.role}</span>
          </span>
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent className="w-64">
        <DropdownMenuLabel>
          <span className="block truncate text-fg">{me.name}</span>
          <span className="block">
            {ROLE_LABEL[me.role] ?? me.role} · {bootstrap ? "bootstrap token" : "operator session"}
          </span>
          {me.project_ids ? <span className="block">Limited to {me.project_ids.length} project(s)</span> : null}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link to="/settings">
            <User /> Profile
          </Link>
        </DropdownMenuItem>
        {bootstrap ? null : (
          <DropdownMenuItem asChild>
            <Link to="/settings#security">
              <ShieldCheck /> Two-factor sign-in
            </Link>
          </DropdownMenuItem>
        )}
        {bootstrap ? (
          <DropdownMenuLabel className="flex gap-2">
            <KeyRound className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            The bootstrap token is break-glass access. Create an admin operator and sign in as a person.
          </DropdownMenuLabel>
        ) : null}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => void logout()}>
          <LogOut /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
