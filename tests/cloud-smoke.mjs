// Only run with the disposable test site bound to localhost, never the live site.
import { chromium } from 'playwright';
import assert from 'node:assert/strict';

const url = 'http://localhost:18766/';
const browser = await chromium.launch();
try {
  const errors = [];
  async function open(mobile) {
    const page = await browser.newPage({viewport:mobile ? {width:390, height:844} : {width:1280,height:800}});
    page.on('pageerror', e => errors.push(e.message));
    page.on('dialog', d => d.accept());
    await page.goto(url);
    await page.fill('#password', 'test-password');
    await page.click('button');
    await page.getByText('已同步到云端', {exact:true}).waitFor();
    assert.equal(await page.evaluate(() => document.body.scrollWidth <= innerWidth), true);
    return page;
  }
  async function add(page, name) {
    await page.click('#btn-add-node');
    await page.fill('#f_name', name);
    await page.fill('#f_purpose', '测试');
    await page.click('#m-save');
  }
  const a = await open(false);
  const b = await open(true);
  await b.click('#btn-add-node');
  await b.fill('#f_name', '并发草稿');
  await add(a, '测试案例');
  await a.getByText('已保存到云端', {exact:true}).waitFor();
  await a.click('[data-add-rel="USES_RESOURCE"]');
  await a.selectOption('#e_other', 'NEW:Resource');
  await a.click('#m-save');
  await a.fill('#f_name','测试资源');
  await a.click('#m-save');
  await a.getByText('已保存到云端', {exact:true}).waitFor();
  await b.click('#m-save');
  await b.locator('#sync[data-error]').waitFor();
  assert.match(await b.locator('#sync').innerText(), /其他老师/);
  await b.reload();
  await b.getByText('已同步到云端', {exact:true}).waitFor();
  assert.equal(await b.evaluate(() => graph.nodes.some(n => n.props.name === '测试案例')), true);
  assert.equal(await b.evaluate(() => graph.edges.length), 1);
  await add(b, '手机编辑');
  await b.getByText('已保存到云端', {exact:true}).waitFor();
  await a.waitForFunction(() => graph.nodes.some(n => n.props.name === '手机编辑'));
  await b.click('#btn-del');
  await b.getByText('已保存到云端', {exact:true}).waitFor();
  await a.reload();
  await a.getByText('已同步到云端', {exact:true}).waitFor();
  assert.equal(await a.evaluate(() => graph.nodes.length), 2);
  await a.click('form[action="/logout"] button');
  await a.waitForSelector('#password');
  assert.deepEqual(errors, []);
  console.log('Desktop + mobile: login, save, link, conflict, reload, sync, delete, logout passed');
} finally { await browser.close(); }
