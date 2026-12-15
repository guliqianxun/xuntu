// End-to-end regression against reader_performance_fixture.py data only.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { fixturePdf } = require('./pdf-fixture.cjs');

(async () => {
  const base = process.argv[2];
  if (!base) throw Error('Pass the isolated fixture server URL');
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || '/opt/google/chrome/chrome',
    headless: true,
    args: ['--no-sandbox'],
  });
  try {
    const context = await browser.newContext();
    const papers = await (await context.request.get(base + '/api/papers')).json();
    assert.equal(papers.length, 1, 'Run only on a fresh synthetic fixture server');
    assert.equal(papers[0].title, 'Reader performance fixture');
    const id = papers[0].id;
    const endpoint = `${base}/api/papers/${id}/knowledge?view=reader`;
    const initial = await (await context.request.get(endpoint)).json();
    assert.equal(Object.keys(initial.notes).length, 0, 'Use fresh fixture data for each run');
    const page = await context.newPage();
    const errors = [],
      historyRequests = [],
      pdfResponses = [];
    page.on('response', (response) => {
      if (/\/pdf(?:$|\?)/.test(response.url())) pdfResponses.push(response);
    });
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('request', (request) => {
      if (request.url().includes('history=')) historyRequests.push(request.url());
    });
    await page.goto(`${base}/?paper=${id}`);
    await page.getByRole('tab', { name: '打样', exact: true }).click();
    await page.getByRole('button', { name: '＋ 名词', exact: true }).click();
    await page.locator('.manual-sample-editor textarea').first().fill('Synthetic first version');
    await page.getByRole('button', { name: '保存草稿', exact: true }).click();
    await page.locator('.manual-sample-editor').waitFor({ state: 'hidden' });
    const card = page.locator('.manual-sample-card').first();
    assert.equal(historyRequests.length, 0, 'Initial samples do not fetch revision histories');
    await card.locator('summary').click();
    await card
      .locator('.manual-sample-history p', { hasText: 'Synthetic first version' })
      .waitFor();
    assert.equal(historyRequests.length, 1);
    await card.getByRole('button', { name: '修改 / 补充出处' }).click();
    await page.locator('.manual-sample-editor textarea').first().fill('Synthetic second version');
    await page.getByRole('button', { name: '保存草稿', exact: true }).click();
    await page.locator('.manual-sample-editor').waitFor({ state: 'hidden' });
    await card
      .locator('.manual-sample-history p', { hasText: 'Synthetic second version' })
      .waitFor();
    assert.ok(
      await card
        .locator('.manual-sample-history')
        .innerText()
        .then((text) => text.includes('Synthetic first version') && text.includes('版本记录 · 2')),
    );

    await card.getByRole('button', { name: '修改 / 补充出处' }).click();
    await page.locator('.manual-sample-editor textarea').first().fill('Unsaved local draft');
    const state = await (await context.request.get(endpoint)).json();
    const note = Object.values(state.notes)[0];
    const remote = await context.request.put(endpoint, {
      data: {
        base_version: state.version,
        actor: { id: 'other-window', kind: 'human' },
        notes: [{ ...note, body: 'Other window saved', revision_id: 'browser-remote-revision' }],
      },
    });
    assert.equal(remote.status(), 200);
    await page.getByRole('button', { name: '保存草稿', exact: true }).click();
    await page.locator('.manual-samples-error').waitFor();
    assert.equal(
      await page.locator('.manual-sample-editor textarea').first().inputValue(),
      'Unsaved local draft',
    );
    await page.getByRole('button', { name: '载入最新', exact: true }).click();
    await page.getByText('服务端最新内容', { exact: true }).waitFor();
    assert.ok(
      (await page.locator('.manual-sample-editor').innerText()).includes('Other window saved'),
    );

    const second = await context.request.post(base + '/api/papers/upload?filename=other.pdf', {
      headers: { 'Content-Type': 'application/pdf' },
      data: fixturePdf(),
    });
    assert.equal(second.status(), 202);
    const secondId = (await second.json()).id;
    const other = await context.newPage();
    other.on('pageerror', (error) => errors.push(error.message));
    await other.goto(`${base}/?paper=${secondId}`);
    await other.getByRole('tab', { name: '打样', exact: true }).click();
    await other.locator('.manual-samples-empty').waitFor({ state: 'visible' });
    assert.equal(await other.locator('.manual-sample-card').count(), 0);
    await other.route('**/knowledge?view=reader', (route) =>
      route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: '{"detail":"Synthetic read failure"}',
      }),
    );
    await other.reload();
    await other.waitForFunction(() => {
      const canvas = document.querySelector('.react-pdf__Page__canvas');
      return canvas && canvas.width > 0 && getComputedStyle(canvas).display !== 'none';
    });
    await other.getByRole('tab', { name: '打样', exact: true }).click();
    await other.locator('.manual-samples-error').waitFor();
    assert.ok(
      pdfResponses.some((response) => response.status() === 206),
      'Large PDFs use ranges',
    );
    const fallback = await context.newPage();
    fallback.on('pageerror', (error) => errors.push(error.message));
    let fullRequests = 0;
    await fallback.route('**/papers/' + id + '/pdf?*', async (route) => {
      assert.equal(route.request().headers().range, undefined);
      fullRequests++;
      const response = await route.fetch();
      const headers = response.headers();
      delete headers['accept-ranges'];
      await route.fulfill({ response, headers });
    });
    await fallback.goto(`${base}/?paper=${id}`);
    await fallback.waitForFunction(() => {
      const canvas = document.querySelector('.react-pdf__Page__canvas');
      return canvas && canvas.width > 0 && getComputedStyle(canvas).display !== 'none';
    });
    assert.equal(fullRequests, 1, 'Servers without Range support fall back to one full PDF');
    assert.equal(errors.length, 0, errors.join('\n'));
    console.log(
      'Browser: lazy history, saved revisions, conflict/draft retention, paper isolation, readable PDF on knowledge failure, Range and full-response fallback passed',
    );
  } finally {
    await browser.close();
  }
})();
