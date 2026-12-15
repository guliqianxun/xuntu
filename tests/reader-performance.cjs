/** Real Chromium measurements. Use only against the isolated synthetic fixture server.
 * NODE_PATH=<playwright module directory> node tests/reader-performance.cjs <base-url>
 * Set CHROME_PATH if Chromium is not installed at the default Linux Chrome path.
 * Optional READER_LATENCY_MS and READER_MBPS emulate the same network for both builds.
 */
const { chromium } = require('playwright');
const fs = require('node:fs');

(async () => {
  const base = process.argv[2];
  if (!base) throw Error('Pass the isolated fixture server URL');
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || '/opt/google/chrome/chrome',
    headless: true,
    args: ['--no-sandbox'],
  });
  const result = { browser: browser.version(), base, runs: [] };
  try {
    for (let trial = 1; trial <= 3; trial++) {
      const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
      const page = await context.newPage();
      page.setDefaultTimeout(60000);
      const cdp = await context.newCDPSession(page);
      await cdp.send('Network.enable');
      if (process.env.READER_MBPS) {
        await cdp.send('Network.emulateNetworkConditions', {
          offline: false,
          latency: Number(process.env.READER_LATENCY_MS || 0),
          downloadThroughput: Number(process.env.READER_MBPS) * 125000,
          uploadThroughput: Number(process.env.READER_MBPS) * 125000,
        });
      }
      const papers = await (await context.request.get(base + '/api/papers')).json();
      const url = `${base}/?paper=${papers[0].id}`;
      for (const scenario of ['cold-browser', 'reopen', 'return-from-library']) {
        const requests = [];
        const listener = (response) => {
          if (/\/knowledge|\/pdf(?:$|\?)/.test(response.url())) requests.push(response);
        };
        page.on('response', listener);
        if (scenario === 'return-from-library') {
          await page.getByRole('button', { name: /← 文献/ }).click();
          await page.locator('.paper-open').first().waitFor();
        }
        const start = Date.now();
        if (scenario === 'return-from-library') {
          await page.locator('.paper-open').first().click();
        } else await page.goto(url);
        await page.waitForFunction(() => {
          const canvas = document.querySelector('.react-pdf__Page__canvas');
          return canvas && canvas.width > 0 && getComputedStyle(canvas).display !== 'none';
        });
        const firstCanvasMs = Date.now() - start;
        await page.getByRole('tab', { name: '打样', exact: true }).click();
        await page.locator('.manual-samples-empty').waitFor({ state: 'visible' });
        const samplesMs = Date.now() - start;
        await page.waitForLoadState('networkidle', { timeout: 60000 });
        const resources = await page.evaluate(() =>
          performance
            .getEntriesByType('resource')
            .filter((r) => /\/knowledge|\/pdf(?:$|\?)/.test(r.name))
            .map((r) => ({
              url: r.name,
              duration: r.duration,
              ttfb: r.responseStart - r.startTime,
              transferSize: r.transferSize,
              encodedBodySize: r.encodedBodySize,
            })),
        );
        result.runs.push({
          trial,
          scenario,
          firstCanvasMs,
          samplesMs,
          resources,
          responses: await Promise.all(
            requests.map(async (response) => ({
              url: response.url(),
              status: response.status(),
              bytes: await response
                .body()
                .then((body) => body.length)
                .catch(() => null),
              cache: response.headers()['cache-control'] || null,
            })),
          ),
        });
        page.off('response', listener);
        await page.evaluate(() => performance.clearResourceTimings());
      }
      if (process.env.READER_SCREENSHOT)
        await page.screenshot({ path: process.env.READER_SCREENSHOT });
      await context.close();
    }
  } finally {
    await browser.close();
    const output = JSON.stringify(result, null, 2);
    if (process.env.READER_OUTPUT) fs.writeFileSync(process.env.READER_OUTPUT, output);
    else console.log(output);
  }
})();
