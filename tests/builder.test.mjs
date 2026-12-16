// Browser smoke test for builder/index.html.   Run: node --test tests/*.test.mjs
// Needs the `playwright` package and its Chromium (npm install; npx playwright install chromium).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require('playwright');
const ROOT = fileURLToPath(new URL('..', import.meta.url));
const URL_ = pathToFileURL(join(ROOT, 'builder', 'index.html')).href;

test('create a case, link a new resource, export, reload', async () => {
  const browser = await chromium.launch();
  try {
    const page = await (await browser.newContext({ acceptDownloads: true })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('dialog', d => d.accept());
    await page.goto(URL_);

    const before = await page.evaluate(() => graph.nodes.length);
    await page.click('#btn-add-node');
    await page.fill('#f_name', '测试案例');
    await page.fill('#f_purpose', '测试目的');
    await page.click('#m-save');

    await page.click('[data-add-rel="USES_RESOURCE"]');
    await page.selectOption('#e_other', 'NEW:Resource');
    await page.click('#m-save');
    await page.fill('#f_name', '测试资源');
    await page.click('#m-save');

    const link = await page.evaluate(() => {
      const c = graph.nodes.find(n => n.props.name === '测试案例');
      const r = graph.nodes.find(n => n.props.name === '测试资源');
      return graph.edges.some(e => e.type === 'USES_RESOURCE' && e.from === c.id && e.to === r.id);
    });
    assert.ok(link, 'case should be linked to the new resource');
    assert.equal(await page.evaluate(() => graph.nodes.length), before + 2);

    const [download] = await Promise.all([page.waitForEvent('download'), page.click('#btn-export')]);
    assert.match(download.suggestedFilename(), /^kg-\d{4}-\d{2}-\d{2}-\d{2}-\d{2}\.json$/);
    const file = join(tmpdir(), `kg-test-${process.pid}.json`);
    await download.saveAs(file);
    const exported = JSON.parse(await readFile(file, 'utf8'));
    assert.equal(exported.nodes.length, before + 2);

    await page.reload();
    assert.equal(await page.evaluate(() => graph.nodes.length), before + 2, 'data should survive a reload');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});

test('export does not open a dialog (issue #2)', async () => {
  const browser = await chromium.launch();
  try {
    const safari = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15';
    for (const userAgent of [undefined, safari]) {
      const page = await (await browser.newContext({ acceptDownloads: true, userAgent })).newPage();
      await page.goto(URL_);
      for (const id of ['#btn-export', '#btn-cypher', '#btn-png']) {
        const [d] = await Promise.all([page.waitForEvent('download'), page.click(id)]);
        assert.equal(await d.failure(), null);
        assert.equal(await page.isVisible('#modal-bg'), false, `${id} should not open a dialog`);
      }
    }
  } finally {
    await browser.close();
  }
});

test('header shows the app version', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    const version = await page.evaluate(() => typeof APP_VERSION === 'string' ? APP_VERSION : null);
    assert.match(version ?? '', /^\d+\.\d+\.\d+$/, 'APP_VERSION should be MAJOR.MINOR.PATCH');
    assert.equal((await page.textContent('#app-version')).trim(), `v${version}`);
  } finally {
    await browser.close();
  }
});
