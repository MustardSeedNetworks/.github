// Opens the setup page and waits for its password field. Prints one JSON line.
import { chromium } from 'playwright';

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ ignoreHTTPSErrors: true });
  await page.goto(process.argv[2]);
  await page.getByTestId('setup-password').waitFor({ timeout: 60_000 });
  process.stdout.write(`${JSON.stringify({ ok: true, title: await page.title() })}\n`);
} catch (error) {
  process.stdout.write(`${JSON.stringify({ ok: false, error: String(error).slice(0, 300) })}\n`);
} finally {
  await browser.close();
}
