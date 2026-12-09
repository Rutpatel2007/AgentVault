export function LogoMark({ className = "size-7" }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" className={className} aria-hidden>
      <rect width="32" height="32" rx="7" fill="#171E2B" />
      <path d="M16 6 8 9.5v6.2c0 4.9 3.4 9.3 8 10.3 4.6-1 8-5.4 8-10.3V9.5L16 6Z" fill="none" stroke="#7C8CFF" strokeWidth="2" strokeLinejoin="round" />
      <circle cx="16" cy="15.5" r="2.6" fill="#7C8CFF" />
    </svg>
  );
}

export function Logo({ compact = false }: { compact?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <LogoMark />
      {compact ? <span className="sr-only">AgentVault</span> : <span className="text-[15px] font-semibold tracking-tight text-fg">AgentVault</span>}
    </div>
  );
}
