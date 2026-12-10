// Browser smoke test of the console against a real gateway (see seed-dev-gateway.sh). Run: node e2e/console-smoke.cjs
const { chromium } = require('playwright');
const crypto = require('crypto');
const BASE = process.env.CONSOLE_URL || 'http://127.0.0.1:8765';
const OUT = process.env.SCREENSHOT_DIR || '/tmp/console-screens';
const results = [];
function check(name, ok, info = '') { results.push(`${ok ? 'PASS' : 'FAIL'} ${name}${info ? ' :: ' + info : ''}`); }

function totp(secret) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = ''; for (const c of secret.replace(/=+$/, '')) bits += alphabet.indexOf(c).toString(2).padStart(5, '0');
  const bytes = []; for (let i = 0; i + 8 <= bits.length; i += 8) bytes.push(parseInt(bits.slice(i, i + 8), 2));
  const key = Buffer.from(bytes);
  const counter = Math.floor(Date.now() / 1000 / 30);
  const buf = Buffer.alloc(8); buf.writeBigUInt64BE(BigInt(counter));
  const h = crypto.createHmac('sha1', key).update(buf).digest();
  const o = h[h.length - 1] & 0xf;
  const code = ((h.readUInt32BE(o) & 0x7fffffff) % 1e6).toString().padStart(6, '0');
  return code;
}

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', (e) => errors.push(String(e)));

  // 1. signed-out redirect
  await page.goto(BASE + '/dashboard');
  await page.waitForURL('**/login');
  check('signed-out visitor sent to /login', page.url().endsWith('/login'));
  await page.screenshot({ path: `${OUT}/01-login-desktop.png` });

  // 2. wrong password
  await page.fill('#username', 'rut'); await page.fill('#password', 'wrong password');
  await page.click('button:has-text("Sign in")');
  const alert = await page.locator('[role=alert]').textContent();
  check('wrong password shows an error', /Invalid username/.test(alert), alert);

  // 3. good password -> dashboard shell
  await page.fill('#password', 'correct horse battery');
  await page.click('button:has-text("Sign in")');
  await page.waitForURL('**/dashboard');
  await page.getByText('Gateway ready').waitFor();
  check('admin signs in and lands on /dashboard', true);
  const env = await page.locator('header').getByText('development').count();
  check('environment badge from /health/ready', env === 1);
  const stored = await page.evaluate(() => ({ s: sessionStorage.getItem('agentvault.session'), l: localStorage.length }));
  check('token in sessionStorage only', stored.s && stored.s.includes('dow_op_') && stored.l === 0);
  // notifications: real pending approvals + held runs
  await page.click('button[aria-label*="need attention"]');
  await page.getByText('Budget approval').first().waitFor();
  const held = await page.getByText('Run held: twin-held').count();
  check('notification centre lists the real approval and held run', held === 1);
  await page.screenshot({ path: `${OUT}/02-notifications.png` });
  await page.keyboard.press('Escape');
  // project switcher hides mock projects by default
  await page.click('button[aria-label^="Project:"]');
  const items = await page.locator('[role=menuitem]').allTextContents();
  check('project switcher hides mock-mode projects by default', !items.some((t) => t.includes('[LAB]')), items.join(' | '));
  await page.getByText('Show mock-mode projects').click();
  const items2 = await page.locator('[role=menuitem]').allTextContents();
  check('mock projects appear when asked', items2.some((t) => t.includes('[LAB]')));
  await page.keyboard.press('Escape');
  await page.screenshot({ path: `${OUT}/03-shell-dashboard-desktop.png` });

  // 4. navigation
  for (const [label, path] of [['Live Monitor', '/monitor'], ['Projects', '/projects'], ['Budgets & Policies', '/budgets'], ['Settings', '/settings']]) {
    await page.locator('aside nav').getByRole('link', { name: label }).click();
    await page.waitForURL('**' + path);
  }
  check('sidebar routes', page.url().endsWith('/settings'));
  // 5. enable MFA from settings
  await page.click('button:has-text("Show my setup key")');
  const secret = (await page.locator('code').first().textContent()).trim();
  await page.fill('#mfa-code', totp(secret));
  await page.click('button:has-text("Turn on two-factor sign-in")');
  await page.getByText('Two-factor sign-in is on').waitFor();
  check('two-factor enrolment through the real API', true);
  await page.screenshot({ path: `${OUT}/04-settings-mfa-on.png` });

  // collapse sidebar
  await page.click('button[aria-label="Collapse sidebar"]');
  await page.screenshot({ path: `${OUT}/05-sidebar-collapsed.png` });
  await page.click('button[aria-label="Expand sidebar"]');

  // 6. reload keeps the session
  await page.reload();
  await page.getByText('Gateway ready').waitFor();
  check('session survives reload', page.url().endsWith('/settings'));

  // 7. logout revokes token server-side
  const token = JSON.parse(await page.evaluate(() => sessionStorage.getItem('agentvault.session'))).token;
  await page.click('button[aria-label^="Account:"]');
  await page.getByRole('menuitem', { name: 'Sign out' }).click();
  await page.waitForURL('**/login');
  const me = await fetch(BASE + '/admin/me', { headers: { Authorization: 'Bearer ' + token } });
  check('sign out revokes the token on the server', me.status === 401, 'status ' + me.status);

  // 8. login now needs a code
  await page.fill('#username', 'rut'); await page.fill('#password', 'correct horse battery');
  await page.click('button:has-text("Sign in")');
  await page.locator('#totp').waitFor();
  check('login asks for a code after MFA is on', true);
  await page.screenshot({ path: `${OUT}/06-login-code-step.png` });
  // wait for next step so the code is not a replay
  await new Promise((r) => setTimeout(r, (30 - (Math.floor(Date.now() / 1000) % 30) + 1) * 1000));
  await page.fill('#totp', totp(secret));
  await page.click('button:has-text("Verify and sign in")');
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
  check('login with code returns to the page you were on', page.url().endsWith('/settings'), page.url());

  // 9. revoke session server-side -> console returns to login with a message
  const token2 = JSON.parse(await page.evaluate(() => sessionStorage.getItem('agentvault.session'))).token;
  await fetch(BASE + '/admin/logout', { method: 'POST', headers: { Authorization: 'Bearer ' + token2 } });
  await page.reload();
  await page.waitForURL('**/login');
  const msg = await page.locator('[role=alert]').first().textContent();
  check('revoked session ends in the console with a reason', /session has ended/i.test(msg), msg);

  // 10. viewer
  await page.fill('#username', 'vera'); await page.fill('#password', 'correct horse battery');
  await page.click('button:has-text("Sign in")');
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
  await page.locator('aside nav').getByRole('link', { name: 'Settings' }).click();
  await page.getByText('Two-factor sign-in').first().waitFor();
  const adminCard = await page.getByRole('button', { name: 'Add operator' }).count();
  const role = await page.getByText('Viewer').first().count();
  check('viewer sees no admin-only settings', adminCard === 0 && role > 0);

  // 11. bootstrap token sign-in
  await page.click('button[aria-label^="Account:"]');
  await page.getByRole('menuitem', { name: 'Sign out' }).click();
  await page.waitForURL('**/login');
  await page.click('button:has-text("Use the bootstrap admin token")');
  await page.fill('#token', 'not-the-token');
  await page.click('button:has-text("Continue with token")');
  const bad = await page.locator('[role=alert]').textContent();
  check('wrong bootstrap token refused', /Invalid credentials/.test(bad), bad);
  await page.fill('#token', 'bootstrap-token-for-browser-test-0001');
  await page.click('button:has-text("Continue with token")');
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
  check('bootstrap token sign-in', true);

  // 12. tablet and mobile
  for (const [name, vp] of [['tablet', { width: 820, height: 1180 }], ['mobile', { width: 390, height: 844 }]]) {
    const c2 = await browser.newContext({ viewport: vp, deviceScaleFactor: 2 });
    await c2.addInitScript((s) => sessionStorage.setItem('agentvault.session', s), await page.evaluate(() => sessionStorage.getItem('agentvault.session')));
    const p2 = await c2.newPage();
    p2.on('pageerror', (e) => errors.push(String(e)));
    await p2.goto(BASE + '/dashboard');
    await p2.locator('header').waitFor();
    await p2.waitForTimeout(800);
    const overflow = await p2.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    check(`${name}: no horizontal overflow`, !overflow);
    await p2.screenshot({ path: `${OUT}/07-${name}-dashboard.png` });
    await p2.click('button[aria-label="Open navigation"]');
    await p2.getByRole('dialog').getByRole('link', { name: 'Agents' }).click();
    await p2.waitForURL('**/agents');
    check(`${name}: drawer navigation`, true);
    if (name === 'mobile') {
      await p2.click('button[aria-label="Open navigation"]');
      await p2.waitForTimeout(300);
      await p2.screenshot({ path: `${OUT}/08-mobile-nav.png` });
    }
    await c2.close();
  }

  // 13. gateway unreachable at sign-in (route blocked)
  const c3 = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const p3 = await c3.newPage();
  await p3.goto(BASE + '/login');
  await p3.route('**/admin/login', (r) => r.abort());
  await p3.fill('#username', 'rut'); await p3.fill('#password', 'x');
  await p3.click('button:has-text("Sign in")');
  const down = await p3.locator('[role=alert]').textContent();
  check('unreachable gateway explained at sign-in', /Cannot reach the gateway/.test(down), down);
  await c3.close();

  const csp = errors.filter((e) => /Content Security Policy|Refused/.test(e));
  check('no CSP violations', csp.length === 0, csp.join(' | '));
  check('no page errors', errors.filter((e) => !/401|Failed to load resource/.test(e)).length === 0, errors.join(' | '));
  console.log(results.join('\n'));
  await browser.close();
})().catch((e) => { console.log(results.join('\n')); console.error(e); process.exit(1); });
