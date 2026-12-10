// Browser test of every console page against a real gateway with demo traffic (see demo-gateway.sh).
// Signs in as the seeded admin, exercises the real actions of each page, records console errors and takes
// screenshots at desktop, tablet and phone sizes. Run: node e2e/console-pages.cjs
const { chromium } = require('playwright');
const fs = require('fs');
const BASE = process.env.CONSOLE_URL || 'http://127.0.0.1:8765';
const OUT = process.env.SCREENSHOT_DIR || '/tmp/console-pages';
fs.mkdirSync(OUT, { recursive: true });
const results = [];
const check = (name, ok, info = '') => results.push(`${ok ? 'PASS' : 'FAIL'} ${name}${info ? ' :: ' + info : ''}`);

async function signIn(page) {
  await page.goto(BASE + '/login');
  await page.fill('#username', 'rut');
  await page.fill('#password', 'correct horse battery');
  await page.click('button:has-text("Sign in")');
  await page.waitForURL('**/dashboard');
}

async function settle(page) {
  await page.waitForLoadState('networkidle').catch(() => {});
  await page.waitForTimeout(600);
}

(async () => {
  const browser = await browser_();
  async function browser_() { return chromium.launch(); }
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, acceptDownloads: true });
  const page = await ctx.newPage();
  const errors = [];
  page.on('console', (m) => { if (m.type() === 'error') errors.push(`${page.url()} :: ${m.text()}`); });
  page.on('pageerror', (e) => errors.push(`${page.url()} :: ${e}`));
  await signIn(page);

  // Overview: KPIs and charts from /admin/spend, include mock projects off by default
  await page.getByText('Spend over time').waitFor();
  await page.getByText('Requests by outcome').waitFor();
  await settle(page);
  const kpi = await page.locator('text=Spend (settled)').locator('..').locator('..').textContent();
  check('overview shows settled spend KPI', /\$/.test(kpi), kpi.slice(0, 80));
  await page.getByRole('radio', { name: '1h' }).click();
  await settle(page);
  const bars = await page.locator('.recharts-bar-rectangle').count();
  check('requests chart renders bars from real traffic', bars > 0, `${bars} bars`);
  await page.screenshot({ path: `${OUT}/10-overview.png`, fullPage: true });
  await page.getByRole('button', { name: 'Table view' }).first().click();
  check('chart has a table view', (await page.locator('table').first().locator('tr').count()) > 1);
  await page.getByRole('button', { name: 'Chart view' }).first().click();

  // Live Monitor: polling feed, filters, request drawer with trace
  await page.locator('aside nav').getByRole('link', { name: 'Live Monitor' }).click();
  await page.getByText('Polling').first().waitFor();
  await settle(page);
  const rows = await page.locator('tbody tr').count();
  check('monitor lists requests', rows > 10, `${rows} rows`);
  await page.screenshot({ path: `${OUT}/20-monitor.png` });
  await page.locator('tbody tr', { hasText: 'completed' }).first().click();
  await page.getByText('Lifecycle').waitFor();
  await page.getByText('Budget reserved').first().waitFor();
  check('request drawer shows the lifecycle trace', true);
  await page.screenshot({ path: `${OUT}/21-monitor-request.png` });
  await page.keyboard.press('Escape');
  await page.selectOption('select:near(:text("Decision"))', 'BLOCK').catch(async () => {
    await page.locator('label:has-text("Decision") select').selectOption('BLOCK');
  });
  await settle(page);
  const blockedOnly = await page.locator('tbody tr').allTextContents();
  check('decision filter applies on the server', blockedOnly.length > 0 && blockedOnly.every((t) => /Block|Throttle/.test(t)), `${blockedOnly.length} rows`);
  await page.getByRole('button', { name: 'Pause' }).click();
  check('polling can be paused', (await page.getByText('Paused').count()) > 0);

  // Projects: list, detail, key creation shown once, reconciliation
  await page.locator('aside nav').getByRole('link', { name: 'Projects' }).click();
  await page.getByRole('link', { name: 'Research Agents' }).click();
  await page.getByRole('tab', { name: 'Overview' }).waitFor();
  await settle(page);
  await page.screenshot({ path: `${OUT}/30-project-detail.png` });
  await page.getByRole('tab', { name: 'API keys' }).click();
  await page.getByRole('button', { name: 'New key' }).click();
  await page.fill('#key-name', 'console-test');
  await page.getByRole('button', { name: 'Create key' }).click();
  const shown = await page.locator('code').first().textContent();
  check('new key is shown once', /^dow_sk_/.test(shown.trim()), shown.slice(0, 12));
  await page.screenshot({ path: `${OUT}/31-key-created.png` });
  await page.getByRole('button', { name: 'I have stored it' }).click();
  await page.getByRole('button', { name: /Revoke console-test/ }).click();
  await page.getByRole('button', { name: 'Revoke key' }).click();
  await page.getByText('revoked').first().waitFor();
  check('key revoked after confirmation', true);
  await page.getByRole('tab', { name: 'Reconciliation' }).click();
  await page.getByText(/Budget counters (match|do not match)/).waitFor();
  check('reconciliation reports consistency', (await page.getByText('Budget counters match the request log').count()) === 1);
  await page.getByRole('tab', { name: 'Policy & limits' }).click();
  await page.screenshot({ path: `${OUT}/32-project-policy.png` });

  // Budgets: hierarchy, kill switch with confirmation, run tree
  await page.locator('aside nav').getByRole('link', { name: 'Budgets & Policies' }).click();
  await page.getByText('Budget hierarchy').first().waitFor();
  await page.getByLabel('Project', { exact: true }).selectOption({ label: 'Research Agents' });
  await settle(page);
  await page.screenshot({ path: `${OUT}/40-budgets.png` });
  await page.getByLabel('Search scopes').fill('crawler');
  await page.getByRole('button', { name: /Kill Agent crawler/ }).click();
  await page.getByRole('button', { name: 'Kill now' }).click();
  await page.getByText('killed').first().waitFor();
  check('kill switch kills an agent budget', true);
  await page.getByRole('button', { name: /Reactivate Agent crawler/ }).click();
  await page.getByRole('button', { name: 'Reactivate' }).last().click();
  await page.waitForTimeout(800);
  await page.getByLabel('Search scopes').fill('planned-2');
  await page.getByRole('button', { name: /Run tree of planned-2$/ }).click();
  await page.getByText(/Run budget (matches|does not match)/).waitFor();
  check('run tree opens from the hierarchy', true);
  await page.screenshot({ path: `${OUT}/41-run-tree.png` });
  await page.keyboard.press('Escape');
  await page.getByRole('tab', { name: 'Enforcement ladder' }).click();
  await settle(page);
  await page.screenshot({ path: `${OUT}/42-ladder.png` });

  // Agents
  await page.locator('aside nav').getByRole('link', { name: 'Agents' }).click();
  await page.getByText('Budget used').waitFor();
  await settle(page);
  await page.screenshot({ path: `${OUT}/50-agents.png` });
  await page.getByRole('button', { name: 'planner', exact: true }).click();
  await page.getByText('Recent requests').waitFor();
  await settle(page);
  await page.screenshot({ path: `${OUT}/51-agent-detail.png` });
  await page.keyboard.press('Escape');

  // Digital Twin: preview (SIMULATED, stores nothing) and accuracy
  await page.locator('aside nav').getByRole('link', { name: 'Digital Twin' }).click();
  await page.getByLabel('Project', { exact: true }).selectOption({ label: 'Research Agents' });
  await page.fill('#tw-desc', 'Research the top 5 vendors for SOC 2 automation and write a comparison table');
  await page.selectOption('#tw-cx', 'complex');
  await page.getByRole('button', { name: 'Predict cost' }).click();
  await page.getByText('Predicted LLM cost').first().waitFor();
  const plans = await page.getByText('Predicted LLM cost').count();
  check('twin preview shows three plans', plans === 3, `${plans}`);
  await settle(page);
  await page.screenshot({ path: `${OUT}/60-twin.png`, fullPage: true });

  // Security Lab: run a scenario on the mock and open the result
  await page.locator('aside nav').getByRole('link', { name: 'Security Lab' }).click();
  await page.getByText('Attacks').first().waitFor();
  await page.screenshot({ path: `${OUT}/70-lab.png` });
  const card = page.locator('div.rounded-lg', { has: page.getByText('Retry storm', { exact: true }) }).first();
  await card.getByRole('button', { name: 'Run on mock' }).click();
  await page.getByText('With AgentVault').waitFor({ timeout: 60_000 });
  check('lab run shows protected vs unprotected', true);
  await settle(page);
  await page.screenshot({ path: `${OUT}/71-lab-run.png` });
  await page.keyboard.press('Escape');

  // Alerts: approve the pending approval raised by the Sales agent
  await page.locator('aside nav').getByRole('link', { name: 'Alerts' }).click();
  await page.getByText('Pending budget approvals').waitFor();
  await settle(page);
  await page.screenshot({ path: `${OUT}/80-alerts.png` });
  const approveButtons = await page.getByRole('button', { name: 'Approve' }).count();
  if (approveButtons) {
    const before = await page.getByText('Approved from the console test').count();
    await page.getByRole('button', { name: 'Approve' }).first().click();
    await page.fill('#ap-note', 'Approved from the console test');
    await page.getByRole('button', { name: /^Approve \$/ }).click();
    await page.waitForFunction((n) => [...document.querySelectorAll('td')].filter((t) => t.textContent === 'Approved from the console test').length > n, before, { timeout: 10000 });
    check('approval approved with a note', true);
  } else check('approval approved with a note', false, 'no pending approval');
  await page.getByRole('tab', { name: 'Refused requests' }).click();
  await settle(page);
  await page.screenshot({ path: `${OUT}/81-refused.png` });

  // Audit & Evidence: chain verify, export, in-browser verify, audit cross-check
  await page.locator('aside nav').getByRole('link', { name: 'Audit & Evidence' }).click();
  await page.getByRole('button', { name: 'Verify chain' }).click();
  await page.getByText(/Chain intact|Chain broken/).waitFor();
  check('audit chain verifies on the gateway', (await page.getByText(/Chain intact/).count()) === 1);
  await settle(page);
  await page.screenshot({ path: `${OUT}/90-audit.png` });
  await page.getByRole('tab', { name: 'Evidence packages' }).click();
  await page.locator('#ev-project').selectOption({ label: 'Research Agents' });
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: 'Export and download' }).click()]);
  const zip = `${OUT}/evidence.zip`;
  await dl.saveAs(zip);
  await page.locator('input[type=file]').setInputFiles(zip);
  await page.getByText(/files match the manifest|problem\(s\) found/).waitFor();
  check('evidence package verifies in the browser', (await page.getByText(/All \d+ files match the manifest/).count()) === 1);
  await page.getByText(/Export recorded in the audit log|No evidence.exported/).waitFor();
  check('manifest hash found in the audit log', (await page.getByText('Export recorded in the audit log').count()) === 1);
  // tamper: change one byte inside the zip's stored data and verify again
  const buf = fs.readFileSync(zip);
  buf[200] = buf[200] ^ 0xff;
  fs.writeFileSync(`${OUT}/tampered.zip`, buf);
  await page.locator('input[type=file]').setInputFiles(`${OUT}/tampered.zip`);
  await page.waitForTimeout(1500);
  const okAfterTamper = await page.getByText(/All \d+ files match the manifest/).count();
  check('a tampered package is not shown as verified', okAfterTamper === 0);
  await page.screenshot({ path: `${OUT}/91-evidence.png` });

  // Settings: operators
  await page.locator('aside nav').getByRole('link', { name: 'Settings' }).click();
  await page.getByText('Operators').first().waitFor();
  await settle(page);
  await page.screenshot({ path: `${OUT}/95-settings.png`, fullPage: true });
  check('admin sees operator management', (await page.getByRole('button', { name: 'Add operator' }).count()) === 1);

  // Tablet and phone
  const session = await page.evaluate(() => sessionStorage.getItem('agentvault.session'));
  for (const [name, vp] of [['tablet', { width: 820, height: 1180 }], ['phone', { width: 390, height: 844 }]]) {
    const c2 = await browser.newContext({ viewport: vp, deviceScaleFactor: 2 });
    await c2.addInitScript((s) => sessionStorage.setItem('agentvault.session', s), session);
    const p2 = await c2.newPage();
    p2.on('pageerror', (e) => errors.push(`${name} :: ${e}`));
    for (const path of ['/dashboard', '/monitor', '/budgets']) {
      await p2.goto(BASE + path);
      await settle(p2);
      const overflow = await p2.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      check(`${name} ${path} has no page-level horizontal overflow`, overflow <= 1, `${overflow}px`);
      await p2.screenshot({ path: `${OUT}/${name}-${path.slice(1)}.png` });
    }
    await c2.close();
  }

  const relevant = errors.filter((e) => !/favicon/.test(e));
  check('no console errors', relevant.length === 0, relevant.slice(0, 5).join(' || '));
  console.log(results.join('\n'));
  console.log(`${results.filter((r) => r.startsWith('PASS')).length}/${results.length} passed`);
  await browser.close();
  process.exit(results.some((r) => r.startsWith('FAIL')) ? 1 : 0);
})().catch((e) => {
  console.log(results.join('\n'));
  console.error(e);
  process.exit(1);
});
