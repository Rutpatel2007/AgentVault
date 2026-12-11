/* Denial of Wallet (DoW) — Enterprise Application Client */

(function () {
  'use strict';

  // State Store. Everything shown in the UI is loaded from the backend; nothing is seeded.
  const State = {
    activeRoute: 'overview',
    selectedAgentId: null,
    agents: [],
    usageEvents: [],
    attackEvents: [],
    policyActions: [],
    policyRules: [],
    summary: null,
    backendError: null,       // set when /dashboard/overview is unreachable
    simulationResult: null,
    simulationError: null,
    activeSession: null,      // ExecutionSession returned by /digital-twin/runtime/start
    activeLedger: null,       // /digital-twin/runtime/ledger-state for the active session
    firewallDecisions: [],    // real FirewallDecision objects returned by the backend
    firewallError: null,
    pricing: null,            // /digital-twin/pricing
    policy: null,             // /digital-twin/policy/default (EnterprisePolicy)
    loading: false
  };

  // API Integration Layer. Errors are surfaced to the UI, never replaced with invented data.
  async function request(method, url, body) {
    const opts = { method, headers: { 'Content-Type': 'application/json' } };
    if (body !== undefined) opts.body = JSON.stringify(body);
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch (e) { /* empty body */ }
    if (!res.ok) {
      const detail = data && data.detail ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)) : res.statusText;
      throw new Error(`${res.status}: ${detail}`);
    }
    return data;
  }

  const API = {
    loadOverview() { return request('GET', '/dashboard/overview'); },
    loadDefaultPolicy() { return request('GET', '/digital-twin/policy/default'); },
    loadPricing() { return request('GET', '/digital-twin/pricing'); },
    simulateTask(task, policy) { return request('POST', '/digital-twin/simulate', { task, policy }); },
    startSession(task, chosenPlanName, policy, agentId) {
      return request('POST', '/digital-twin/runtime/start', { task, chosen_plan_name: chosenPlanName, policy, agent_id: agentId || null });
    },
    authorizeAction(action) { return request('POST', '/digital-twin/runtime/authorize-action', action); },
    ledgerState(executionId) { return request('GET', `/digital-twin/runtime/ledger-state/${encodeURIComponent(executionId)}`); }
  };

  async function refreshOverview() {
    try {
      const data = await API.loadOverview();
      State.agents = data.agents || [];
      State.usageEvents = data.usage_events || [];
      State.attackEvents = data.attack_events || [];
      State.policyActions = data.policy_actions || [];
      State.policyRules = data.policy_rules || [];
      State.summary = data.summary || null;
      State.backendError = null;
      if (!State.agents.find(a => a.id === State.selectedAgentId)) {
        State.selectedAgentId = State.agents.length ? State.agents[0].id : null;
      }
    } catch (e) {
      State.backendError = 'Dashboard data unavailable (' + e.message + '). Start the full backend (backend/app/main.py) to see agent telemetry.';
    }
    updateStatusBadge();
  }

  async function refreshActiveLedger() {
    if (!State.activeSession) { State.activeLedger = null; return; }
    try {
      State.activeLedger = await API.ledgerState(State.activeSession.execution_id);
    } catch (e) {
      State.activeLedger = null;
    }
  }

  async function bootstrap() {
    const [policy, pricing] = await Promise.allSettled([API.loadDefaultPolicy(), API.loadPricing()]);
    if (policy.status === 'fulfilled') State.policy = policy.value;
    if (pricing.status === 'fulfilled') State.pricing = pricing.value;
    await refreshOverview();
    renderCurrentView();
  }

  function updateStatusBadge() {
    const el = document.getElementById('systemStatus');
    if (!el) return;
    const label = el.querySelector('.status-label');
    let text = 'PROTECTED';
    if (State.backendError) text = 'BACKEND OFFLINE';
    else if (State.summary && State.summary.agents_under_attack > 0) text = `${State.summary.agents_under_attack} AGENT(S) UNDER ATTACK`;
    if (label) label.textContent = text;
    const alarm = text !== 'PROTECTED';
    el.style.color = alarm ? 'var(--status-danger)' : '';
    el.style.borderColor = alarm ? 'var(--status-danger-border)' : '';
    el.style.background = alarm ? 'var(--status-danger-bg)' : '';
  }

  function navigate(route) {
    if (window.location.pathname.startsWith('/app')) {
      history.pushState(null, '', '/app/' + route);
      handleRoute();
    } else {
      window.location.hash = '#/' + route;
    }
  }

  function esc(value) {
    return String(value === undefined || value === null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function emptyState(message) {
    return `<div class="card" style="text-align: center; color: var(--text-tertiary); font-size: 13px; padding: 32px;">${esc(message)}</div>`;
  }

  function errorBanner(message) {
    return message ? `<div style="font-size: 12px; color: var(--status-danger); background: var(--status-danger-bg); border: 1px solid var(--status-danger-border); padding: 10px; border-radius: 6px; margin-bottom: 16px;">${esc(message)}</div>` : '';
  }

  function formatDuration(minutes) {
    if (minutes === null || minutes === undefined) return 'Not burning';
    const m = Math.max(0, Math.round(minutes));
    if (m >= 60 * 24 * 365) return '> 1 year';
    return `${Math.floor(m / 60)}h ${m % 60}m`;
  }

  function riskBadgeClass(level) {
    level = (level || '').toLowerCase();
    if (level === 'critical' || level === 'high') return 'badge-danger';
    if (level === 'medium') return 'badge-warning';
    return 'badge-success';
  }

  function actionBadgeClass(action) {
    action = (action || '').toLowerCase();
    if (action === 'allow') return 'badge-success';
    if (action === 'block' || action === 'error') return 'badge-danger';
    return 'badge-warning';
  }

  // Helper Formatting Functions
  function formatCost(amt) { return '$' + (Number(amt) || 0).toFixed(4); }
  function formatShortCost(amt) { return '$' + (Number(amt) || 0).toFixed(2); }
  function formatNumber(num) { return (Number(num) || 0).toLocaleString(); }

  // Dynamic SPA Router supporting HTML5 History & Hash Fallbacks
  function handleRoute() {
    let route = 'overview';
    const path = window.location.pathname;
    
    if (path.startsWith('/app/')) {
      const sub = path.replace('/app/', '').split('/')[0].split('?')[0];
      if (sub) route = sub;
    } else if (window.location.hash) {
      const hash = window.location.hash.replace('#/', '').split('/')[0];
      if (hash) route = hash;
    }
    
    const validRoutes = ['overview', 'digital-twin', 'executions', 'firewall', 'ledger', 'policies'];
    if (!validRoutes.includes(route)) {
      route = 'overview';
    }

    State.activeRoute = route;

    document.querySelectorAll('.nav-item').forEach(el => {
      const targetRoute = el.getAttribute('data-route');
      if (targetRoute === State.activeRoute) {
        el.classList.add('active');
      } else {
        el.classList.remove('active');
      }
    });

    const pageTitleEl = document.getElementById('pageTitle');
    if (pageTitleEl) {
      const titles = {
        overview: 'Security Control Plane',
        'digital-twin': 'Digital Twin Engine',
        executions: 'Executions & Agent Directory',
        firewall: 'Runtime Economic Firewall',
        ledger: 'Real-Time Economic Ledger',
        policies: 'Enterprise Constraints & Policies'
      };
      pageTitleEl.textContent = titles[State.activeRoute] || 'Security Control Plane';
    }

    renderCurrentView();
  }

  function renderCurrentView() {
    const container = document.getElementById('viewViewport');
    if (!container) return;

    switch (State.activeRoute) {
      case 'digital-twin': renderDigitalTwinView(container); break;
      case 'executions': renderExecutionsView(container); break;
      case 'firewall': renderFirewallView(container); break;
      case 'ledger': renderLedgerView(container); break;
      case 'policies': renderPoliciesView(container); break;
      case 'overview': default: renderOverviewView(container); break;
    }
  }

  // VIEW 1: OVERVIEW / COMMAND CENTER
  function renderOverviewView(container) {
    if (State.backendError) {
      container.innerHTML = errorBanner(State.backendError) + emptyState('No telemetry loaded.');
      return;
    }
    if (!State.agents.length) {
      container.innerHTML = `
        <div class="section-header"><div>
          <div class="section-title">Security Control Plane Overview</div>
          <div class="section-subtitle">Real-time protection status, agent burn rates, and economic resource enforcement</div>
        </div></div>
        ${emptyState('No managed agents yet. Register one with POST /agents/ and send telemetry to POST /events/ (or run a WalletBomb scenario with POST /agents/{id}/simulate).')}`;
      return;
    }

    const activeAgent = State.agents.find(a => a.id === State.selectedAgentId) || State.agents[0];
    const summary = State.summary || {};
    const totalSpend = summary.total_spend !== undefined ? summary.total_spend : State.agents.reduce((sum, a) => sum + (a.actual_spend || 0), 0);
    const totalBlocked = summary.blocked_actions || 0;
    const totalAllowed = summary.allowed_actions || 0;
    const underAttack = summary.agents_under_attack || 0;

    const utilPct = activeAgent.budget > 0 ? Math.min(100, Math.round((activeAgent.actual_spend / activeAgent.budget) * 100)) : 0;
    let fillClass = 'fill-green';
    if (utilPct > 85) fillClass = 'fill-red';
    else if (utilPct > 65) fillClass = 'fill-amber';

    const session = State.activeSession;
    const ledger = State.activeLedger;
    let predictionCard;
    if (session && ledger) {
      const range = ledger.predicted_cost_range || {};
      const dev = ledger.trajectory_deviation_percent;
      predictionCard = `
            <div class="grid-3" style="margin-bottom: 16px;">
              <div style="background: rgba(0,0,0,0.2); padding: 12px; border-radius: 6px; border: 1px solid var(--border-subtle);">
                <div style="font-size: 11px; color: var(--text-tertiary);">STRATEGY PLAN</div>
                <div style="font-weight: 700; color: var(--accent-blue); font-size: 14px; margin-top: 4px;">${esc(ledger.plan_name)}</div>
              </div>
              <div style="background: rgba(0,0,0,0.2); padding: 12px; border-radius: 6px; border: 1px solid var(--border-subtle);">
                <div style="font-size: 11px; color: var(--text-tertiary);">PREDICTED COST</div>
                <div style="font-weight: 700; color: var(--text-primary); font-size: 14px; margin-top: 4px;">${formatCost(ledger.predicted_cost)}</div>
                <div style="font-size: 10px; color: var(--text-tertiary);">${formatCost(range.lower)} – ${formatCost(range.upper)}</div>
              </div>
              <div style="background: rgba(0,0,0,0.2); padding: 12px; border-radius: 6px; border: 1px solid var(--border-subtle);">
                <div style="font-size: 11px; color: var(--text-tertiary);">OBSERVED (ACTUAL + RESERVED)</div>
                <div style="font-weight: 700; color: var(--text-primary); font-size: 14px; margin-top: 4px;">${formatCost(ledger.total_committed_cost)}</div>
              </div>
            </div>
            <div style="font-size: 12px; color: var(--text-secondary);">
              <strong style="color: var(--text-primary);">Trajectory:</strong>
              ${dev === null || dev === undefined ? `No steps recorded yet (${ledger.total_steps} of ${ledger.expected_steps} expected).` : `${dev > 0 ? '+' : ''}${dev}% vs plan after ${ledger.total_steps} of ${ledger.expected_steps} expected steps.`}
              Session <span class="mono">${esc(session.execution_id)}</span> is ${esc(ledger.status)}.
            </div>`;
    } else {
      predictionCard = `<div style="font-size: 12px; color: var(--text-tertiary);">No active execution session. Run a Digital Twin simulation and launch a session to compare its prediction with observed spend.</div>`;
    }

    const html = `
      <div class="section-header">
        <div>
          <div class="section-title">Security Control Plane Overview</div>
          <div class="section-subtitle">Real-time protection status, agent burn rates, and economic resource enforcement</div>
        </div>
        <div style="display: flex; gap: 10px;">
          <select class="select-ui" id="agentSelectOverview" style="width: 220px;">
            ${State.agents.map(a => `<option value="${esc(a.id)}" ${a.id === activeAgent.id ? 'selected' : ''}>${esc(a.name)} (${esc(a.model)})</option>`).join('')}
          </select>
          <button class="btn-ui btn-ui-secondary btn-ui-sm" id="btnOverviewRefresh">↻ Refresh</button>
          <button class="btn-ui btn-ui-primary btn-ui-sm" id="btnOverviewSimulate">+ Simulate Strategy</button>
        </div>
      </div>

      <div class="grid-4" style="margin-bottom: 24px;">
        <div class="kpi-card">
          <div class="kpi-label">Total Observed Spend</div>
          <div class="kpi-value">${formatCost(totalSpend)}</div>
          <div class="kpi-subtext">Across ${State.agents.length} Managed Agents</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Selected Agent Burn Rate</div>
          <div class="kpi-value" style="color: ${activeAgent.risk_level === 'high' || activeAgent.risk_level === 'critical' ? 'var(--status-warning)' : 'var(--text-primary)'};">$${(activeAgent.burn_rate || 0).toFixed(4)}/hr</div>
          <div class="kpi-subtext">Projected 24h: $${(activeAgent.projected_24h || 0).toFixed(2)}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Time to Exhaustion</div>
          <div class="kpi-value">${formatDuration(activeAgent.time_to_exhaustion)}</div>
          <div class="kpi-subtext">Cap: ${formatShortCost(activeAgent.budget)}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Firewall Protection</div>
          <div class="kpi-value" style="color: ${underAttack ? 'var(--status-danger)' : 'var(--status-success)'};">${underAttack ? underAttack + ' UNDER ATTACK' : 'PROTECTED'}</div>
          <div class="kpi-subtext">${totalAllowed} Allowed / ${totalBlocked} Blocked</div>
        </div>
      </div>

      <div class="grid-main-side">
        <div style="display: flex; flex-direction: column; gap: 24px;">
          
          <div class="card">
            <div class="card-header">
              <div class="card-title">Agent Resource & Burn Rate Status</div>
              <span class="badge ${(activeAgent.status || 'active') === 'active' ? 'badge-success' : 'badge-warning'}">${esc((activeAgent.status || 'active').toUpperCase())}</span>
            </div>

            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px;">
              <div>
                <div style="font-size: 11px; color: var(--text-tertiary);">AGENT IDENTITY</div>
                <div style="font-size: 15px; font-weight: 700; color: var(--text-primary); margin-top: 2px;">${esc(activeAgent.name)}</div>
                <div class="mono" style="font-size: 11px; margin-top: 2px;">Model: ${esc(activeAgent.model)}</div>
              </div>
              <div style="text-align: right;">
                <div style="font-size: 11px; color: var(--text-tertiary);">RISK SCORE</div>
                <div style="font-size: 18px; font-weight: 800; color: ${activeAgent.risk_score >= 60 ? 'var(--status-danger)' : (activeAgent.risk_score >= 30 ? 'var(--status-warning)' : 'var(--status-success)')};">${Math.round(activeAgent.risk_score || 0)} / 100 (${esc((activeAgent.risk_level || 'low').toUpperCase())})</div>
              </div>
            </div>

            <div class="budget-meter-container">
              <div style="display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 4px;">
                <span style="color: var(--text-secondary);">Budget Utilization</span>
                <span style="font-weight: 700;">${formatCost(activeAgent.actual_spend)} / ${formatShortCost(activeAgent.budget)} (${utilPct}%)</span>
              </div>
              <div class="budget-meter-bar">
                <div class="budget-meter-fill ${fillClass}" style="width: ${utilPct}%;"></div>
              </div>
            </div>
          </div>

          <div class="card">
            <div class="card-header">
              <div class="card-title">Digital Twin Prediction vs Observed Reality</div>
              ${session ? `<span class="badge badge-info">${esc(session.selected_plan.selected_model)}</span>` : ''}
            </div>
            ${predictionCard}
          </div>
        </div>

        <div>
          <div class="card">
            <div class="card-header">
              <div class="card-title">Recent Policy & Security Events</div>
            </div>
            <div class="timeline" style="max-height: 420px; overflow-y: auto;">
              ${State.policyActions.length ? State.policyActions.map(pa => `
                <div class="timeline-item">
                  <div class="timeline-node ${pa.action === 'allow' ? 'node-success' : (pa.action === 'block' ? 'node-danger' : 'node-warning')}"></div>
                  <div style="display: flex; justify-content: space-between; align-items: center;">
                    <span class="badge ${actionBadgeClass(pa.action)}">${esc(String(pa.action).toUpperCase())}</span>
                    <span style="font-size: 10px; color: var(--text-tertiary);">${esc(new Date(pa.timestamp).toLocaleString())}</span>
                  </div>
                  <div style="font-size: 12px; font-weight: 600; margin-top: 4px;">${esc(pa.reason)}</div>
                </div>
              `).join('') : '<div style="font-size: 12px; color: var(--text-tertiary);">No policy actions recorded yet.</div>'}
            </div>
          </div>
        </div>
      </div>
    `;

    container.innerHTML = html;

    const selectAgent = document.getElementById('agentSelectOverview');
    if (selectAgent) {
      selectAgent.onchange = (e) => {
        State.selectedAgentId = e.target.value;
        renderOverviewView(container);
      };
    }
    const btnRefresh = document.getElementById('btnOverviewRefresh');
    if (btnRefresh) btnRefresh.onclick = async () => {
      await Promise.all([refreshOverview(), refreshActiveLedger()]);
      renderOverviewView(container);
    };
    const btnSim = document.getElementById('btnOverviewSimulate');
    if (btnSim) btnSim.onclick = () => { navigate('digital-twin'); };
  }

  // VIEW 2: DIGITAL TWIN ENGINE
  function renderDigitalTwinView(container) {
    const sim = State.simulationResult;

    const html = `
      <div class="section-header">
        <div>
          <div class="section-title">Digital Twin Simulation Engine</div>
          <div class="section-subtitle">Simulate execution strategies, predict costs, and evaluate policy admissibility before spending real budget</div>
        </div>
      </div>

      <div class="grid-main-side">
        <div style="display: flex; flex-direction: column; gap: 24px;">
          <div class="card">
            <div class="card-header"><div class="card-title">Task Prompt Specification</div></div>

            <div class="form-group">
              <label class="form-label">User Prompt / Requirement</label>
              <textarea class="textarea-ui" id="simTaskDesc" rows="3" placeholder="Enter task prompt e.g. Perform deep competitive intelligence search for AI security SaaS"></textarea>
            </div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">Task Complexity</label>
                <select class="select-ui" id="simComplexity">
                  <option value="medium" selected>Medium Complexity (Standard Search & Analysis)</option>
                  <option value="simple">Simple Complexity (Direct Query)</option>
                  <option value="complex">Complex Multi-Hop Research Task</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label">Enterprise Budget Ceiling ($)</label>
                <input type="number" step="0.50" class="input-text" id="simMaxCost" value="${State.policy ? State.policy.max_cost : ''}">
              </div>
            </div>

            <button class="btn-ui btn-ui-primary" id="btnRunSim" style="width: 100%;">
              ${State.loading ? '<div class="loading-spinner"></div> Simulating Execution Strategies...' : '⚡ Run Digital Twin Simulation'}
            </button>
          </div>

          ${errorBanner(State.simulationError)}
          ${sim ? `
            <div class="card">
              <div class="card-header">
                <div class="card-title">Generated Execution Strategies</div>
                <span class="badge badge-info">${sim.plans.length} Plans Evaluated</span>
              </div>

              <div class="grid-3" style="margin-bottom: 20px;">
                ${sim.plans.map(p => `
                  <div class="card" style="background: rgba(0,0,0,0.3); border-color: ${p.is_policy_admissible ? (p.plan_name === sim.recommended_plan?.plan_name ? 'var(--accent-blue)' : 'var(--border-color)') : 'var(--status-danger-border)'};">
                    <div style="display: flex; justify-content: space-between; margin-bottom: 8px;">
                      <span style="font-weight: 700; font-size: 14px;">${p.plan_name}</span>
                      <span class="badge ${p.is_policy_admissible ? 'badge-success' : 'badge-danger'}">${p.is_policy_admissible ? 'ADMISSIBLE' : 'REJECTED'}</span>
                    </div>

                    <div class="mono" style="font-size: 11px; color: var(--accent-blue); margin-bottom: 12px;">${p.selected_model}</div>

                    <div style="display: flex; flex-direction: column; gap: 6px; font-size: 12px; margin-bottom: 12px;">
                      <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Est. Cost:</span><strong style="color: var(--text-primary);">${formatCost(p.estimated_cost)}</strong></div>
                      <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">With Retries:</span><strong>${formatCost(p.cost_range_upper)}</strong></div>
                      <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Quality Score:</span><strong>${p.estimated_quality_score} / 100</strong></div>
                      <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Risk Score:</span><strong>${p.estimated_risk_score} / 100</strong></div>
                      <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Tool Calls:</span><strong>${p.expected_tool_calls}</strong></div>
                      <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Tokens:</span><strong>${formatNumber(p.expected_input_tokens + p.expected_output_tokens)}</strong></div>
                    </div>

                    ${!p.is_policy_admissible ? `
                      <div style="font-size: 11px; color: var(--status-danger); background: var(--status-danger-bg); padding: 6px; border-radius: 4px;">
                        ⚠️ ${esc(p.rejection_reasons[0])}
                      </div>
                    ` : ''}
                  </div>
                `).join('')}
              </div>

              ${sim.recommended_plan ? `
                <div style="background: rgba(59, 130, 246, 0.08); border: 1px solid rgba(79, 140, 255, 0.3); border-radius: 6px; padding: 16px; display: flex; align-items: center; justify-content: space-between;">
                  <div>
                    <div style="font-size: 11px; color: var(--accent-blue); font-weight: 700;">SELECTED OPTIMAL SAFE PLAN</div>
                    <div style="font-size: 16px; font-weight: 800; margin-top: 2px;">${esc(sim.recommended_plan.plan_name)} (${formatCost(sim.recommended_plan.estimated_cost)})</div>
                    <div style="font-size: 12px; color: var(--text-secondary); margin-top: 4px;">${esc(sim.selection_explanation)}</div>
                  </div>
                  <button class="btn-ui btn-ui-primary" id="btnLaunchFromTwin">🚀 Launch Agent Session</button>
                </div>
              ` : `<div style="font-size: 12px; color: var(--status-danger);">${esc(sim.selection_explanation)}</div>`}
            </div>
          ` : ''}
        </div>

        <div>
          <div class="card">
            <div class="card-header"><div class="card-title">Digital Twin Engine</div></div>
            <div style="font-size: 12px; color: var(--text-secondary); line-height: 1.6; display: flex; flex-direction: column; gap: 10px;">
              <div><strong style="color: var(--text-primary);">Simulates before spend:</strong> Evaluates candidate execution plans prior to live API execution.</div>
              <div><strong style="color: var(--text-primary);">Cost Envelope:</strong> ${sim && sim.recommended_plan ? `Recommended plan costs ${formatCost(sim.recommended_plan.cost_range_lower)} – ${formatCost(sim.recommended_plan.cost_range_upper)} depending on how many budgeted retries fire.` : 'Each plan reports a cost range from no retries to every budgeted retry firing.'}</div>
              <div><strong style="color: var(--text-primary);">Policy Enforcement:</strong> Rejects plans violating budget or quality floors.</div>
            </div>
          </div>
        </div>
      </div>
    `;

    container.innerHTML = html;

    const btnSim = document.getElementById('btnRunSim');
    if (btnSim) {
      btnSim.onclick = async () => {
        const desc = document.getElementById('simTaskDesc').value || "Perform competitive intelligence research for AI SaaS";
        const comp = document.getElementById('simComplexity').value;
        const maxCostRaw = parseFloat(document.getElementById('simMaxCost').value);

        State.loading = true;
        renderDigitalTwinView(container);

        const policy = State.policy ? { ...State.policy } : null;
        if (policy && !isNaN(maxCostRaw)) policy.max_cost = maxCostRaw;
        try {
          State.simulationResult = await API.simulateTask({ description: desc, complexity_level: comp }, policy);
          State.simulationError = null;
        } catch (e) {
          State.simulationResult = null;
          State.simulationError = 'Simulation failed: ' + e.message;
        }
        State.loading = false;
        renderDigitalTwinView(container);
      };
    }

    const btnLaunch = document.getElementById('btnLaunchFromTwin');
    if (btnLaunch) {
      btnLaunch.onclick = async () => {
        try {
          State.activeSession = await API.startSession(sim.task, sim.recommended_plan.plan_name, sim.policy, State.selectedAgentId);
          State.firewallDecisions = [];
          State.firewallError = null;
          await refreshActiveLedger();
        } catch (e) {
          State.simulationError = 'Could not start session: ' + e.message;
          renderDigitalTwinView(container);
          return;
        }
        navigate('firewall');
      };
    }
  }

  // VIEW 3: EXECUTIONS DIRECTORY
  function renderExecutionsView(container) {
    if (State.backendError) { container.innerHTML = errorBanner(State.backendError); return; }
    const html = `
      <div class="section-header">
        <div>
          <div class="section-title">Executions & Managed Agent Directory</div>
          <div class="section-subtitle">Database view of public.agents and live runtime metrics</div>
        </div>
      </div>

      <div class="card" style="padding: 0; overflow: hidden;">
        <div class="table-wrapper">
          <table class="data-table">
            <thead>
              <tr>
                <th>Agent ID</th>
                <th>Agent Name</th>
                <th>Model</th>
                <th>Status</th>
                <th>Actual Spend</th>
                <th>Budget Cap</th>
                <th>Burn Rate</th>
                <th>Risk Level</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${State.agents.length ? State.agents.map(a => `
                <tr class="clickable" onclick="window.openAgentDrawer('${esc(a.id)}')">
                  <td class="mono">${esc(a.id)}</td>
                  <td style="font-weight: 700;">${esc(a.name)}</td>
                  <td class="mono" style="color: var(--accent-blue);">${esc(a.model)}</td>
                  <td><span class="badge ${(a.status || 'active') === 'active' ? 'badge-success' : 'badge-warning'}">${esc((a.status || 'active').toUpperCase())}</span></td>
                  <td class="mono" style="font-weight: 700;">${formatCost(a.actual_spend)}</td>
                  <td class="mono">${formatShortCost(a.budget)}</td>
                  <td class="mono">$${(a.burn_rate || 0).toFixed(4)}/hr</td>
                  <td><span class="badge ${riskBadgeClass(a.risk_level)}">${esc((a.risk_level || 'low').toUpperCase())} (${Math.round(a.risk_score || 0)})</span></td>
                  <td><button class="btn-ui btn-ui-secondary btn-ui-sm">Inspect Cockpit</button></td>
                </tr>
              `).join('') : '<tr><td colspan="9" style="text-align: center; color: var(--text-tertiary);">No managed agents.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;

    container.innerHTML = html;
  }

  window.openAgentDrawer = function (agentId) {
    const agent = State.agents.find(a => a.id === agentId);
    if (!agent) return;

    const overlay = document.getElementById('drawerOverlay');
    const drawerContent = document.getElementById('drawerContent');

    if (overlay && drawerContent) {
      const usage = State.usageEvents.filter(e => e.agent_id === agentId);
      const attacks = State.attackEvents.filter(e => e.agent_id === agentId);

      drawerContent.innerHTML = `
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px;">
          <div>
            <div style="font-size: 11px; color: var(--text-tertiary);">AGENT COCKPIT INSPECTOR</div>
            <div style="font-size: 18px; font-weight: 800; color: var(--text-primary);">${esc(agent.name)}</div>
          </div>
          <button class="btn-ui btn-ui-secondary btn-ui-sm" onclick="window.closeDrawer()">✕ Close</button>
        </div>

        <div class="grid-2" style="margin-bottom: 20px;">
          <div style="background: rgba(0,0,0,0.3); padding: 12px; border-radius: 6px;">
            <div style="font-size: 11px; color: var(--text-tertiary);">ACTUAL SPEND</div>
            <div style="font-size: 18px; font-weight: 800; color: var(--text-primary);">${formatCost(agent.actual_spend)}</div>
          </div>
          <div style="background: rgba(0,0,0,0.3); padding: 12px; border-radius: 6px;">
            <div style="font-size: 11px; color: var(--text-tertiary);">BURN RATE</div>
            <div style="font-size: 18px; font-weight: 800; color: var(--status-warning);">$${(agent.burn_rate || 0).toFixed(4)}/hr</div>
          </div>
        </div>

        <div style="font-size: 14px; font-weight: 700; margin-bottom: 10px;">Live Detections</div>
        <div style="display: flex; flex-direction: column; gap: 10px; margin-bottom: 20px;">
          ${(agent.active_detections || []).length ? agent.active_detections.map(d => `
            <div style="background: var(--status-danger-bg); border: 1px solid var(--status-danger-border); padding: 10px; border-radius: 6px;">
              <div style="display: flex; justify-content: space-between; font-size: 12px; font-weight: 700; color: var(--status-danger);">
                <span>⚠️ ${esc(d.attack_type)}</span><span>Score: ${esc(d.severity)}/100</span>
              </div>
              <div style="font-size: 11px; color: var(--text-primary); margin-top: 4px;">${esc(d.description)}</div>
            </div>
          `).join('') : '<div style="font-size: 12px; color: var(--text-tertiary);">No detector is currently firing for this agent.</div>'}
        </div>

        <div style="font-size: 14px; font-weight: 700; margin-bottom: 10px;">Recorded Attack Events</div>
        <div style="display: flex; flex-direction: column; gap: 10px; margin-bottom: 20px;">
          ${attacks.length > 0 ? attacks.map(atk => `
            <div style="background: var(--status-danger-bg); border: 1px solid var(--status-danger-border); padding: 10px; border-radius: 6px;">
              <div style="display: flex; justify-content: space-between; font-size: 12px; font-weight: 700; color: var(--status-danger);">
                <span>⚠️ ${esc(atk.attack_type)}</span>
                <span>Severity: ${esc(atk.severity)}/100 · Confidence: ${esc(atk.confidence)}%</span>
              </div>
              <div style="font-size: 11px; color: var(--text-primary); margin-top: 4px;">${esc((atk.details || {}).description)}</div>
            </div>
          `).join('') : '<div style="font-size: 12px; color: var(--text-tertiary);">No attack events detected for this agent.</div>'}
        </div>

        <div style="font-size: 14px; font-weight: 700; margin-bottom: 10px;">Recent Usage Log</div>
        <div class="timeline">
          ${usage.length ? usage.slice(0, 50).map(u => `
            <div class="timeline-item">
              <div class="timeline-node node-success"></div>
              <div style="font-size: 12px; font-weight: 600;">${esc(String(u.provider).toUpperCase())} ${esc(u.operation)} · ${esc(u.model)}</div>
              <div style="font-size: 11px; color: var(--text-secondary);">Cost: ${formatCost(u.actual_cost)} | Tokens: ${formatNumber((u.input_tokens || 0) + (u.output_tokens || 0))} | Latency: ${u.latency_ms !== undefined && u.latency_ms !== null ? u.latency_ms + 'ms' : '—'}</div>
            </div>
          `).join('') : '<div style="font-size: 12px; color: var(--text-tertiary);">No usage recorded.</div>'}
        </div>
      `;
      overlay.classList.add('active');
    }
  };

  // VIEW 4: RUNTIME ECONOMIC FIREWALL
  function renderFirewallView(container) {
    const session = State.activeSession;
    const policy = session ? session.policy : State.policy;
    const llmModels = State.pricing ? Object.keys(State.pricing.llm_pricing) : [];
    const toolProviders = State.pricing ? Object.keys(State.pricing.tool_pricing) : [];
    const describeTool = (p) => {
      const rates = State.pricing.tool_pricing[p];
      const [k, v] = Object.entries(rates)[0];
      return `${p} ($${v} ${k.replace(/_/g, ' ')})`;
    };
    const describeModel = (m) => {
      const r = State.pricing.llm_pricing[m];
      return `${m} ($${r.input_per_1m} in / $${r.output_per_1m} out per 1M)`;
    };

    const ledger = State.activeLedger;

    const html = `
      <div class="section-header">
        <div>
          <div class="section-title">Runtime Economic Firewall</div>
          <div class="section-subtitle">Deterministic pre-execution gateway: every action is priced and checked against the selected plan before any provider is called</div>
        </div>
      </div>

      ${errorBanner(State.firewallError)}

      <div class="grid-main-side">
        <div style="display: flex; flex-direction: column; gap: 24px;">
          ${session ? `
          <div class="card">
            <div class="card-header">
              <div class="card-title">Test Proposed Action Pre-Execution</div>
              <span class="badge badge-info mono">${esc(session.execution_id)}</span>
            </div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">Call Kind</label>
                <select class="select-ui" id="fwActionType">
                  <option value="new">New call</option>
                  <option value="retry">Retry of a failed call</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label">Provider / Model</label>
                <select class="select-ui" id="fwProvider">
                  ${toolProviders.map(p => `<option value="tool:${esc(p)}">${esc(describeTool(p))}</option>`).join('')}
                  ${llmModels.map(m => `<option value="llm:${esc(m)}">${esc(describeModel(m))}</option>`).join('')}
                  <option value="tool:unrecognized_provider">Unknown Provider (fail-closed check)</option>
                </select>
              </div>
            </div>

            <div class="grid-2">
              <div class="form-group">
                <label class="form-label">Units (tool) / Input Tokens (LLM)</label>
                <input type="number" min="0" class="input-text" id="fwUnits" value="1">
              </div>
              <div class="form-group">
                <label class="form-label">Output Tokens (LLM only)</label>
                <input type="number" min="0" class="input-text" id="fwOutput" value="0">
              </div>
            </div>

            <button class="btn-ui btn-ui-primary" id="btnTestFirewall" style="width: 100%;">
              🛡️ Test Firewall Pre-Execution Check
            </button>
          </div>` : emptyState('No active execution session. Run a Digital Twin simulation and click "Launch Agent Session" to get a plan the firewall can enforce.')}

          <div class="card">
            <div class="card-header">
              <div class="card-title">Firewall Decisions (this session)</div>
            </div>
            <div style="display: flex; flex-direction: column; gap: 12px;">
              ${State.firewallDecisions.length ? State.firewallDecisions.map(d => `
                <div style="background: rgba(0,0,0,0.3); border: 1px solid ${d.decision === 'ALLOW' ? 'var(--status-success-border)' : 'var(--status-danger-border)'}; padding: 12px; border-radius: 6px;">
                  <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
                    <span class="badge ${actionBadgeClass(d.decision)}">${esc(d.decision)}</span>
                    <span style="font-size: 11px; color: var(--text-tertiary);">${esc(new Date(d.timestamp).toLocaleTimeString())}</span>
                  </div>
                  <div style="font-size: 12px; color: var(--text-secondary);">Action cost ${formatCost(d.estimated_action_cost)} → projected ${formatCost(d.projected_cost)} of ${formatCost(d.allowed_budget)} budget</div>
                  <div style="font-size: 12px; font-weight: 600; color: var(--text-primary); margin-top: 4px;">${d.reasons.length ? esc(d.reasons.join('; ')) : 'Within all plan limits.'}</div>
                </div>
              `).join('') : '<div style="font-size: 12px; color: var(--text-tertiary);">No actions evaluated yet.</div>'}
            </div>
          </div>
        </div>

        <div>
          <div class="card">
            <div class="card-header"><div class="card-title">${session ? 'Enforced Plan Limits' : 'Default Policy'}</div></div>
            ${session ? `
            <div style="font-size: 12px; display: flex; flex-direction: column; gap: 10px;">
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Plan:</span><strong>${esc(session.selected_plan.plan_name)}</strong></div>
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Plan Budget:</span><strong>${formatCost(session.selected_plan.estimated_cost)}</strong></div>
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Committed:</span><strong>${ledger ? formatCost(ledger.total_committed_cost) : '—'}</strong></div>
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Max Tokens:</span><strong>${formatNumber(Math.min(session.selected_plan.expected_input_tokens + session.selected_plan.expected_output_tokens, policy.max_tokens))}</strong></div>
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Max LLM Calls:</span><strong>${session.selected_plan.expected_llm_calls}</strong></div>
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Max Tool Calls:</span><strong>${Math.min(session.selected_plan.expected_tool_calls, policy.max_tool_calls)}</strong></div>
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Fail Closed:</span><strong style="color: var(--status-success);">ACTIVE</strong></div>
            </div>` : (policy ? `
            <div style="font-size: 12px; display: flex; flex-direction: column; gap: 10px;">
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Max Budget:</span><strong>$${policy.max_cost.toFixed(2)}</strong></div>
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Max Tokens:</span><strong>${formatNumber(policy.max_tokens)}</strong></div>
              <div style="display: flex; justify-content: space-between;"><span style="color: var(--text-secondary);">Max Tool Calls:</span><strong>${policy.max_tool_calls}</strong></div>
            </div>` : '<div style="font-size: 12px; color: var(--text-tertiary);">Policy unavailable.</div>')}
          </div>
        </div>
      </div>
    `;

    container.innerHTML = html;

    const btnTest = document.getElementById('btnTestFirewall');
    if (btnTest) {
      btnTest.onclick = async () => {
        const actType = document.getElementById('fwActionType').value;
        const [kind, name] = document.getElementById('fwProvider').value.split(':');
        const units = Math.max(0, parseInt(document.getElementById('fwUnits').value, 10) || 0);
        const output = Math.max(0, parseInt(document.getElementById('fwOutput').value, 10) || 0);

        const action = { execution_id: session.execution_id, action_type: actType === 'retry' ? 'retry' : (kind === 'llm' ? 'llm_call' : 'tool_call') };
        if (kind === 'llm') {
          Object.assign(action, { provider: 'gemini', model: name, input_tokens: units, output_tokens: output, units: 1 });
        } else {
          Object.assign(action, { provider: name, operation: 'execute', units: units });
        }

        try {
          const decision = await API.authorizeAction(action);
          State.firewallDecisions.unshift(decision);
          State.firewallError = null;
        } catch (e) {
          State.firewallError = 'Firewall request failed: ' + e.message;
        }
        await Promise.all([refreshActiveLedger(), refreshOverview()]);
        renderFirewallView(container);
      };
    }
  }

  // VIEW 5: REAL-TIME ECONOMIC LEDGER
  function renderLedgerView(container) {
    if (State.backendError) { container.innerHTML = errorBanner(State.backendError); return; }
    const totalSpend = State.usageEvents.reduce((sum, e) => sum + (e.actual_cost || 0), 0);

    const html = `
      <div class="section-header">
        <div>
          <div class="section-title">Real-Time Economic Ledger</div>
          <div class="section-subtitle">Authoritative, immutable transaction log of actual usage (public.usage_events)</div>
        </div>
      </div>

      <div class="grid-4" style="margin-bottom: 24px;">
        <div class="kpi-card">
          <div class="kpi-label">Authoritative Spend</div>
          <div class="kpi-value">${formatCost(totalSpend)}</div>
          <div class="kpi-subtext">Decimal Monetary Sum</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Total Usage Events</div>
          <div class="kpi-value" style="color: var(--status-success);">${State.usageEvents.length}</div>
          <div class="kpi-subtext">Most recent ${State.usageEvents.length} of ${State.summary ? State.summary.total_events : State.usageEvents.length}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Total Tokens Tracked</div>
          <div class="kpi-value">${formatNumber(State.usageEvents.reduce((sum, e) => sum + (e.input_tokens || 0) + (e.output_tokens || 0), 0))}</div>
          <div class="kpi-subtext">Input & Output Tokens</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Tool Calls Tracked</div>
          <div class="kpi-value">${State.usageEvents.reduce((sum, e) => sum + (e.tool_calls || 0), 0)}</div>
          <div class="kpi-subtext">External API Calls</div>
        </div>
      </div>

      <div class="card" style="padding: 0; overflow: hidden;">
        <div class="table-wrapper">
          <table class="data-table">
            <thead>
              <tr>
                <th>Event ID</th>
                <th>Agent Name</th>
                <th>Provider / Operation</th>
                <th>Tokens / Units</th>
                <th>Latency</th>
                <th>Actual Cost</th>
                <th>Timestamp</th>
              </tr>
            </thead>
            <tbody>
              ${State.usageEvents.length ? State.usageEvents.map(e => `
                <tr>
                  <td class="mono">${esc(e.id)}</td>
                  <td style="font-weight: 600;">${esc(e.agent_name || e.agent_id)}</td>
                  <td><strong style="color: var(--accent-blue);">${esc(String(e.provider).toUpperCase())}</strong> (${esc(e.operation)}) <span class="mono" style="font-size: 11px;">${esc(e.model)}</span></td>
                  <td class="mono">${(e.input_tokens || 0) + (e.output_tokens || 0) > 0 ? formatNumber((e.input_tokens || 0) + (e.output_tokens || 0)) + ' tokens' : (e.tool_calls || 0) + ' tool calls'}</td>
                  <td class="mono">${e.latency_ms !== undefined && e.latency_ms !== null ? e.latency_ms + 'ms' : '—'}</td>
                  <td class="mono" style="font-weight: 700;">${formatCost(e.actual_cost)}</td>
                  <td style="font-size: 11px; color: var(--text-tertiary);">${esc(new Date(e.timestamp).toLocaleString())}</td>
                </tr>
              `).join('') : '<tr><td colspan="7" style="text-align: center; color: var(--text-tertiary);">No usage events recorded.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;

    container.innerHTML = html;
  }

  // VIEW 6: ENTERPRISE POLICIES
  function renderPoliciesView(container) {
    const p = State.policy;
    const html = `
      <div class="section-header">
        <div>
          <div class="section-title">Enterprise Economic Policies</div>
          <div class="section-subtitle">Hard enforcement rules and the risk-to-action mapping used by the policy engine</div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div class="card-title">Active Security Constraints</div>
            <span class="badge ${p ? 'badge-success' : 'badge-warning'}">${p ? esc(p.policy_id) : 'UNAVAILABLE'}</span>
          </div>
          ${p ? `
          <div style="display: flex; flex-direction: column; gap: 14px; font-size: 13px;">
            <div style="display: flex; justify-content: space-between; border-bottom: 1px solid var(--border-subtle); padding-bottom: 8px;">
              <span style="color: var(--text-secondary);">Max Budget Cap ($):</span>
              <strong style="color: var(--text-primary);">$${p.max_cost.toFixed(2)}</strong>
            </div>
            <div style="display: flex; justify-content: space-between; border-bottom: 1px solid var(--border-subtle); padding-bottom: 8px;">
              <span style="color: var(--text-secondary);">Max Token Limit:</span>
              <strong>${formatNumber(p.max_tokens)} tokens</strong>
            </div>
            <div style="display: flex; justify-content: space-between; border-bottom: 1px solid var(--border-subtle); padding-bottom: 8px;">
              <span style="color: var(--text-secondary);">Max Steps / Tool Calls / Retries:</span>
              <strong>${p.max_steps} / ${p.max_tool_calls} / ${p.max_retries}</strong>
            </div>
            <div style="display: flex; justify-content: space-between; border-bottom: 1px solid var(--border-subtle); padding-bottom: 8px;">
              <span style="color: var(--text-secondary);">Allowed Models:</span>
              <strong class="mono" style="font-size: 11px;">${esc(p.allowed_models.join(', '))}</strong>
            </div>
            <div style="display: flex; justify-content: space-between;">
              <span style="color: var(--text-secondary);">Quality Floor / Risk Ceiling:</span>
              <strong>${p.min_quality} / ${p.max_risk}</strong>
            </div>
          </div>` : '<div style="font-size: 12px; color: var(--text-tertiary);">Could not load the default policy from the backend.</div>'}
        </div>

        <div class="card">
          <div class="card-header"><div class="card-title">Policy Action Triggers</div></div>
          <div style="display: flex; flex-direction: column; gap: 10px;">
            ${State.policyRules.length ? State.policyRules.map(r => `
              <div style="display: flex; justify-content: space-between; background: rgba(0,0,0,0.3); padding: 10px; border-radius: 6px;"><span>${esc(r.condition)}</span><span class="badge ${actionBadgeClass(r.action)}">${esc(r.action)}</span></div>
            `).join('') : '<div style="font-size: 12px; color: var(--text-tertiary);">Policy rules are served by the full backend (/dashboard/overview).</div>'}
          </div>
        </div>
      </div>
    `;

    container.innerHTML = html;
  }

  // App Initialization & Intercept Nav Clicks
  document.addEventListener('click', function (e) {
    const link = e.target.closest('a.nav-item');
    if (link) {
      const href = link.getAttribute('href');
      if (href && href.startsWith('/app/')) {
        e.preventDefault();
        history.pushState(null, '', href);
        handleRoute();
      }
    }
  });

  window.addEventListener('popstate', handleRoute);
  window.addEventListener('hashchange', handleRoute);
  window.addEventListener('DOMContentLoaded', () => { handleRoute(); bootstrap(); });
})();
