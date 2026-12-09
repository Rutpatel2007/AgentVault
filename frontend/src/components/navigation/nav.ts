import {
  Activity,
  Bell,
  Bot,
  FileCheck2,
  FlaskConical,
  FolderKanban,
  LayoutDashboard,
  Settings,
  ShieldAlert,
  Wallet,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  /** One line for the page header. */
  summary: string;
}

export const NAV: NavItem[] = [
  { to: "/dashboard", label: "Overview", icon: LayoutDashboard, summary: "Spend, requests and interventions across your AI projects." },
  { to: "/monitor", label: "Live Monitor", icon: Activity, summary: "Every gateway request as it is reserved, forwarded and settled." },
  { to: "/projects", label: "Projects", icon: FolderKanban, summary: "Projects, their budgets and their API keys." },
  { to: "/agents", label: "Agents", icon: Bot, summary: "Agents seen by the gateway, with their budgets and spend." },
  { to: "/budgets", label: "Budgets & Policies", icon: Wallet, summary: "Budget hierarchy and the graduated enforcement ladder." },
  { to: "/digital-twin", label: "Digital Twin", icon: FlaskConical, summary: "Estimate a task's LLM cost before it runs." },
  { to: "/security-lab", label: "Security Lab", icon: ShieldAlert, summary: "Run attack scenarios against the firewall on mock providers." },
  { to: "/audit", label: "Audit & Evidence", icon: FileCheck2, summary: "Tamper-evident audit log and evidence packages." },
  { to: "/alerts", label: "Alerts", icon: Bell, summary: "Approvals, held runs and Slack or webhook notifications." },
  { to: "/settings", label: "Settings", icon: Settings, summary: "Your account, two-factor sign-in and operators." },
];
