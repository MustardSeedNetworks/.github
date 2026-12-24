// Proof only: signs in to Trellis, then makes surveys, lists them, or reads the
// updates page. One JSON request on stdin, one JSON result.
import { chromium, type Page } from 'playwright';

interface Request {
  mode: 'make' | 'list' | 'updates';
  origin: string;
  username: string;
  password: string;
  name?: string;
  file?: string;
  screenshot: string;
}

async function list(page: Page): Promise<unknown> {
  const { csrfToken } = (await (await page.request.get('/api/v1/auth/session')).json()) as {
    csrfToken: string;
  };
  const response = await page.request.post('/trellis.survey.v1.SurveyService/ListSurveys', {
    data: {},
    headers: { 'X-CSRF-Token': csrfToken },
  });
  if (!response.ok()) throw new Error(`ListSurveys answered ${response.status()}`);
  return response.json();
}

const chunks: Buffer[] = [];
for await (const chunk of process.stdin) chunks.push(chunk as Buffer);
const request = JSON.parse(Buffer.concat(chunks).toString('utf8')) as Request;
const browser = await chromium.launch();
const context = await browser.newContext({ ignoreHTTPSErrors: true, baseURL: request.origin });
const page = await context.newPage();
page.setDefaultTimeout(60_000);
try {
  await page.goto('/');
  const username = page.locator('input[autocomplete~="username"], #login-username');
  await page.locator('input[type="password"]').waitFor();
  if ((await username.count()) > 0) await username.fill(request.username);
  await page.locator('input[type="password"]').fill(request.password);
  await page.locator('input[type="password"]').press('Enter');
  await page.getByTestId('page-header-title').waitFor();

  let detail: unknown;
  if (request.mode === 'make') {
    await page.goto('/');
    if (request.file) {
      await page.getByRole('button', { name: 'Import survey' }).click();
      await page.getByTestId('amp-file-input').setInputFiles(request.file);
      await page.getByLabel('Imported survey name').fill(request.name ?? '');
      await page.getByRole('button', { name: 'Import', exact: true }).click();
      await page.getByTestId('import-result').getByText(`Imported ${request.name}`).waitFor();
    } else {
      await page.getByTestId('new-survey-name').fill(request.name ?? '');
      await page.getByTestId('create-survey').click();
      await page.getByTestId('survey-detail').waitFor();
    }
    detail = await list(page);
  } else if (request.mode === 'list') {
    await page.goto('/');
    await page.getByTestId('survey-row').first().waitFor();
    detail = await list(page);
  } else {
    await page.locator('[data-testid="rail-settings"]:visible').click();
    const check = page.getByTestId('updates-check');
    const tabs = page.getByTestId('settings-drawer').locator('[role="tab"]');
    await check.or(tabs).first().waitFor();
    for (const tab of await tabs.all()) {
      if (await check.isVisible()) break;
      await tab.click();
      await check.waitFor({ timeout: 5_000 }).catch(() => {});
    }
    await check.click();
    const available = page.getByTestId('updates-available');
    await available.waitFor();
    const link = page.getByTestId('updates-download');
    const opened = context.waitForEvent('page');
    await link.click();
    const target = await opened;
    await target.waitForLoadState('domcontentloaded');
    detail = {
      heading: await available.locator('h3').innerText(),
      download: await link.getAttribute('href'),
      opens: target.url(),
      title: await target.title(),
      installButtons: await page.getByTestId('updates-install').count(),
      modes: await page.getByTestId('updates-mode').locator('option').allInnerTexts(),
      text: (await available.innerText()).slice(0, 400),
    };
    await page.screenshot({ path: request.screenshot });
  }
  process.stdout.write(`${JSON.stringify({ ok: true, detail })}\n`);
} catch (error) {
  await page.screenshot({ path: request.screenshot }).catch(() => {});
  process.stdout.write(`${JSON.stringify({ ok: false, error: String(error).slice(0, 600) })}\n`);
  process.exitCode = 1;
} finally {
  await browser.close();
}
