// The browser half of the release acceptance: finishes a product's first-run
// setup from its one-time link, signs in, and reads the app switcher. It reads
// one JSON request on stdin, so neither the link nor the password reaches a
// command line, and prints one JSON result.
import { chromium, type Page } from 'playwright';

interface Request {
  mode: 'setup' | 'signin' | 'switcher';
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
  const username = page.locator('input[autocomplete~="username"]');
  if ((await username.count()) > 0) await username.fill(request.username);
  await password.fill(request.password);
  await password.press('Enter');
  await page.getByTestId('page-header-title').waitFor({ timeout: STEP_TIMEOUT });
}

async function readSwitcher(page: Page): Promise<string[]> {
  // The rail and its phone drawer both hold the button; one of them shows.
  await page.locator('[data-testid="rail-apps"]:visible').click();
  const links = page.locator('[data-testid="app-switcher"] a, [role="menu"] a, a[role="menuitem"]');
  await links.first().waitFor({ timeout: STEP_TIMEOUT });
  return links.evaluateAll((found) => found.map((link) => (link as HTMLAnchorElement).href));
}

async function main(): Promise<void> {
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) chunks.push(chunk as Buffer);
  const request = JSON.parse(Buffer.concat(chunks).toString('utf8')) as Request;
  const browser = await chromium.launch();
  const page = await browser.newPage({ ignoreHTTPSErrors: request.ignoreCertificate });
  try {
    let detail: string[] = [];
    let { username } = request;
    if (request.mode === 'setup') {
      username = await setUp(page, request);
    } else {
      await signIn(page, request);
      if (request.mode === 'switcher') detail = await readSwitcher(page);
    }
    process.stdout.write(`${JSON.stringify({ ok: true, username, detail })}\n`);
  } catch (error) {
    // The address bar and an error's call log can hold the setup code.
    const redact = (text: string) => text.replace(/code=[A-Za-z0-9-]+/g, 'code=REDACTED');
    if (request.screenshot) await page.screenshot({ path: request.screenshot }).catch(() => {});
    const seen = await page
      .locator('[data-testid]:visible')
      .evaluateAll((all) => all.map((element) => element.getAttribute('data-testid')))
      .catch(() => []);
    process.stdout.write(
      `${JSON.stringify({ ok: false, error: redact(String(error)).slice(0, 600), seen: seen.slice(0, 40) })}\n`,
    );
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
}

await main();
