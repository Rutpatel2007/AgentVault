import pathlib

# ==============================================================================
# 1. CSS STYLESHEET (1st_trial/static/app.css)
# ==============================================================================
css_code = """/* Denial of Wallet (DoW) — Production Enterprise SaaS Design System */

:root {
  --bg-base: #070a11;
  --bg-surface: #0c121e;
  --bg-card: #111827;
  --bg-card-hover: #162032;
  --bg-card-active: #1c293f;
  --border-color: rgba(255, 255, 255, 0.08);
  --border-strong: rgba(255, 255, 255, 0.14);
  --border-subtle: rgba(255, 255, 255, 0.04);
  
  --text-primary: #f8fafc;
  --text-secondary: #94a3b8;
  --text-tertiary: #64748b;

  --accent-blue: #4f8cff;
  --accent-blue-bright: #3b82f6;
  --accent-blue-deep: #2563eb;
  --accent-blue-subtle: rgba(59, 130, 246, 0.15);
  
  --status-success: #10b981;
  --status-success-bg: rgba(16, 185, 129, 0.12);
  --status-success-border: rgba(16, 185, 129, 0.3);
  
  --status-warning: #f59e0b;
  --status-warning-bg: rgba(245, 158, 11, 0.12);
  --status-warning-border: rgba(245, 158, 11, 0.3);
  
  --status-danger: #ef4444;
  --status-danger-bg: rgba(239, 68, 68, 0.15);
  --status-danger-border: rgba(239, 68, 68, 0.35);

  --font-sans: -apple-system, BlinkMacSystemFont, 'Inter', 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
  --font-mono: 'JetBrains Mono', 'Fira Code', 'Roboto Mono', monospace;

  --sidebar-width: 240px;
  --topbar-height: 56px;
}

* { box-sizing: border-box; margin: 0; padding: 0; }

html, body {
  width: 100%; height: 100%;
  background: var(--bg-base);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 14px;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
  overflow: hidden;
}

/* APP SHELL LAYOUT */
.app-shell { display: flex; width: 100vw; height: 100vh; overflow: hidden; }

/* Sidebar */
.sidebar {
  width: var(--sidebar-width);
  height: 100vh;
  background: var(--bg-surface);
  border-right: 1px solid var(--border-color);
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  z-index: 10;
}

.sidebar-header {
  padding: 16px 20px;
  display: flex;
  align-items: center;
  gap: 10px;
  border-bottom: 1px solid var(--border-color);
}
.sidebar-logo { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 15px; color: var(--text-primary); text-decoration: none; }
.sidebar-logo span.blue { color: var(--accent-blue); }

.sidebar-env {
  padding: 8px 12px;
  margin: 12px 16px 4px 16px;
  background: rgba(255, 255, 255, 0.03);
  border: 1px solid var(--border-subtle);
  border-radius: 6px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: var(--text-secondary);
}
.env-badge { display: inline-flex; align-items: center; gap: 6px; font-weight: 600; }
.env-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--status-success); }

.sidebar-nav {
  flex: 1;
  padding: 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  overflow-y: auto;
}
.nav-section-title {
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--text-tertiary);
  padding: 12px 8px 6px 8px;
}
.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border-radius: 6px;
  color: var(--text-secondary);
  text-decoration: none;
  font-size: 13px;
  font-weight: 500;
  transition: background 0.15s ease, color 0.15s ease;
  cursor: pointer;
}
.nav-item:hover { background: rgba(255, 255, 255, 0.04); color: var(--text-primary); }
.nav-item.active { background: var(--accent-blue-subtle); color: var(--accent-blue); font-weight: 600; border: 1px solid rgba(79, 140, 255, 0.25); }
.nav-item svg { width: 16px; height: 16px; stroke-width: 1.8; flex-shrink: 0; }

.sidebar-footer {
  padding: 16px;
  border-top: 1px solid var(--border-color);
  font-size: 11px;
  color: var(--text-tertiary);
  display: flex;
  align-items: center;
  justify-content: space-between;
}

/* Main Body Area */
.main-wrapper {
  flex: 1;
  display: flex;
  flex-direction: column;
  height: 100vh;
  overflow: hidden;
  background: var(--bg-base);
}

/* Top Bar */
.topbar {
  height: var(--topbar-height);
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-color);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 28px;
  flex-shrink: 0;
  z-index: 5;
}
.topbar-left { display: flex; align-items: center; gap: 16px; }
.page-title { font-size: 15px; font-weight: 700; color: var(--text-primary); }
.topbar-right { display: flex; align-items: center; gap: 16px; }

.system-status-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  background: var(--status-success-bg);
  color: var(--status-success);
  border: 1px solid var(--status-success-border);
}
.status-pulse { width: 6px; height: 6px; border-radius: 50%; background: var(--status-success); box-shadow: 0 0 8px var(--status-success); }

/* View Container */
.view-container {
  flex: 1;
  overflow-y: auto;
  padding: 28px 32px;
}

/* COMMON UI PRIMITIVES */
.section-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 20px; }
.section-title { font-size: 18px; font-weight: 700; letter-spacing: -0.01em; color: var(--text-primary); }
.section-subtitle { font-size: 13px; color: var(--text-secondary); margin-top: 2px; }

/* Grid Layouts */
.grid-2 { display: grid; grid-template-columns: repeat(2, 1fr); gap: 20px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; }
.grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 20px; }
.grid-main-side { display: grid; grid-template-columns: 2.2fr 1fr; gap: 24px; }

@media (max-width: 1100px) {
  .grid-4 { grid-template-columns: repeat(2, 1fr); }
  .grid-main-side { grid-template-columns: 1fr; }
}

/* Cards */
.card {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 20px;
  position: relative;
}
.card-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; }
.card-title { font-size: 13px; font-weight: 600; color: var(--text-secondary); text-transform: uppercase; letter-spacing: 0.05em; }

/* KPI Cards */
.kpi-card {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}
.kpi-label { font-size: 12px; font-weight: 600; color: var(--text-secondary); text-transform: uppercase; letter-spacing: 0.04em; }
.kpi-value { font-size: 26px; font-weight: 800; color: var(--text-primary); font-variant-numeric: tabular-nums; margin: 6px 0 2px 0; }
.kpi-subtext { font-size: 11px; color: var(--text-tertiary); }

/* Badges */
.badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
}
.badge-success { background: var(--status-success-bg); color: var(--status-success); border: 1px solid var(--status-success-border); }
.badge-warning { background: var(--status-warning-bg); color: var(--status-warning); border: 1px solid var(--status-warning-border); }
.badge-danger { background: var(--status-danger-bg); color: var(--status-danger); border: 1px solid var(--status-danger-border); }
.badge-info { background: var(--accent-blue-subtle); color: var(--accent-blue); border: 1px solid rgba(79, 140, 255, 0.3); }
.badge-neutral { background: rgba(255, 255, 255, 0.06); color: var(--text-secondary); border: 1px solid var(--border-color); }

/* Buttons */
.btn-ui {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 8px 16px;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid transparent;
  transition: all 0.15s ease;
  font-family: inherit;
}
.btn-ui-primary { background: var(--accent-blue-bright); color: #fff; }
.btn-ui-primary:hover { background: var(--accent-blue-deep); }
.btn-ui-secondary { background: rgba(255, 255, 255, 0.05); color: var(--text-primary); border-color: var(--border-color); }
.btn-ui-secondary:hover { background: rgba(255, 255, 255, 0.08); border-color: var(--border-strong); }
.btn-ui-danger { background: var(--status-danger-bg); color: var(--status-danger); border-color: var(--status-danger-border); }
.btn-ui-sm { padding: 4px 10px; font-size: 11px; }

/* Form Controls */
.form-group { display: flex; flex-direction: column; gap: 6px; margin-bottom: 16px; }
.form-label { font-size: 12px; font-weight: 600; color: var(--text-secondary); }
.input-text, .select-ui, .textarea-ui {
  background: rgba(0, 0, 0, 0.3);
  border: 1px solid var(--border-color);
  border-radius: 6px;
  padding: 9px 12px;
  color: var(--text-primary);
  font-size: 13px;
  font-family: inherit;
  outline: none;
  transition: border-color 0.15s ease;
}
.input-text:focus, .select-ui:focus, .textarea-ui:focus { border-color: var(--accent-blue); }

/* Data Tables */
.table-wrapper { width: 100%; overflow-x: auto; border: 1px solid var(--border-color); border-radius: 8px; }
.data-table { width: 100%; border-collapse: collapse; text-align: left; font-size: 13px; }
.data-table th {
  background: var(--bg-surface);
  color: var(--text-tertiary);
  font-weight: 600;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  padding: 10px 16px;
  border-bottom: 1px solid var(--border-color);
}
.data-table td {
  padding: 12px 16px;
  border-bottom: 1px solid var(--border-subtle);
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}
.data-table tr:last-child td { border-bottom: none; }
.data-table tr:hover td { background: rgba(255, 255, 255, 0.02); }
.data-table tr.clickable { cursor: pointer; }

/* Budget Progress Meter */
.budget-meter-container { width: 100%; margin: 8px 0; }
.budget-meter-bar { width: 100%; height: 8px; background: rgba(255, 255, 255, 0.08); border-radius: 4px; overflow: hidden; }
.budget-meter-fill { height: 100%; transition: width 0.3s ease, background 0.3s ease; }
.fill-green { background: var(--status-success); }
.fill-amber { background: var(--status-warning); }
.fill-red { background: var(--status-danger); }

/* Timeline Node */
.timeline { display: flex; flex-direction: column; gap: 0; position: relative; padding-left: 20px; }
.timeline::before { content: ''; position: absolute; top: 12px; bottom: 12px; left: 7px; width: 2px; background: var(--border-color); }
.timeline-item { position: relative; padding: 12px 0 12px 16px; }
.timeline-node { position: absolute; left: -19px; top: 16px; width: 10px; height: 10px; border-radius: 50%; background: var(--bg-card); border: 2px solid var(--accent-blue); z-index: 2; }
.timeline-node.node-danger { border-color: var(--status-danger); background: var(--status-danger-bg); }
.timeline-node.node-success { border-color: var(--status-success); }
.timeline-node.node-warning { border-color: var(--status-warning); }

/* Monospace & Code Formatting */
.mono { font-family: var(--font-mono); font-size: 12px; color: #a5b4fc; }

/* Drawer / Modal Overlay */
.drawer-overlay {
  position: fixed; inset: 0; background: rgba(0, 0, 0, 0.6); backdrop-filter: blur(4px);
  z-index: 100; display: flex; justify-content: flex-end; opacity: 0; pointer-events: none; transition: opacity 0.2s ease;
}
.drawer-overlay.active { opacity: 1; pointer-events: auto; }
.drawer-content {
  width: 560px; max-width: 90vw; height: 100%; background: var(--bg-surface);
  border-left: 1px solid var(--border-strong); padding: 24px; overflow-y: auto;
  transform: translateX(100%); transition: transform 0.25s ease;
}
.drawer-overlay.active .drawer-content { transform: translateX(0); }

.empty-state { text-align: center; padding: 40px 20px; color: var(--text-tertiary); }
.empty-title { font-size: 14px; font-weight: 600; color: var(--text-secondary); margin-bottom: 4px; }
"""

pathlib.Path(r'c:\Users\Rut Patel\OneDrive\Documents\GitHub\c2c\1st_trial\static\app.css').write_text(css_code, encoding='utf-8')
print('Static app.css generated successfully!')
