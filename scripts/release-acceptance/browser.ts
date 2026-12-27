// The browser half of the release acceptance: finishes a product's first-run
// setup from its one-time link, signs in, reads the app switcher, and presses
// Install in Settings. It reads
// one JSON request on stdin, so neither the link nor the password reaches a
// command line, and prints one JSON result.
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium, firefox, type Page } from 'playwright';

interface Request {
  mode: 'setup' | 'signin' | 'switcher' | 'trust' | 'update' | 'scenario' | 'steps';
  /** For 'trust': the browser that gets the downloaded certificate. */
  engine?: 'chromium' | 'firefox';
  /** For 'update': whose settings these are. */
  product?: string;
  /** For 'steps': 'look', 'choose NAME', 'automatic', 'rollback' or 'install', in turn. */
  steps?: string[];
  origin: string;
  link?: string;
  username: string;
  password: string;
  updates?: 'on' | 'off';
  /** False where the machine is meant to trust the certificate. */
  ignoreCertificate: boolean;
  screenshot?: string;
}

// The control that leaves each step after the account and updates steps, for
// every product. Setup is over when the page heading shows.
const NEXT_STEP = [
  'setup-secure-skip',
  'setup-readiness-continue',
  'setup-snmp-skip',
  'setup-integrations-skip',
  'setup-eox-save',
  'setup-role-finish',
];
const STEP_TIMEOUT = 60_000;

/** Finishes first-run setup; returns the account name it was given. */
async function setUp(page: Page, request: Request): Promise<string> {
  if (!request.link) throw new Error('setup needs the one-time link');
  await page.goto(request.link);
  const code = page.getByTestId('setup-code');
  await page.getByTestId('setup-password').waitFor({ timeout: STEP_TIMEOUT });
  // The link carries the code, so the operator must never have to type it.
  if ((await code.count()) > 0 && (await code.isVisible()) && (await code.inputValue()) === '') {
    throw new Error('the link did not fill in the setup code');
  }
  const name = page.getByTestId('setup-username');
  const username = (await name.count()) > 0 ? await name.inputValue() : request.username;
  await page.getByTestId('setup-password').fill(request.password);
  await page.getByTestId('setup-account-continue').or(page.getByTestId('setup-continue')).click();
  await page.getByTestId(`setup-updates-${request.updates ?? 'off'}`).check();
  await page.getByTestId('setup-submit').click();

  const steps: string[] = [];
  const heading = page.getByTestId('page-header-title');
  while (steps.length <= NEXT_STEP.length) {
    const next = NEXT_STEP.map((id) => page.getByTestId(id)).reduce((a, b) => a.or(b));
    await next.or(heading).first().waitFor({ timeout: STEP_TIMEOUT });
    if (await heading.isVisible()) return username;
    const id = (await next.first().getAttribute('data-testid')) ?? '';
    if (id === 'setup-role-finish') await page.getByTestId('setup-role-test-master').check();
    await next.first().click();
    await page.getByTestId(id).waitFor({ state: 'detached', timeout: STEP_TIMEOUT });
    steps.push(id);
  }
  throw new Error(`setup did not end after ${steps.join(', ')}`);
}

async function signIn(page: Page, request: Request): Promise<void> {
  await page.goto(request.origin);
  const password = page.locator('input[type="password"]');
  await password.waitFor({ timeout: STEP_TIMEOUT });
  const username = page.locator('input[autocomplete~="username"], #login-username');
  if ((await username.count()) > 0) await username.fill(request.username);
  await password.fill(request.password);
  await password.press('Enter');
  const refused = page.getByTestId('login-error');
  await page.getByTestId('page-header-title').or(refused).first().waitFor({ timeout: STEP_TIMEOUT });
  if (await refused.isVisible()) throw new Error(`sign-in was refused: ${await refused.innerText()}`);
}

/** NIAC: saves an empty scenario with the wizard; returns its name. */
async function saveScenario(page: Page, request: Request): Promise<string[]> {
  await page.goto(new URL('/new-simulation', request.origin).href);
  await page.getByTestId('wizard-interface-select').selectOption({ index: 1 });
  await page.getByTestId('wizard-start-empty').click();
  const saved = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/library/drafts') && response.request().method() === 'POST',
    { timeout: STEP_TIMEOUT },
  );
  await page.getByTestId('wizard-next-button').click();
  const response = await saved;
  if (!response.ok()) throw new Error(`the scenario was not saved: ${await response.text()}`);
  return [((await response.json()) as { name: string }).name];
}

interface UpdateSteps {
  check: string;
  install: string;
  /** Install is in a notice on the page, which the open settings cover. */
  onPage?: boolean;
  password: string;
  confirm: string;
  requested: string;
}

// Each product's own test ids. A renamed one fails the check by its name; no
// other control is tried in its place.
const UPDATE_STEPS: Record<string, UpdateSteps> = {
  stem: {
    check: 'settings-update-check-now',
    install: 'settings-update-install',
    password: 'settings-update-install-password',
    confirm: 'settings-update-install-confirm',
    requested: 'settings-update-pending',
  },
  seed: {
    check: 'update-check-now',
    install: 'update-install',
    onPage: true,
    password: 'step-up-password',
    confirm: 'step-up-confirm',
    requested: 'update-request-pending',
  },
  niac: {
    check: 'update-check-now',
    install: 'update-install-open',
    password: 'step-up-password',
    confirm: 'update-install-confirm',
    requested: 'update-requested',
  },
  trellis: {
    check: 'updates-check',
    install: 'updates-install',
    password: 'updates-password',
    confirm: 'updates-confirm',
    requested: 'updates-pending',
  },
};

/** Presses Install, and confirms with the password. */
async function installUpdate(page: Page, request: Request): Promise<void> {
  const steps = UPDATE_STEPS[request.product ?? ''];
  if (!steps) throw new Error(`no update steps for product ${request.product}`);
  await page.locator('[data-testid="rail-settings"]:visible').click();
  const check = page.getByTestId(steps.check);
  const drawer = page.getByTestId('settings-drawer');
  const tabs = drawer.locator('[role="tab"]');
  await check.or(tabs).first().waitFor({ timeout: STEP_TIMEOUT });
  for (const tab of await tabs.all()) {
    if (await check.isVisible()) break;
    await tab.click();
    await check.waitFor({ timeout: 5_000 }).catch(() => {});
  }
  await check.click();
  const install = page.getByTestId(steps.install);
  await install.waitFor({ timeout: STEP_TIMEOUT });
  if (steps.onPage) {
    await page.getByTestId('settings-drawer-close').click();
    await drawer.waitFor({ state: 'detached', timeout: STEP_TIMEOUT });
  }
  await install.click({ timeout: STEP_TIMEOUT });
  await page.getByTestId(steps.password).fill(request.password, { timeout: STEP_TIMEOUT });
  await page.getByTestId(steps.confirm).click();
  await page.getByTestId(steps.requested).waitFor({ timeout: STEP_TIMEOUT });
}

/** Seed: opens the settings, as an administrator does. */
async function openUpdates(page: Page): Promise<string> {
  await page.locator('[data-testid="rail-settings"]:visible').click();
  const section = page.getByTestId('update-section');
  const tabs = page.getByTestId('settings-drawer').locator('[role="tab"]');
  await section.or(tabs).first().waitFor({ timeout: STEP_TIMEOUT });
  for (const tab of await tabs.all()) {
    if (await section.isVisible()) break;
    await tab.click();
    await section.waitFor({ timeout: 5_000 }).catch(() => {});
  }
  await page.waitForTimeout(2_000);
  return (await section.innerText()).replace(/\s*\n\s*/g, ' | ');
}

/** Seed: goes through the steps, and tells what the page and the daemon say. */
async function goThrough(page: Page, request: Request): Promise<string[]> {
  const told: string[] = [];
  for (const step of request.steps ?? []) {
    const listed = page.waitForResponse(
      (r) => new URL(r.url()).pathname === '/api/v1/interface' && r.request().method() === 'GET',
      { timeout: STEP_TIMEOUT },
    );
    await page.goto(request.origin);
    const { interface: used, automatic, awaited, warning } = await (await listed).json();
    const slot = page.locator('[data-testid="rail-product-slot"]:visible');
    await slot.waitFor({ timeout: STEP_TIMEOUT });
    if (step === 'look') {
      await page.waitForTimeout(2_000);
      const notices = page.locator('[data-testid^="interface-"]:visible, [data-testid="update-notice"]:visible');
      const said = (await notices.allInnerTexts()).map((text) => text.replace(/\s*\n\s*/g, ' | '));
      await slot.click();
      const menu = page.getByTestId('rail-product-slot-menu').getByRole('menuitemradio');
      await menu.first().waitFor({ timeout: STEP_TIMEOUT });
      const options = await menu.evaluateAll((all) =>
        all.map((o) => `${o.getAttribute('aria-checked') === 'true' ? '*' : ''}${o.textContent}`),
      );
      await page.keyboard.press('Escape');
      told.push(
        `USED ${used}`,
        `automatic ${automatic}, awaited ${awaited}, warning ${warning}`,
        `menu: ${options.join('; ')}`,
        `notices: ${said.join('; ') || 'none'}`,
        `updates: ${await openUpdates(page)}`,
      );
    } else if (step === 'rollback') {
      await openUpdates(page);
      await page.getByTestId('update-rollback-open').click();
      const asked = page.waitForResponse(
        (r) => r.url().includes('/api/v1/update') && r.request().method() === 'POST' && r.status() !== 401 && r.status() !== 403,
        { timeout: STEP_TIMEOUT },
      );
      await page.getByTestId('confirm-dialog').getByRole('button', { name: 'Roll back' }).click();
      await stepUp(page, request);
      const answer = await asked;
      told.push(`rollback asked for: ${answer.status()}`);
      if (!answer.ok()) throw new Error(`the rollback was refused: ${await answer.text()}`);
    } else {
      const name = step.startsWith('choose ') ? ` · ${step.slice(7)}` : 'Automatic';
      await slot.click();
      const option = page
        .getByTestId('rail-product-slot-menu')
        .getByRole('menuitemradio')
        .filter({ hasText: name })
        .first();
      const put = page.waitForResponse(
        (r) => new URL(r.url()).pathname === '/api/v1/interface' && r.request().method() === 'PUT',
        { timeout: STEP_TIMEOUT },
      );
      await option.click();
      await stepUp(page, request);
      const answer = await put;
      told.push(`${step}: ${answer.status()} ${(await answer.text()).trim().slice(0, 300)}`);
      if (!answer.ok()) throw new Error(told.join('; '));
      await page.waitForTimeout(2_000);
    }
  }
  return told;
}

/** Gives the password if the page asks for it again. */
async function stepUp(page: Page, request: Request): Promise<void> {
  const password = page.getByTestId('step-up-password');
  const asked = await password.waitFor({ timeout: 5_000 }).then(
    () => true,
    () => false,
  );
  if (!asked) return;
  await password.fill(request.password);
  await page.getByTestId('step-up-confirm').click();
}

/** What the page was told about the other products, and where the pointer and the focus were. */
async function withoutSwitcher(page: Page, answers: string[]): Promise<string> {
  const at = await page.evaluate(() => {
    const rail = document.querySelector('aside');
    return {
      pointerInRail: rail?.matches(':hover') ?? null,
      focusInRail: rail?.contains(document.activeElement) ?? null,
      heard: localStorage.getItem('msn-fleet-siblings'),
    };
  });
  return JSON.stringify({ answers, ...at });
}

async function readSwitcher(page: Page): Promise<string[]> {
  // The rail and its phone drawer both hold the button; one of them shows.
  // It is not there at all when no other product runs, so its absence is an answer.
  const button = page.locator('[data-testid="rail-apps"]:visible');
  const shown = await button.waitFor({ timeout: 15_000 }).then(
    () => true,
    () => false,
  );
  if (!shown) return [];
  await button.click();
  const links = page.locator('[data-testid="app-switcher"] a, [role="menu"] a, a[role="menuitem"]');
  await links.first().waitFor({ timeout: STEP_TIMEOUT });
  return links.evaluateAll((found) => found.map((link) => (link as HTMLAnchorElement).href));
}

/**
 * Linux: downloads the certificate from the sign-in page and gives it to the
 * browser as an authority for websites, the "C" flag its own import dialog
 * sets. Then a fresh start of that browser has to open the page unwarned.
 */
async function trustDownload(request: Request): Promise<string[]> {
  const engine = request.engine === 'firefox' ? firefox : chromium;
  const profile = mkdtempSync(join(tmpdir(), 'trust-'));
  const file = join(profile, 'downloaded.crt');
  const first = await engine.launch();
  try {
    const page = await first.newPage({ ignoreHTTPSErrors: true });
    await page.goto(request.origin);
    await page.getByTestId('sign-in-trust-certificate').locator('summary').click();
    const download = page.waitForEvent('download', { timeout: STEP_TIMEOUT });
    await page.getByTestId('trust-certificate-crt').click();
    await (await download).saveAs(file);
  } finally {
    await first.close();
  }

  const store = request.engine === 'firefox' ? profile : join(homedir(), '.pki', 'nssdb');
  mkdirSync(store, { recursive: true });
  execFileSync('certutil', ['-N', '-d', `sql:${store}`, '--empty-password']);
  execFileSync('certutil', ['-A', '-d', `sql:${store}`, '-n', 'downloaded', '-t', 'C,,', '-i', file]);
  const again = await engine.launchPersistentContext(profile, {});
  try {
    const page = await again.newPage();
    await page.goto(request.origin);
    return [await page.title()];
  } finally {
    await again.close();
  }
}

async function main(): Promise<void> {
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) chunks.push(chunk as Buffer);
  const request = JSON.parse(Buffer.concat(chunks).toString('utf8')) as Request;
  if (request.mode === 'trust') {
    const result = await trustDownload(request).then(
      (detail) => ({ ok: true, detail }),
      (error: unknown) => ({ ok: false, error: String(error).slice(0, 600) }),
    );
    process.stdout.write(`${JSON.stringify(result)}\n`);
    return;
  }
  const browser = await chromium.launch();
  const page = await browser.newPage({ ignoreHTTPSErrors: request.ignoreCertificate });
  const siblings: string[] = [];
  page.on('response', async (response) => {
    if (!response.url().endsWith('/api/v1/fleet/siblings')) return;
    const body = await response.text().catch(() => 'no body');
    siblings.push(`${response.status()} ${body.trim().slice(0, 400)}`);
  });
  try {
    let detail: string[] = [];
    let noButton: string | undefined;
    let { username } = request;
    if (request.mode === 'setup') {
      username = await setUp(page, request);
    } else {
      await signIn(page, request);
      if (request.mode === 'switcher') {
        detail = await readSwitcher(page);
        if (detail.length === 0) noButton = await withoutSwitcher(page, siblings);
      }
      if (request.mode === 'scenario') detail = await saveScenario(page, request);
      if (request.mode === 'update') await installUpdate(page, request);
      if (request.mode === 'steps') detail = await goThrough(page, request);
    }
    process.stdout.write(`${JSON.stringify({ ok: true, username, detail, noButton })}\n`);
  } catch (error) {
    // The address bar and an error's call log can hold the setup code.
    const redact = (text: string) => text.replace(/code=[A-Za-z0-9-]+/g, 'code=REDACTED');
    if (request.screenshot) await page.screenshot({ path: request.screenshot }).catch(() => {});
    const seen = await page
      .locator('[data-testid]:visible')
      .evaluateAll((all) => all.map((element) => element.getAttribute('data-testid')))
      .catch(() => []);
    process.stdout.write(
      `${JSON.stringify({ ok: false, error: redact(String(error)).slice(0, 600), seen: seen.slice(-40) })}\n`,
    );
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
}

await main();
