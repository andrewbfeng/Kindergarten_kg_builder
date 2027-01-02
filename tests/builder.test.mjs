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

test('import asks merge / replace / cancel in its own dialog (issue #11)', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const nativeDialogs = [];
    page.on('dialog', d => { nativeDialogs.push(d.message()); d.dismiss(); });
    await page.goto(URL_);
    const before = await page.evaluate(() => JSON.parse(JSON.stringify(graph)));
    assert.ok(before.nodes.length > 0, 'starts with data');
    const first = before.nodes[0];
    const incoming = { nodes: [{ ...first, props: { ...first.props, name: '已更新' } },
                               { id: 'imported-1', label: first.label, props: { name: '导入的节点' } }], edges: [] };
    const importText = async () => {
      await page.click('#btn-import');
      await page.fill('#i-text', JSON.stringify(incoming));
      await page.click('#i-paste');
      for (const id of ['#imp-merge', '#imp-replace', '#imp-cancel']) assert.ok(await page.isVisible(id), `${id} shown`);
    };

    await importText();
    await page.click('#imp-cancel');
    assert.equal(await page.isVisible('#modal-bg'), false);
    assert.deepEqual(await page.evaluate(() => graph), before, 'cancel keeps the graph unchanged');

    await importText();
    await page.click('#imp-merge');
    const merged = await page.evaluate(() => graph);
    assert.equal(merged.nodes.length, before.nodes.length + 1);
    assert.equal(merged.edges.length, before.edges.length);
    assert.equal(merged.nodes.find(n => n.id === first.id).props.name, '已更新', 'same id is overwritten');

    await importText();
    await page.click('#imp-replace');
    assert.deepEqual(await page.evaluate(() => graph.nodes.map(n => n.id)), [first.id, 'imported-1']);
    assert.deepEqual(nativeDialogs, [], 'no browser-native dialog');
  } finally {
    await browser.close();
  }
});

test('demo restores the original controls, cloud edits and clear, without exposing them to teachers', async () => {
  const browser = await chromium.launch();
  try {
    const html = await readFile(join(ROOT, 'builder/index.html'), 'utf8');
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    let account = 'DEMO', writes = 0;
    let saved = JSON.parse(await readFile(join(ROOT, 'data/sample_graph.json'), 'utf8'));
    await page.route('https://kg.test/**', async route => {
      if (!route.request().url().includes('/api/')) return route.fulfill({contentType:'text/html',
        body:html.replace('<body>', '<body data-cloud="true" data-account="'+account+'">')});
      assert.equal(route.request().headers()['x-kg-account'], account);
      if (route.request().method() === 'PUT') {
        saved = route.request().postDataJSON().graph;
        writes++;
      }
      return route.fulfill({json:{graph:saved,version:String(writes)}});
    });
    await page.goto('https://kg.test/');
    await page.waitForSelector('#btn-add-node:enabled');
    assert.deepEqual(await page.evaluate(() => [graph.nodes.length,graph.edges.length]), [20,24]);
    for (const id of ['btn-sample','btn-clear','btn-import']) assert.ok(await page.isVisible('#'+id));
    await page.evaluate(() => select('cs-nap'));
    page.on('dialog', d => d.accept());
    await page.click('#btn-del');
    await page.getByText('已保存到云端',{exact:true}).waitFor();
    assert.equal(saved.nodes.length, 19);
    await page.click('#btn-clear');
    await page.getByText('已保存到云端',{exact:true}).waitFor();
    assert.deepEqual(saved, {nodes:[],edges:[]});
    await page.click('#btn-sample');
    await page.getByText('已保存到云端',{exact:true}).waitFor();
    assert.equal(saved.nodes.length, 20);
    assert.equal(writes, 3);
    account = 'T01';
    saved = {nodes:[], edges:[]};
    await page.reload();
    await page.waitForSelector('#first-case:visible');
    for (const id of ['btn-sample','btn-clear','btn-import']) assert.ok(!await page.isVisible('#'+id));
    assert.match(await page.locator('#account').textContent(), /T01/);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
});

async function openTeacherGraph(page, onGraphRequest) {
  const html = await readFile(join(ROOT, 'builder/index.html'), 'utf8');
  await page.route('https://kg.test/', route => route.fulfill({
    contentType: 'text/html',
    body: html.replace('<body>', '<body data-cloud="true" data-account="T01">'),
  }));
  await page.route('https://kg.test/api/graph', onGraphRequest);
  await page.goto('https://kg.test/');
}

test('slow initial cloud load blocks canvas editing and exports until the graph arrives', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const firstRead = Promise.withResolvers();
    const writes = [];
    const graph = {nodes:[{id:'existing', label:'Case', props:{name:'已有案例'}}], edges:[]};
    await openTeacherGraph(page, route => {
      if (route.request().method() === 'GET') return firstRead.resolve(route);
      writes.push(route.request().postDataJSON());
      return route.fulfill({json:{version:'v2'}});
    });
    const pending = await firstRead.promise;
    await page.click('#canvas', {position:{x:40, y:40}});
    assert.equal(await page.isVisible('#btn-add-case'), false, 'canvas must not expose the new case form');
    const buttons = ['#btn-add-node', '#btn-schema', '#btn-export', '#btn-cypher', '#btn-png'];
    for (const id of buttons) assert.ok(await page.isDisabled(id), id);
    assert.ok(await page.isEnabled('form[action="/logout"] button'));

    await pending.fulfill({json:{graph, version:'v1'}});
    await page.waitForSelector('#btn-add-case');
    for (const id of buttons) assert.ok(await page.isEnabled(id), id);
    await page.click('#btn-add-case');
    await page.fill('#f_name', '新案例');
    await page.fill('#f_purpose', '测试');
    await page.click('#m-save');
    await page.getByText('已保存到云端', {exact:true}).waitFor();
    assert.equal(writes.length, 1);
    assert.equal(writes[0].version, 'v1');
    assert.deepEqual(writes[0].graph.nodes.map(n => n.props.name), ['已有案例', '新案例']);
  } finally { await browser.close(); }
});

test('creating a linked resource saves the node and edge in a single cloud write', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const graph = JSON.parse(await readFile(join(ROOT, 'data/sample_graph.json'), 'utf8'));
    const writes = [];
    await openTeacherGraph(page, route => {
      if (route.request().method() === 'GET') return route.fulfill({json:{graph, version:'v1'}});
      writes.push(route.request().postDataJSON());
      return route.fulfill({json:{version:'v' + (writes.length + 1)}});
    });
    await page.waitForSelector('#btn-add-node:enabled');
    await page.evaluate(() => select('cs-nap'));
    await page.click('[data-add-rel="USES_RESOURCE"]');
    await page.selectOption('#e_other', 'NEW:Resource');
    await page.click('#m-save');
    await page.fill('#f_name', '午睡绘本');
    await page.click('#m-save');
    await page.getByText('已保存到云端', {exact:true}).waitFor();

    assert.equal(writes.length, 1, 'no intermediate write with an unlinked resource');
    const saved = writes[0].graph;
    const resource = saved.nodes.find(n => n.props.name === '午睡绘本');
    assert.equal(resource.label, 'Resource');
    assert.ok(saved.edges.some(e => e.type === 'USES_RESOURCE' && e.from === 'cs-nap' && e.to === resource.id));
    assert.equal(await page.evaluate(() => selectedId), 'cs-nap');
  } finally { await browser.close(); }
});

async function searchPage(browser, respond) {
  const page = await browser.newPage();
  const html = await readFile(join(ROOT, 'builder/index.html'), 'utf8');
  const graph = {nodes:['入睡故事','安静休息','音乐'].map((name,i) => ({
    id:'n'+i, label:'Resource', props:{name}
  })), edges:[]};
  await page.route('https://kg.test/**', route => {
    const req = route.request();
    if (req.url().endsWith('/api/search')) return respond(route, req.postDataJSON().q);
    if (req.url().endsWith('/api/graph')) return route.fulfill({json:{graph,version:'1'}});
    return route.fulfill({contentType:'text/html',
      body:html.replace('<body>', '<body data-cloud="true" data-account="DEMO" data-search="true">')});
  });
  await page.goto('https://kg.test/');
  await page.waitForSelector('#btn-add-node:enabled');
  return page;
}

test('cloud search shows keywords immediately and adds ranked, clickable related nodes', async () => {
  const browser = await chromium.launch();
  try {
    let reply;
    const pending = new Promise(resolve => { reply = resolve; });
    const page = await searchPage(browser, async (route, q) => {
      assert.equal(q, '入睡');
      assert.equal(route.request().headers()['x-kg-account'], 'DEMO');
      await pending;
      await route.fulfill({json:{available:true, ids:['n1','n0','missing']}});
    });
    await page.fill('#search', '入睡');
    const hits = page.locator('#search-results button');
    assert.deepEqual(await hits.allTextContents(), ['入睡故事']);
    reply();
    await hits.nth(1).waitFor({timeout:3000});
    assert.deepEqual(await hits.allTextContents(), ['入睡故事','安静休息']);
    await hits.nth(1).click();
    assert.equal(await page.evaluate(() => selectedId), 'n1');
    await page.fill('#search', '');
    assert.equal(await hits.count(), 0);
  } finally {
    await browser.close();
  }
});

test('cloud search ignores stale replies and keeps keyword matches on failure', async () => {
  const browser = await chromium.launch();
  try {
    let release;
    const delay = new Promise(resolve => { release = resolve; });
    const page = await searchPage(browser, async (route, q) => {
      if (q === '入睡') {
        await delay;
        return route.fulfill({json:{available:true, ids:['n1']}});
      }
      return route.abort();
    });
    const first = page.waitForRequest('**/api/search', {timeout:3000});
    await page.fill('#search', '入睡');
    await first;
    await page.fill('#search', '音乐');
    const response = page.waitForResponse('**/api/search', {timeout:3000});
    release();
    await response;
    await page.getByText('仅显示关键词结果').waitFor({timeout:2500});
    assert.deepEqual(await page.locator('#search-results button').allTextContents(), ['音乐']);
    await page.click('#btn-schema');
    assert.equal(await page.locator('#search-results').textContent(), '');
  } finally {
    await browser.close();
  }
});

test('cloud search remains accessible on phones and collapses after selection', async () => {
  const browser = await chromium.launch();
  try {
    const page = await searchPage(browser, route => route.fulfill({json:{available:false, ids:[]}}));
    await page.setViewportSize({width:390, height:844});
    await page.locator('#search').waitFor({timeout:3000});
    await page.fill('#search', '故事');
    await page.getByText('仅显示关键词结果').waitFor({timeout:3000});
    await page.click('#search-results button');
    assert.equal(await page.isVisible('#search-results'), false);
    assert.equal(await page.evaluate(() => selectedId), 'n0');
  } finally {
    await browser.close();
  }
});

test('activity is a sixth class and cases list optional activities in teaching order', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.click('#btn-schema');
    assert.match(await page.textContent('#detail'), /6 类节点/);
    assert.ok(await page.evaluate(() => currentData().edges.some(e =>
      e.type === 'HAS_ACTIVITY' && e.from === 'L:Case' && e.to === 'L:Activity')));
    await page.click('#btn-schema');
    await page.click('#btn-add-node');
    await page.fill('#f_name', '了解虹桥');
    await page.selectOption('#f_case_format', '项目式学习');
    await page.fill('#f_purpose', '观察结构');
    await page.click('#m-save');
    const add = page.locator('[data-add-rel="HAS_ACTIVITY"]');
    assert.ok(await add.isVisible());
    assert.equal(await page.locator('.section.missing').count(), 4);
    for (const seq of ['10', '2']) {
      await add.click();
      assert.equal(await page.inputValue('#f_sequence'), seq === '10' ? '1' : '11');
      await page.fill('#f_sequence', seq);
      await page.selectOption('#e_other', 'NEW:Activity');
      await page.click('#m-save');
      assert.ok(await page.isDisabled('#f__label'));
      assert.equal(await page.isVisible('#f__subtype'), false);
      await page.fill('#f_name', '第' + seq + '次搭建');
      await page.fill('#f_category', '搭建');
      await page.fill('#f_question', '拱桥怎么更稳？');
      await page.selectOption('#f_organization', '小组');
      await page.click('#m-save');
    }
    const activities = page.locator('.section').filter({has:add}).locator('.name');
    assert.match(await activities.first().textContent(), /第2次搭建/);
    assert.match(await activities.last().textContent(), /第10次搭建/);
    await activities.first().click();
    assert.match(await page.textContent('#detail'), /拱桥怎么更稳/);
    assert.match(await page.evaluate(() => selectedId), /^ac-/);
  } finally {
    await browser.close();
  }
});

test('activity records use one address per line and survive editing and reload', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.click('#btn-add-node');
    await page.selectOption('#f__label', 'Activity');
    await page.fill('#f_name', '参观蝴蝶基地');
    const photos = ['s3://archive/a,b.jpg', 'https://example.org/蝶.jpg'];
    for (const key of ['photos', 'audio', 'videos', 'works']) {
      assert.equal(await page.locator('#f_' + key).evaluate(el => el.tagName), 'TEXTAREA');
    }
    await page.fill('#f_photos', photos.join('\n\n'));
    await page.fill('#f_works', 'data:image/png;base64,AAAA');
    await page.click('#m-save');
    assert.match(await page.textContent('#form-err'), /作品地址/);
    await page.fill('#f_works', 's3://archive/clay.jpg');
    await page.fill('#f_dialogue', '毛毛虫会变成什么？');
    await page.click('#m-save');
    const id = await page.evaluate(() => selectedId);
    await page.reload();
    const saved = await page.evaluate(id => { select(id); return nodeById(id).props; }, id);
    assert.deepEqual(saved.photos, photos);
    assert.deepEqual(saved.works, ['s3://archive/clay.jpg']);
    assert.equal(saved.dialogue, '毛毛虫会变成什么？');
    await page.click('#btn-edit');
    assert.equal(await page.inputValue('#f_photos'), photos.join('\n'));
  } finally {
    await browser.close();
  }
});

test('an import cannot put inline media into an activity address field', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.click('#btn-import');
    await page.fill('#i-text', JSON.stringify({nodes:[{
      id:'a', label:'Activity', props:{name:'参观', photos:['data:image/png;base64,AAAA']}
    }], edges:[]}));
    await page.click('#i-paste');
    assert.match(await page.locator('#form-err').allTextContents().then(a => a.join('')), /照片地址/);
    assert.equal(await page.evaluate(() => !!nodeById('a')), false);
  } finally {
    await browser.close();
  }
});

test('four case subtypes are offered and editing a legacy case preserves its classification', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.click('#btn-add-node');
    const choices = page.locator('#f__subtype option:enabled:not([value=""])');
    const names = ['幼儿成长主题活动','魔方空间探究活动','四季节气节庆活动','兴趣培育社团活动'];
    assert.deepEqual((await choices.allTextContents()).map(s => s.split(' · ')[0]), names);
    await page.click('#m-cancel');
    await page.evaluate(() => {
      nodeById('cs-nap').subtype = 'DailyCare';
      save();
    });
    await page.reload();
    await page.evaluate(() => select('cs-nap'));
    assert.match(await page.textContent('#detail .subtype'), /生活照料/);
    await page.click('#btn-edit');
    assert.equal(await page.inputValue('#f__subtype'), 'DailyCare');
    assert.equal(await choices.count(), 4);
    await page.fill('#f_name', '旧午睡案例');
    await page.click('#m-save');
    assert.equal(await page.evaluate(() => nodeById('cs-nap').subtype), 'DailyCare');
    await page.click('#btn-edit');
    await page.selectOption('#f__subtype', 'ChildGrowthTheme');
    await page.click('#m-save');
    assert.equal(await page.evaluate(() => nodeById('cs-nap').subtype), 'ChildGrowthTheme');
  } finally {
    await browser.close();
  }
});

test('case form and subtype are independent, including imported theme cases', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    const old = {id:'legacy', label:'Case', subtype:'Festival',
      props:{name:'过端午',purpose:'体验节俗',case_format:'主题活动'}};
    await page.click('#btn-import');
    await page.fill('#i-text', JSON.stringify({nodes:[old], edges:[]}));
    await page.click('#i-paste');
    await page.click('#imp-replace');
    await page.evaluate(() => select('legacy'));
    await page.click('#btn-edit');
    assert.deepEqual(await page.locator('#f_case_format option').allTextContents(), ['—','主题式活动','项目式学习']);
    assert.equal(await page.inputValue('#f_case_format'), '主题式活动');
    await page.selectOption('#f__subtype', 'SeasonalFestival');
    await page.click('#m-save');
    await page.reload();
    await page.evaluate(() => select('legacy'));
    await page.click('#btn-edit');
    assert.equal(await page.inputValue('#f_case_format'), '主题式活动');
    await page.selectOption('#f_case_format', '项目式学习');
    await page.click('#m-save');
    const saved = await page.evaluate(() => nodeById('legacy'));
    assert.equal(saved.subtype, 'SeasonalFestival');
    assert.equal(saved.props.case_format, '项目式学习');
  } finally {
    await browser.close();
  }
});

test('teachers plan a case with an editable theme network and revisit the map', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.click('#btn-add-node');
    for (const old of ['summary','steps','duration','group_size','expected_outcome','actual_outcome',
                       'key_points','reflection','tags']) assert.equal(await page.locator('#f_' + old).count(), 0);
    assert.deepEqual(await page.locator('#f_maturity option').allTextContents(), ['—','草稿','试行','结项','获奖']);
    await page.fill('#f_name', '蝴蝶的一生');
    await page.fill('#f_origin', '在菜叶上遇到毛毛虫');
    await page.fill('#f_purpose', '观察生长');
    await page.fill('#f_summary_reflection', '下次增加观察时间');
    await page.selectOption('#f_maturity', '获奖');
    const map = page.locator('#f_theme_network');
    assert.equal(await map.locator('.map-root').textContent({timeout:1500}), '蝴蝶的一生');
    assert.deepEqual(await map.locator('.map-title').evaluateAll(items => items.map(i => i.value)),
      ['主要活动','活动形式','关键问题']);
    const branches = map.locator('.map-branch');
    await branches.first().locator('.map-idea').fill('参观基地');
    await branches.first().getByRole('button', {name:'添加想法'}).click();
    await branches.first().locator('.map-idea').last().fill('饲养毛毛虫');
    await branches.nth(1).locator('.map-idea').fill('小组观察');
    await branches.nth(2).locator('.map-idea').fill('为什么会变成蝴蝶？');
    await map.getByRole('button', {name:'添加分支'}).click();
    await branches.last().locator('.map-title').fill('家园合作');
    await branches.last().locator('.map-idea').fill('<观察记录>');
    await page.click('#m-save');
    const id = await page.evaluate(() => selectedId);
    await page.reload();
    const props = await page.evaluate(id => { select(id); return nodeById(id).props; }, id);
    assert.equal(props.origin, '在菜叶上遇到毛毛虫');
    assert.equal(props.summary_reflection, '下次增加观察时间');
    assert.equal(props.maturity, '获奖');
    assert.deepEqual(props.theme_network, [
      {title:'主要活动', ideas:['参观基地','饲养毛毛虫']}, {title:'活动形式', ideas:['小组观察']},
      {title:'关键问题', ideas:['为什么会变成蝴蝶？']}, {title:'家园合作', ideas:['<观察记录>']}
    ]);
    assert.equal(await page.locator('#detail .map-branch').count(), 4);
    assert.match(await page.textContent('#detail'), /<观察记录>/);
    assert.ok(await page.evaluate(() => toCypher(graph).includes(JSON.stringify(JSON.stringify(nodeById(selectedId).props.theme_network)))));
  } finally {
    await browser.close();
  }
});

test('edit, remove and cancel mind map changes on a narrow screen', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:390,height:844}});
    await page.goto(URL_);
    await page.evaluate(() => select('cs-blocks'));
    const original = await page.evaluate(() => nodeById('cs-blocks').props.theme_network);
    await page.click('#btn-edit');
    const map = page.locator('#f_theme_network');
    const branches = map.locator('.map-branch');
    assert.ok(await map.evaluate(el => el.scrollWidth <= el.clientWidth));
    assert.equal(await branches.first().getByRole('button', {name:'删除分支'}).count(), 1);
    await branches.first().getByRole('button', {name:'删除分支'}).click();
    await page.click('#m-cancel');
    assert.deepEqual(await page.evaluate(() => nodeById('cs-blocks').props.theme_network), original);
    await page.click('#btn-edit');
    await branches.last().getByRole('button', {name:'删除分支'}).click();
    await branches.first().getByRole('button', {name:'删除想法'}).first().click();
    await branches.first().locator('.map-title').fill('');
    await page.click('#m-save');
    assert.match(await page.textContent('#form-err'), /分支名称/);
    await branches.first().locator('.map-title').fill('搭建计划');
    await page.click('#m-save');
    const saved = await page.evaluate(() => nodeById('cs-blocks').props.theme_network);
    assert.deepEqual(saved, [{title:'搭建计划',ideas:original[0].ideas.slice(1)},original[1]]);
  } finally {
    await browser.close();
  }
});

test('editing older cases retains retired values without assigning an award', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    const original = {name:'旧版', purpose:'自主', maturity:'最佳实践', summary:'原简述',
      reflection:'原反思', steps:'原步骤', tags:['历史']};
    await page.evaluate(props => { nodeById('cs-nap').props = props; select('cs-nap'); }, original);
    await page.click('#btn-edit');
    assert.equal(await page.inputValue('#f_maturity'), '最佳实践');
    await page.fill('#f_name', '旧版修订');
    await page.click('#m-save');
    assert.deepEqual(await page.evaluate(() => nodeById('cs-nap').props), {...original, name:'旧版修订'});
    await page.click('#btn-edit');
    await page.selectOption('#f_maturity','结项');
    await page.click('#m-save');
    assert.equal(await page.evaluate(() => nodeById('cs-nap').props.maturity), '结项');
  } finally {
    await browser.close();
  }
});

test('malformed theme networks cannot replace the current graph', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    const result = await page.evaluate(() => {
      const bad = {id:'bad', label:'Case', props:{name:'导入',theme_network:[{title:'活动',ideas:'错误'}]}};
      try { importGraph(JSON.stringify({nodes:[bad], edges:[]})); }
      catch (error) { return error.message; }
      return '';
    });
    assert.match(result, /主题网络/);
  } finally {
    await browser.close();
  }
});

test('teachers can save a new mind map branch before adding ideas', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.click('#btn-add-node');
    await page.fill('#f_name', '主题探索');
    await page.fill('#f_purpose', '观察');
    await page.getByRole('button', {name:'添加分支'}).click();
    await page.locator('#f_theme_network .map-title').last().fill('待邀请的嘉宾');
    await page.click('#m-save');
    assert.deepEqual(await page.evaluate(() => nodeById(selectedId).props.theme_network),
      [{title:'待邀请的嘉宾', ideas:[]}]);
  } finally {
    await browser.close();
  }
});

test('retired philosophy fields stay out of the UI without losing older values', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.evaluate(() => {
      Object.assign(nodeById('ph-rhythm').props, {priority:'核心', tags:['旧标签']});
      select('ph-rhythm');
    });
    assert.doesNotMatch(await page.innerText('#detail .props'), /优先级|标签/);
    await page.click('#btn-edit');
    assert.equal(await page.locator('#f_priority, #f_tags').count(), 0);
    await page.fill('#f_statement', '倾听儿童的表达');
    await page.click('#m-save');
    const saved = await page.evaluate(() => nodeById('ph-rhythm').props);
    assert.equal(saved.statement, '倾听儿童的表达');
    await page.fill('#search', '旧标签');
    assert.equal(await page.evaluate(() => keywordMatch(nodeById('ph-rhythm'))), false);
    await page.fill('#search', '倾听儿童的表达');
    assert.equal(await page.evaluate(() => keywordMatch(nodeById('ph-rhythm'))), true);
    assert.equal(saved.priority, '核心');
    assert.deepEqual(saved.tags, ['旧标签']);
    await page.click('#btn-add-node');
    await page.selectOption('#f__label', 'Philosophy');
    assert.equal(await page.locator('#f_priority, #f_tags').count(), 0);
    await page.selectOption('#f__label', 'Resource');
    assert.equal(await page.locator('#f_tags').count(), 1);
  } finally {
    await browser.close();
  }
});

test('teachers can mark and unmark community resources independently of subtype', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:390,height:844}});
    await page.goto(URL_);
    await page.click('#btn-add-node');
    await page.selectOption('#f__label', 'Resource');
    assert.equal(await page.locator('#f__subtype option[value="Community"]').count(), 0);
    await page.selectOption('#f__subtype', 'Human');
    await page.fill('#f_name', '消防员');
    const box = page.getByRole('checkbox', {name:/社区资源/});
    assert.equal(await box.count(), 1);
    assert.equal(await box.isChecked(), false);
    await box.check();
    await page.click('#m-save');
    const id = await page.evaluate(() => selectedId);
    await page.reload();
    await page.evaluate(id => select(id), id);
    const node = () => page.evaluate(id => nodeById(id), id);
    assert.equal((await node()).subtype, 'Human');
    assert.equal((await node()).props.is_community, true);
    assert.match(await page.innerText('#detail'), /园外.*社区资源/);
    await page.click('#btn-edit');
    assert.equal(await box.isChecked(), true);
    await box.uncheck();
    await page.click('#m-save');
    assert.equal((await node()).props.is_community, false);
    assert.equal((await node()).subtype, 'Human');
    assert.match(await page.innerText('#detail'), /园内/);
    assert.doesNotMatch(await page.innerText('#detail .props'), /false|true/);
    assert.ok(await page.evaluate(() => toCypher(graph).includes('`is_community`: false')));
  } finally {
    await browser.close();
  }
});

test('legacy Community imports keep links and can be classified without losing the flag', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.evaluate(() => {
      const old = structuredClone(graph);
      for (const n of old.nodes) if (n.label === 'Resource') delete n.props.is_community;
      old.nodes.find(n => n.id === 'rs-nap-room').subtype = 'Community';
      importGraph(JSON.stringify(old));
    });
    await page.click('#imp-replace');
    await page.reload();
    const park = await page.evaluate(() => {
      select('rs-nap-room');
      return nodeById('rs-nap-room');
    });
    assert.equal(park.subtype, null);
    assert.equal(park.props.is_community, true);
    assert.equal(await page.evaluate(() => nodeById('rs-sink').props.is_community), false);
    await page.click('#btn-edit');
    assert.ok(await page.isChecked('#f_is_community'));
    await page.selectOption('#f__subtype', 'Space');
    await page.click('#m-save');
    await page.evaluate(() => select('cs-nap'));
    assert.match(await page.innerText('[data-goto="rs-nap-room"]'), /园外/);
    assert.ok(await page.evaluate(() => nodeById('rs-nap-room').props.is_community));
  } finally {
    await browser.close();
  }
});

test('import rejects text masquerading as a community checkbox value', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    const error = await page.evaluate(() => {
      const n = {id:'bad', label:'Resource', props:{name:'图书馆',is_community:'false'}};
      try { importGraph(JSON.stringify({nodes:[n],edges:[]})); }
      catch (err) { return err.message; }
    });
    assert.match(error, /社区资源/);
  } finally {
    await browser.close();
  }
});

test('community and in-school resources are distinguishable when searching and linking', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await page.evaluate(() => select('cs-nap'));
    await page.click('[data-add-rel="USES_RESOURCE"]');
    assert.match(await page.innerText('#e_other option[value="rs-music"]'), /园外.*社区资源/);
    assert.match(await page.innerText('#e_other option[value="rs-sink"]'), /园内/);
    await page.click('#m-cancel');
    for (const [keyword, id] of [['园内','rs-sink'], ['园外','rs-music'], ['社区资源','rs-music']]) {
      await page.fill('#search', keyword);
      const hits = await page.evaluate(() => graph.nodes.filter(keywordMatch).map(n => n.id));
      assert.ok(hits.includes(id));
      assert.ok(!hits.includes(id === 'rs-sink' ? 'rs-music' : 'rs-sink'));
    }
  } finally {
    await browser.close();
  }
});

test('cloud results show a separate scope marker alongside the original resource name', async () => {
  const browser = await chromium.launch();
  try {
    const page = await searchPage(browser, route => route.fulfill({json:{available:false, ids:[]}}));
    await page.evaluate(() => { nodeById('n2').props.is_community = true; });
    await page.fill('#search', '园外');
    const hit = page.locator('#search-results button');
    assert.equal(await hit.count(), 1);
    assert.equal(await hit.getAttribute('data-scope'), '园外');
    assert.equal(await hit.textContent(), '音乐');
    await page.fill('#search', '入睡');
    assert.equal(await hit.getAttribute('data-scope'), '园内');
    assert.equal(await hit.textContent(), '入睡故事');
  } finally {
    await browser.close();
  }
});

test('personal MCP token appears once, supports rotation and revocation, and explains shared DEMO', async () => {
  const browser = await chromium.launch();
  try {
    const html = await readFile(join(ROOT, 'builder/index.html'), 'utf8');
    const page = await browser.newPage({viewport: {width:390, height:820}});
    page.setDefaultTimeout(3500);
    await page.goto(URL_);
    assert.ok(!await page.isVisible('#mcp-open'));
    const secret = 'kg_' + 'x'.repeat(39) + 'aB93';
    let account = 'T01', current = null, enabled = false;
    await page.route('https://kg.test/', route => route.fulfill({contentType:'text/html',
      body:html.replace('<body>', `<body data-cloud="true" data-account="${account}" ${enabled?'data-mcp="true"':''}>`)}));
    await page.route('https://kg.test/api/graph', route => route.fulfill({
      json:{version:'1',graph:{nodes:[],edges:[]}}}));
    const requests = [];
    await page.route('https://kg.test/api/mcp-token', route => {
      const req = route.request(), method = req.method();
      requests.push(method);
      assert.equal(req.headers()['x-kg-account'], account);
      if (method === 'GET') return route.fulfill({json:{current}});
      if (method !== 'POST') assert.equal(req.headers()['if-match'], '"'+current.generation+'"');
      if (method === 'DELETE') {
        current = null;
        return route.fulfill({status:204});
      }
      const token = method === 'POST' ? secret : secret.slice(0,-4)+'jF78';
      current = {suffix:token.slice(-4), generation:String(requests.length), created_at:'2026-01-01T00:00:00Z'};
      return route.fulfill({status:201,json:{current,token}});
    });
    await page.goto('https://kg.test/');
    assert.ok(!await page.isVisible('#mcp-open'));
    enabled = true;
    await page.reload();
    const dialog = page.getByRole('dialog');
    const click = name => dialog.getByRole('button', {name,exact:true}).click();
    await page.click('#mcp-open');
    await click('申请令牌');
    await dialog.getByText(secret, {exact:true}).waitFor();
    assert.match(await dialog.innerText(), /仅显示一次/);
    assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth));
    await page.evaluate(() => Object.defineProperty(navigator,'clipboard',{
      value:{writeText:async text => { window.copied = text; }}
    }));
    await click('复制令牌');
    assert.equal(await page.evaluate(() => window.copied), secret);
    await click('关闭');
    assert.ok(!(await page.content()).includes(secret));
    assert.ok(!await page.evaluate(s => JSON.stringify([localStorage,sessionStorage,graph]).includes(s), secret));
    await page.click('#mcp-open');
    await dialog.getByText(/••••aB93/).waitFor();
    await click('重置令牌');
    await click('取消');
    await click('重置令牌');
    await click('确认重置');
    await dialog.getByText(/jF78$/).waitFor();
    await page.keyboard.press('Escape');
    await page.click('#mcp-open');
    await click('撤销令牌');
    await click('确认撤销');
    await dialog.getByRole('button',{name:'申请令牌'}).waitFor();
    assert.deepEqual(requests,['GET','POST','GET','PUT','GET','DELETE']);
    account = 'DEMO';
    await page.reload();
    await page.click('#mcp-open');
    assert.match(await dialog.innerText(), /共用/);
    assert.match(await dialog.innerText(), /演示图谱/);
  } finally { await browser.close(); }
});

test('MCP review shows safe previews, checks revisions and refreshes only after publication', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: {width:390, height:800} });
    page.setDefaultTimeout(2600);
    await page.goto(URL_);
    assert.ok(!await page.isVisible('#review-open'));
    const html = await readFile(join(ROOT, 'builder/index.html'), 'utf8');
    let account = 'T01', published = false, stale = true;
    const draft = {id:2, draft_id:'rain', author:'T01', revision:1, graph:{
      nodes:[{id:'c1', label:'Case', props:{name:'<img src=x>看雨',purpose:'观察雨滴'}}],
      edges:[{id:'e1', type:'USES_RESOURCE', from:'c1', to:'window'}]}};
    const actions = [];
    await page.route('https://kg.test/', r => r.fulfill({contentType:'text/html',
      body:html.replace('<body>', `<body data-cloud="true" data-account="${account}" data-reviews="true" data-sharing="true">`)}));
    await page.route('https://kg.test/api/graph', r => r.fulfill({json:{version:published?'2':'1',
      graph:published?draft.graph:{nodes:[],edges:[]}}}));
    await page.route('https://kg.test/api/ai-sharing', r => r.fulfill({json:{manage:false,nodes:[
      {id:'c1',label:'Case',name:'看雨',fields:{},links:[],status:'internal',audience:'internal'}]}}));
    await page.route('https://kg.test/api/reviews**', r => {
      const req = r.request();
      assert.equal(req.headers()['x-kg-account'], account);
      if (req.method() === 'GET') return r.fulfill({json:{
        reviewer:account==='T03',drafts:published?[]:[draft],more:false}});
      const body = req.postDataJSON();
      actions.push(body);
      if (stale) {
        stale = false;
        draft.revision++;
        return r.fulfill({status:409});
      }
      published = true;
      return r.fulfill({json:{status:'approved'}});
    });
    page.on('dialog', d => d.accept());
    await page.goto('https://kg.test/');
    await page.click('#review-open');
    const dialog = page.locator('#review-dialog');
    await dialog.getByText(/观察雨滴/).first().waitFor();
    assert.match(await dialog.innerText(), /<img src=x>看雨/);
    assert.match(await dialog.innerText(), /园内图谱.*AI 查询.*单独授权/);
    assert.equal(await dialog.locator('img, [data-decision]').count(), 0);
    assert.equal(await page.evaluate(() => graph.nodes.length), 0);
    account = 'T03';
    await page.reload();
    await page.click('#review-open');
    await dialog.getByRole('button', {name:'驳回'}).click();
    await dialog.getByText(/已变更/).waitFor();
    assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth));
    await dialog.getByRole('button', {name:'通过并发布'}).click();
    await page.waitForFunction(() => graph.nodes[0]?.id === 'c1');
    assert.deepEqual(actions,[{id:2,revision:1,action:'reject'},{id:2,revision:2,action:'approve'}]);
    await dialog.getByText(/没有待审核/).waitFor();
    assert.match(await dialog.locator("#review-status").innerText(), /已发布到园内图谱/);
    await dialog.getByRole('button',{name:'查看 AI 共享'}).click();
    await page.locator('#sharing-list article').waitFor();
    assert.equal(await page.inputValue('#sharing-case'),'c1');
    await page.keyboard.press('Escape');
    assert.ok(!await dialog.isVisible());
  } finally { await browser.close(); }
});

test('MCP self-review asks the owner twice, blocks teacher reviewers and preserves DEMO', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport:{width:390,height:800} });
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT, 'builder/index.html'), 'utf8');
    let account = 'T03', cancelAt = 0;
    const messages = [], actions = [];
    const graph = {nodes:[{id:'rain',label:'Case',props:{name:'看雨',purpose:'观察'}}],edges:[]};
    await page.route('https://kg.test/', r => r.fulfill({contentType:'text/html',
      body:html.replace('<body>', `<body data-cloud="true" data-account="${account}" data-reviews="true">`)}));
    await page.route('https://kg.test/api/graph', r => r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('https://kg.test/api/reviews**', r => {
      if (r.request().method() === 'GET') return r.fulfill({json:{reviewer:true, more:false,
        drafts:[{id:9,draft_id:'rain',revision:3,author:account,graph}]}});
      actions.push(r.request().postDataJSON());
      return r.fulfill({json:{status:actions.at(-1).action === 'reject' ? 'rejected' : 'approved'}});
    });
    page.on('dialog', d => {
      messages.push(d.message());
      return messages.length === cancelAt ? d.dismiss() : d.accept();
    });
    const item = page.locator('#review-list article');
    async function openAs(name) {
      account = name;
      await page.goto('https://kg.test/');
      await page.click('#review-open');
      await item.waitFor();
    }
    await openAs('T03');
    assert.match(await item.innerText(), /等待其他审核人/);
    assert.equal(await item.locator('[data-decision]').count(), 0);
    await openAs('OWNER');
    assert.match(await item.innerText(), /本人投稿/);
    for (const action of ['approve', 'reject']) {
      const btn = item.locator(`[data-decision="${action}"]`);
      for (const step of [1, 2, 0]) {
        cancelAt = step;
        messages.length = 0;
        const count = actions.length;
        await btn.click();
        assert.match(messages[0], /rain.*第 3 版/);
        assert.equal(messages.length, cancelAt || 2);
        if (cancelAt !== 1) assert.match(messages[1], /本人.*准确性.*隐私/);
        if (cancelAt) assert.equal(actions.length, count);
        else {
          await page.locator('#review-status').filter({hasText:action === 'reject' ? /已驳回/ : /已发布/}).waitFor();
          assert.deepEqual(actions.at(-1), {id:9,revision:3,action,confirm_self_review:true});
        }
      }
    }
    await openAs('DEMO');
    messages.length = 0;
    await item.locator('[data-decision=approve]').click();
    await page.getByText(/已发布到园内图谱/).waitFor();
    assert.equal(messages.length, 1);
    assert.deepEqual(actions.at(-1), {id:9,revision:3,action:'approve'});
  } finally { await browser.close(); }
});

test('teaching citations resolve only in the signed-in graph without writing', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const html = await readFile(join(ROOT, 'builder/index.html'), 'utf8');
    const nodes = [{id:'春&风', label:'Case', props:{name:'春天户外观察'}}];
    const methods = [];
    await page.route('https://kg.test/', route => route.fulfill({
      contentType:'text/html', body:html.replace('<body>', '<body data-cloud="true" data-account="T01">')
    }));
    await page.route('https://kg.test/api/graph', route => {
      methods.push(route.request().method());
      return route.fulfill({json:{version:'v1', graph:{nodes,edges:[]}}});
    });
    const id = encodeURIComponent(nodes[0].id);
    await page.goto('https://kg.test/#kg=live&node='+id);
    await page.waitForSelector('#detail h2', {timeout:2000});
    assert.equal(await page.innerText('#detail h2'), nodes[0].props.name);
    await page.goto('https://kg.test/#kg=demo&node='+id);
    await page.waitForSelector('#detail .err', {timeout:2000});
    assert.equal(await page.locator('#detail h2').count(), 0);
    assert.match(await page.innerText('#detail'), /图谱不符/);
    await page.goto('https://kg.test/#kg=live&node=removed');
    await page.getByText(/未找到引用/).waitFor({timeout:2000});
    assert.deepEqual(methods, ['GET']);
  } finally { await browser.close(); }
});

test('a citation survives login without sending the node ID to the server', async () => {
  const {createServer} = await import('node:http');
  const login = await readFile(join(ROOT, 'web/login.html'), 'utf8');
  const html = await readFile(join(ROOT, 'builder/index.html'), 'utf8');
  const requests = [];
  let loggedIn = false;
  // Playwright route handlers skip the redirected GET. Exercise a real HTTP 303.
  const server = createServer(async (req, res) => {
    let body = '';
    for await (const chunk of req) body += chunk;
    requests.push([req.url, body]);
    if (req.url === '/login' && req.method === 'POST') {
      loggedIn = true;
      res.writeHead(303, {Location:'/'});
      return res.end();
    }
    if (req.url === '/api/graph') {
      const nodes = [{id:'ref123', label:'Case', props:{name:'树叶拓印'}}];
      return res.end(JSON.stringify({version:'v1',graph:{nodes,edges:[]}}));
    }
    res.setHeader('Content-Type', 'text/html;charset=utf-8');
    res.end(loggedIn ? html.replace('<body>', '<body data-cloud="true" data-account="DEMO">') : login);
  });
  const browser = await chromium.launch();
  try {
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    const page = await browser.newPage();
    await page.goto('http://127.0.0.1:'+server.address().port+'/#kg=demo&node=ref123');
    await page.fill('#password', 'example');
    await page.click('form button');
    await page.waitForSelector('#detail h2', {timeout:2500});
    assert.equal(await page.innerText('#detail h2'), '树叶拓印');
    assert.doesNotMatch(JSON.stringify(requests), /ref123/);
  } finally { server.close(); await browser.close(); }
});

test('AI sharing scopes the review to one case and its activities and resources on mobile', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:375,height:812}});
    page.setDefaultTimeout(2600);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    let account = 'T01';
    const node = (id,label,name,links=[]) => ({id,label,name,links,fields:{},revision:'v1',audience:'internal',status:'internal'});
    const nodes = [
      {...node('c','Case','有趣的扎染',[['HAS_ACTIVITY','a'],['USES_RESOURCE','r']]),fields:{purpose:'<img src=x>染布'}},
      node('a','Activity','捆扎',[['USES_RESOURCE','r'],['USES_RESOURCE','s']]),
      node('r','Resource','白布'), {...node('s','Resource','受限资料'),status:'withheld',fields:null},
      node('other','Case','其他案例',[['USES_RESOURCE','r']]),node('t','Resource','其他资源')];
    await page.route('https://kg.test/', r => r.fulfill({contentType:'text/html',
      body:html.replace('<body>', `<body data-cloud="true" data-account="${account}" data-sharing="true">`)}));
    await page.route('https://kg.test/api/graph', r => r.fulfill({json:{version:'1',graph:{
      nodes:nodes.map(n=>({id:n.id,label:n.label,props:{name:n.name}})),edges:[]}}}));
    const requests = [];
    await page.route('https://kg.test/api/ai-sharing', r => {
      const req = r.request();
      assert.equal(req.headers()['x-kg-account'], account);
      if (req.method() === 'GET') return r.fulfill({json:{manage:account==='DEMO',nodes}});
      requests.push(req.postDataJSON());
      if (requests.length === 1) return r.fulfill({status:409});
      for (const n of nodes.slice(0,3)) Object.assign(n,{audience:'agent',status:'keyword',revision:'v2'});
      return r.fulfill({json:{changed:3}});
    });
    await page.goto('https://kg.test/');
    await page.waitForFunction(() => graph.nodes.some(n => n.id === 'c'));
    await page.evaluate(() => select('c'));
    await page.click('#case-sharing');
    const dialog = page.locator('#sharing-dialog');
    await dialog.getByText('捆扎',{exact:true}).waitFor();
    assert.equal(await dialog.locator('article').count(),4);
    assert.equal(await dialog.locator('input[type=checkbox]').count(),0);
    assert.ok(await page.isHidden('#sharing-all'));
    assert.match(await dialog.innerText(),/仅园内/);
    assert.match(await dialog.innerText(),/人工排除/);
    assert.doesNotMatch(await dialog.innerText(),/其他资源/);
    assert.match(await dialog.innerText(),/1 个案例 · 1 个活动 · 2 个资源/);
    await dialog.locator('article').filter({hasText:'白布'}).last().locator('summary').click();
    assert.match(await dialog.innerText(),/← .*其他案例/);
    await dialog.locator('summary').first().click();
    assert.match(await dialog.innerText(),/<img src=x>染布/);
    assert.equal(await dialog.locator('img').count(),0);
    assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth));

    account = 'DEMO';
    await page.reload();
    page.on('dialog', d => d.accept());
    await page.click('#sharing-open');
    const all = dialog.locator('#sharing-all');
    const boxes = dialog.locator('input[type=checkbox]:checked');
    await dialog.locator('article').first().waitFor();
    assert.ok(await all.isVisible(), 'the default overview should offer select all');
    assert.equal(await all.innerText(),'全选 5 条');
    await all.click();
    assert.equal(await boxes.count(),5);
    assert.ok(await page.isDisabled('#sharing-apply'));
    await page.fill('#sharing-query','资源');
    assert.equal(await boxes.count(),0);
    assert.equal(await all.innerText(),'全选 1 条');
    await all.click();
    assert.deepEqual(await boxes.evaluateAll(items=>items.map(item=>item.value)),['t']);
    await page.fill('#sharing-query','受限');
    assert.ok(await all.isDisabled());
    assert.equal(requests.length,0);
    await page.fill('#sharing-query','');
    await page.selectOption('#sharing-case','c');
    assert.equal(await dialog.locator(':checked[type=checkbox]').count(),0);
    await page.click('#sharing-all');
    assert.equal(await dialog.locator(':checked[type=checkbox]').count(),3);
    await page.fill('#sharing-query','白布');
    assert.equal(await dialog.locator(':checked[type=checkbox]').count(),0);
    await page.fill('#sharing-query','');
    for (let i=0; i<2; i++) {
      await page.click('#sharing-all');
      assert.ok(await page.isDisabled('#sharing-apply'));
      await page.fill('#sharing-key','x'.repeat(43));
      await page.click('#sharing-apply');
      await dialog.getByText(i ? /关键词可查/ : /整批未变更/).first().waitFor();
      assert.equal(await page.inputValue('#sharing-key'),'');
      assert.equal(await dialog.locator(':checked[type=checkbox]').count(),0);
      assert.deepEqual(requests[i],{audience:'agent',key:'x'.repeat(43),
        nodes:['c','a','r'].map(id=>({id,revision:'v1'}))});
    }
    await page.selectOption('#sharing-mode','internal');
    assert.equal(await dialog.locator('input[type=checkbox]:enabled').count(),3);
    assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth));
    assert.ok(await page.locator('#sharing-key').evaluate(el => el.clientWidth >= 110));
    await page.fill('#sharing-key','private');
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => !document.querySelector('#sharing-key').value);
  } finally { await browser.close(); }
});

test('AI sharing can complete a partial selection and clear it without submitting', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:1440,height:900}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const nodes = Array.from({length:59}, (_,i) => ({
      id:'n'+i, label:'Resource', name:'资料'+i, fields:{}, links:[], revision:'v1',
      audience:i<26?'internal':'agent', status:i<26?'internal':'ready'
    }));
    await page.route('https://kg.test/', r => r.fulfill({contentType:'text/html',
      body:html.replace('<body>', '<body data-cloud="true" data-account="OWNER" data-sharing="true">')}));
    await page.route('https://kg.test/api/graph', r => r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    const methods = [];
    await page.route('https://kg.test/api/ai-sharing', r => {
      methods.push(r.request().method());
      return r.fulfill({json:{manage:true,nodes}});
    });
    await page.goto('https://kg.test/');
    await page.click('#sharing-open');
    const all = page.locator('#sharing-all'), clear = page.locator('#sharing-clear');
    const boxes = page.locator('#sharing-list input');
    const selected = page.locator('#sharing-list input:checked');
    await all.waitFor();
    assert.equal(await all.innerText(),'全选 26 条');
    for (let i=0; i<15; i++) await boxes.nth(i).check();
    assert.equal(await selected.count(),15);
    assert.equal(await all.innerText(),'全选 26 条');
    assert.ok(await clear.isEnabled());
    await all.click();
    assert.equal(await selected.count(),26);
    await clear.click();
    assert.equal(await selected.count(),0);
    assert.ok(await clear.isDisabled());
    await all.click();
    await page.selectOption('#sharing-mode','internal');
    assert.equal(await selected.count(),0);
    assert.equal(await all.innerText(),'全选 33 条');
    await all.click();
    assert.equal(await selected.count(),33);
    assert.equal(await selected.first().inputValue(),'n26');
    assert.deepEqual(methods,['GET']);
  } finally { await browser.close(); }
});

test('MCP revision review shows escaped before and after values and prevents stale approval', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:375,height:812}});
    page.setDefaultTimeout(2800);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const draft = {id:7,author:'T01',draft_id:'butterfly',revision:2,graph:{nodes:[],edges:[],updates:[
      {id:'visit',base_version:'v1',props:{content:'<img src=x>分组观察',question:'发现什么？'}}]}};
    const diff = [{id:'visit',name:'实地参访',label:'Activity',before:{content:null,question:'观察什么？'},
                   after:draft.graph.updates[0].props}];
    let stale = false;
    const actions = [];
    await page.route('https://kg.test/', r => r.fulfill({contentType:'text/html',
      body:html.replace('<body>', '<body data-cloud="true" data-account="OWNER" data-reviews="true">')}));
    await page.route('https://kg.test/api/graph', r => r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('https://kg.test/api/reviews**', r => {
      if (r.request().method() === 'GET') return r.fulfill({json:{
        reviewer:true,drafts:[stale ? {...draft,conflict:'节点版本已变化'} : {...draft,diff}],more:false}});
      actions.push(r.request().postDataJSON());
      stale = true;
      return r.fulfill({status:409});
    });
    page.on('dialog', d=>d.accept());
    await page.goto('https://kg.test/');
    await page.click('#review-open');
    const item = page.locator('#review-list article');
    const text = await item.innerText();
    for (const value of ['修订','实地参访','活动内容','未填写','<img src=x>分组观察','观察什么？','发现什么？','重新授权'])
      assert.ok(text.includes(value),value);
    assert.equal(await item.locator('img').count(),0);
    assert.ok(await page.locator('#review-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
    await item.locator('[data-decision=approve]').click();
    await item.getByText(/节点版本已变化/).waitFor();
    assert.equal(await item.locator('[data-decision=approve]').count(),0);
    assert.ok(await item.locator('[data-decision=reject]').isVisible());
    assert.deepEqual(actions,[{id:7,revision:2,action:'approve_revision'}]);
  } finally { await browser.close(); }
});

test('named client defaults to read only and revokes one grant on mobile', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:375,height:750}});
    page.setDefaultTimeout(2500);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const secret = 'kg_' + 'z'.repeat(43);
    let clients = [];
    await page.route('https://kg.test/', route => route.fulfill({contentType:'text/html',
      body:html.replace('<body>', '<body data-cloud="true" data-account="T01" data-mcp="true" data-clients="true" data-reviews="true">')}));
    await page.route('https://kg.test/api/graph', route => route.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('https://kg.test/api/agent-clients', route => {
      const req = route.request();
      assert.equal(req.headers()['x-kg-account'],'T01');
      if (req.method()==='GET') return route.fulfill({json:{clients}});
      const data = req.postDataJSON();
      if (req.method()==='POST') {
        assert.deepEqual(data,{name:'WorkBuddy',access:'read',days:30});
        clients = [{...data,id:'abc',suffix:'zzzz',expires_at:'2027-01-01T12:00:00Z'}];
        return route.fulfill({status:201,json:{id:'abc',token:secret}});
      }
      assert.deepEqual(data,{id:'abc'});
      clients = [];
      return route.fulfill({status:204});
    });
    await page.goto('https://kg.test/');
    await page.click('#mcp-open');
    const dialog = page.getByRole('dialog');
    const click = name => dialog.getByRole('button',{name,exact:true}).click();
    await page.getByLabel('客户端名称').fill('WorkBuddy');
    await click('创建令牌');
    await dialog.getByText(secret,{exact:true}).waitFor();
    await click('关闭');
    assert.ok(!(await page.content()).includes(secret));
    await page.click('#mcp-open');
    await dialog.getByText(/••••zzzz/).waitFor();
    assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth));
    await click('撤销 WorkBuddy');
    await click('确认撤销');
    await dialog.getByText('还没有独立授权').waitFor();
    assert.deepEqual(clients,[]);
  } finally { await browser.close(); }
});

async function openGuide(browser, account = 'DEMO', origin = 'https://kg.test:8443') {
  const page = await browser.newPage({viewport:{width:360,height:760}});
  page.setDefaultTimeout(2500);
  const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
  const flags = '<body data-cloud="true" data-account="' + account + '" data-mcp="true" data-clients="true" data-reviews="true">';
  await page.route(origin+'/', route => route.fulfill({contentType:'text/html',body:html.replace('<body>', flags)}));
  await page.route(origin+'/api/graph', route => route.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
  const requests = [];
  await page.route(origin+'/api/agent-clients', route => {
    requests.push(route.request().method());
    return route.fulfill({json:{clients:[]}});
  });
  await page.goto(origin+'/');
  await page.click('#mcp-open');
  if (origin.startsWith('https:')) await page.getByLabel('客户端名称').waitFor();
  return {page, requests};
}

test('AI guide copies read-only diagnostics and cross-session resume without issuing credentials', async () => {
  const browser = await chromium.launch();
  try {
    for (const account of ['T01','DEMO']) {
      const {page, requests} = await openGuide(browser, account);
      await page.evaluate(() => {
        window.copies = [];
        Object.defineProperty(navigator, 'clipboard', {value:{writeText:t=>window.copies.push(t)}});
      });
      for (const name of ['复制连接诊断','复制续建指令']) await page.getByText(name,{exact:true}).click();
      const [check,resume] = await page.evaluate(()=>window.copies);
      assert.match(check,/check_connection.*401.*503/s);
      assert.match(resume,/summary_only.*approved.*pending.*rejected.*next_after/s);
      for (const prompt of [check,resume]) {
        assert.ok(prompt.includes(account==='DEMO' ? 'DEMO 演示库' : '正式库'));
        assert.match(prompt,/只读/);
        assert.doesNotMatch(prompt,/Bearer|kg_|T01|save_draft/);
      }
      assert.deepEqual(requests,['GET']);
      assert.ok(await page.locator('#mcp-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
    }
  } finally { await browser.close(); }
});

test('AI guide copies a safe size-aware submission workflow and failure recovery on mobile', async () => {
  const browser = await chromium.launch();
  try {
    for (const account of ['T01','DEMO']) {
      const {page,requests} = await openGuide(browser,account);
      await page.setViewportSize({width:360,height:780});
      await page.evaluate(() => {
        window.copies = [];
        Object.defineProperty(navigator, 'clipboard', {value:{writeText:t=>window.copies.push(t)}});
      });
      await page.getByText('复制分批投稿指令',{exact:true}).click();
      await page.click('#agent-resume-copy');
      const [plan,resume] = await page.evaluate(()=>window.copies);
      assert.match(plan,/check_connection.*get_ontology.*UTF-8.*16384.*12288/s);
      assert.match(plan,/draft_id.*审核.*validate_draft.*明确确认.*save_draft/s);
      assert.match(plan,/单项超限/);
      for (const prompt of [plan,resume]) {
        assert.ok(prompt.includes(account==='DEMO' ? 'DEMO 演示库' : '正式库'));
        for (const term of ['413','429','503','原账号','未确认','summary_only','版本冲突','不要自动重投'])
          assert.ok(prompt.includes(term),term);
        assert.doesNotMatch(prompt,/Bearer|kg_|T01/);
      }
      await page.evaluate(()=>{navigator.clipboard.writeText=()=>Promise.reject()});
      await page.click('#agent-batch-copy');
      assert.ok(await page.isVisible('#agent-batch'));
      assert.ok(await page.locator('#mcp-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
      assert.deepEqual(requests,['GET']);
    }
  } finally { await browser.close(); }
});

test('AI guide uses the current HTTPS origin and account and never issues a token on selection', async () => {
  const browser = await chromium.launch();
  try {
    for (const account of ['DEMO','T01']) {
      const {page,requests} = await openGuide(browser,account);
      assert.equal(await page.textContent('#mcp-open'),'连接 AI 助手');
      const agent = page.getByLabel('选择助手');
      assert.deepEqual(await agent.locator('option').allTextContents(),
        ['Codex','Qwen（千问）','DeepSeek Harness','腾讯 WorkBuddy','教育局自研 Agent']);
      await page.getByLabel('客户端名称').fill('教研室电脑');
      for (const name of ['codex','qwen','deepseek','workbuddy','custom']) {
        await agent.selectOption(name);
        assert.equal(await page.textContent('#agent-endpoint'),'https://kg.test:8443/mcp'+(account==='DEMO'?'':'-live'));
        assert.equal(await page.getByLabel('客户端名称').inputValue(),'教研室电脑');
        assert.equal(await page.getByLabel('授权范围').inputValue(),'read');
        assert.ok(await page.locator('#mcp-dialog').evaluate(el => el.scrollWidth <= el.clientWidth));
      }
      assert.deepEqual(requests,['GET']);
    }
    const {page} = await openGuide(browser,'DEMO','http://kg.test');
    assert.match(await page.innerText('#mcp-dialog'),/HTTPS/);
    assert.ok(!await page.isVisible('#agent-endpoint'));
  } finally { await browser.close(); }
});

test('AI guide copies credential-free settings for each host and platform', async () => {
  const browser = await chromium.launch();
  try {
    const {page} = await openGuide(browser);
    await page.evaluate(() => {
      window.copies = [];
      navigator.clipboard.writeText = async text => window.copies.push(text);
    });
    const select = name => page.getByLabel('选择助手').selectOption(name);
    const template = async () => {
      await page.getByRole('button',{name:'复制配置模板'}).click();
      return page.evaluate(() => window.copies.at(-1));
    };
    await page.getByRole('button',{name:'复制地址'}).click();
    assert.equal(await page.evaluate(() => window.copies[0]),'https://kg.test:8443/mcp');
    await page.getByText('查看配置步骤').click();
    for (const os of ['Windows','macOS']) {
      await page.getByLabel('操作系统').selectOption({label:os});
      const config = await template();
      assert.match(config,/codex mcp add .*--url 'https:\/\/kg.test:8443\/mcp' --bearer-token-env-var KG_MCP_TOKEN/);
      assert.match(config,os==='Windows'?/Read-Host .* -AsSecureString/:/read -rs .*&& export KG_MCP_TOKEN/);
      assert.ok(!config.includes('kg_'));
    }
    for (const [agent,check] of [['qwen',/普通客户端.*百炼/],['workbuddy',/WorkBuddy.*版本/],
      ['deepseek',/运行框架/],['custom',/服务端/]]) {
      await select(agent);
      assert.match(await page.innerText('#agent-guide'),check);
      assert.match(await page.innerText('#agent-guide'),/待实测/);
      const config = await template();
      assert.match(config,/Streamable HTTP/);
      assert.match(config,/Bearer/);
      assert.doesNotMatch(config,/codex|kg_/);
      assert.ok(await page.locator('#mcp-dialog').evaluate(el => el.scrollWidth <= el.clientWidth));
    }
    await page.evaluate(() => { navigator.clipboard.writeText = async () => { throw Error(); }; });
    await page.getByRole('button',{name:'复制地址'}).click();
    assert.match(await page.innerText('#agent-guide'),/手动复制/);
  } finally { await browser.close(); }
});

test('AI guide provides a conditional read-only API handoff only for DEMO developers', async () => {
  const browser = await chromium.launch();
  try {
    for (const account of ['DEMO','T01']) {
      const {page} = await openGuide(browser,account);
      await page.getByText('查看配置步骤').click();
      for (const agent of ['deepseek','custom','qwen','workbuddy','codex']) {
        await page.getByLabel('选择助手').selectOption(agent);
        const api = account==='DEMO' && ['deepseek','custom'].includes(agent);
        assert.equal(await page.isVisible('#agent-api'),api);
        if (api) {
          assert.match(await page.innerText('#agent-api'),/管理员.*开通.*只读/);
          await page.evaluate(() => { navigator.clipboard.writeText = async text => { window.copy = text; }; });
          await page.getByRole('button',{name:'复制 API 示例'}).click();
          const copy = await page.evaluate(() => window.copy);
          assert.match(copy,/POST https:\/\/kg.test:8443\/api\/v1\/knowledge\/search/);
          assert.match(copy,/Authorization: Bearer </);
          assert.deepEqual(JSON.parse(copy.split('\n').at(-1)),{query:'午睡',label:'Case'});
        } else {
          assert.doesNotMatch(await page.textContent('#agent-guide'),/api\/v1/);
        }
      }
    }
  } finally { await browser.close(); }
});

test('AI guide separates authorization from verification and keeps the one-time secret out of copies', async () => {
  const browser = await chromium.launch();
  try {
    const {page} = await openGuide(browser);
    const secret = 'kg_' + 'w'.repeat(43);
    await page.route('**/api/agent-clients', route => {
      if (route.request().method()==='POST') {
        assert.deepEqual(route.request().postDataJSON(),{name:'教研',access:'write',days:30});
        return route.fulfill({status:201,json:{token:secret}});
      }
      return route.fulfill({json:{clients:[
        {name:'教研',id:'abc',suffix:'wwww',access:'write',expires_at:'2030-01-01T00:00:00Z'},
        {name:'旧电脑',id:'xyz',suffix:'yyyy',access:'read',expired:true}
      ]}});
    });
    await page.evaluate(() => {
      window.copies = [];
      navigator.clipboard.writeText = async text => window.copies.push(text);
    });
    await page.getByLabel('客户端名称').fill('教研');
    await page.getByLabel('授权范围').selectOption('write');
    assert.match(await page.innerText('#client-panel'),/本人确认.*人工审核/);
    await page.getByText('创建令牌').click();
    await page.getByText(secret,{exact:true}).waitFor();
    await page.getByText('查看配置步骤').click();
    await page.getByText('复制配置模板').click();
    await page.getByText('验证与排查').click();
    const guide = await page.innerText('#agent-guide');
    for (const word of ['401','证书','撤销','共享','浏览器']) assert.ok(guide.includes(word));
    await page.getByText('复制试问').click();
    const copies = await page.evaluate(() => window.copies);
    assert.equal(copies.length,2);
    assert.match(copies[1],/实际调用.*午睡.*节点 ID.*未查到/);
    assert.ok(!copies.join('').includes(secret));
    await page.keyboard.press('Escape');
    assert.ok(!(await page.content()).includes(secret));
    await page.click('#mcp-open');
    await page.getByText(/••••wwww/).waitFor();
    const panel = await page.innerText('#client-panel');
    assert.match(panel,/教研.*已授权/);
    assert.match(panel,/旧电脑.*已到期/);
    assert.doesNotMatch(panel,/已连接/);
  } finally { await browser.close(); }
});

test('AI guide resets stale copy feedback and keeps the active client clear on reopen', async () => {
  const browser = await chromium.launch();
  try {
    const {page} = await openGuide(browser);
    await page.getByLabel('选择助手').selectOption('deepseek');
    await page.getByText('查看配置步骤').click();
    await page.getByText('复制地址').click();
    await page.locator('#agent-feedback').waitFor();
    await page.click('#mcp-close');
    await page.click('#mcp-open');
    assert.equal(await page.textContent('#agent-feedback'),'');
    assert.ok(!await page.isVisible('#agent-config'));
    assert.equal(await page.getByLabel('选择助手').inputValue(),'deepseek');
    assert.match(await page.getByLabel('客户端名称').getAttribute('placeholder'),/DeepSeek Harness/);
  } finally { await browser.close(); }
});

test('AI guide gives Qwen Go an actionable setup task without opening manual settings', async () => {
  const browser = await chromium.launch();
  try {
    const {page,requests} = await openGuide(browser);
    await page.getByLabel('选择助手').selectOption('qwen');
    await page.getByLabel('操作系统').selectOption('macOS');
    await page.evaluate(() => { navigator.clipboard.writeText = async text => { window.copy = text; }; });
    const send = page.getByRole('button',{name:'复制给 AI',exact:true});
    assert.ok(await send.isVisible(), 'Teachers should see a direct copy action');
    assert.ok(!await page.isVisible('#agent-config'));
    await send.click();
    const task = await page.evaluate(() => window.copy);
    assert.match(task,/^请.*配置.*验证.*MCP/);
    for (const term of ['Qwen Go','macOS','DEMO','https://kg.test:8443/mcp','Streamable HTTP',
      'Bearer','已有','密钥栏','不要在聊天','证书','只读','search_nodes','午睡','节点 ID','下一步']) {
      assert.ok(task.includes(term),term);
    }
    assert.doesNotMatch(task,/Authorization:|<从安全存储读取>|kg_/);
    assert.match(await page.innerText('#agent-guide'),/已复制.*粘贴.*发送/);
    await page.getByText('预览指令').click();
    assert.equal(await page.textContent('#agent-task'),task);
    assert.deepEqual(requests,['GET']);
  } finally { await browser.close(); }
});

test('AI guide exposes only the task for manual copying when the clipboard is blocked', async () => {
  const browser = await chromium.launch();
  try {
    const {page} = await openGuide(browser);
    await page.evaluate(() => {
      navigator.clipboard.writeText = async () => { throw new Error('denied'); };
    });
    await page.getByRole('button',{name:'复制给 AI'}).click();
    assert.match(await page.innerText('#agent-feedback'),/复制失败.*不要.*粘贴.*手动复制/);
    assert.ok(await page.isVisible('#agent-task'));
    assert.match(await page.textContent('#agent-task'),/^请帮我配置/);
    assert.ok(!await page.isVisible('#agent-config'));
  } finally { await browser.close(); }
});

test('AI guide never includes a token or client data in the task and clears unsafe paste advice', async () => {
  const browser = await chromium.launch();
  try {
    const {page} = await openGuide(browser,'T01');
    const secret = 'kg_'+'z'.repeat(43);
    await page.route('**/api/agent-clients', route => route.fulfill({status:201,json:{token:secret}}));
    await page.evaluate(() => { navigator.clipboard.writeText = async text => { window.copy = text; }; });
    const copyTask = page.getByRole('button',{name:'复制给 AI'});
    await page.getByLabel('客户端名称').fill('私人电脑');
    await copyTask.click();
    await page.getByText('创建令牌').click();
    await page.getByText(secret,{exact:true}).waitFor();
    assert.equal(await page.textContent('#agent-feedback'),'');
    await copyTask.click();
    const task = await page.evaluate(() => window.copy);
    assert.match(task,/正式库/);
    assert.match(task,/https:\/\/kg.test:8443\/mcp-live\n/);
    assert.doesNotMatch(task,/T01|私人电脑|kg_|DEMO/);
    await page.getByRole('button',{name:'复制令牌'}).click();
    assert.equal(await page.evaluate(() => window.copy),secret);
    assert.equal(await page.textContent('#agent-feedback'),'');
    assert.match(await page.innerText('#mcp-status'),/不要.*聊天/);
  } finally { await browser.close(); }
});

test('AI guide ignores a delayed task copy result after the teacher switches clients', async () => {
  const browser = await chromium.launch();
  try {
    const {page} = await openGuide(browser);
    await page.evaluate(() => {
      navigator.clipboard.writeText = () => new Promise(resolve => { window.finishCopy = resolve; });
    });
    await page.getByRole('button',{name:'复制给 AI'}).click();
    await page.getByLabel('选择助手').selectOption('workbuddy');
    await page.evaluate(() => window.finishCopy());
    assert.equal(await page.textContent('#agent-feedback'),'');
  } finally { await browser.close(); }
});

test('AI guide tailors the task to each client and OS without carrying over a prior choice', async () => {
  const browser = await chromium.launch();
  try {
    const {page,requests} = await openGuide(browser);
    await page.evaluate(() => { navigator.clipboard.writeText = async text => { window.copy = text; }; });
    for (const [agent,name,hint] of [
      ['qwen','Qwen Go','自定义工具'],['deepseek','DeepSeek Harness','运行框架'],
      ['workbuddy','腾讯 WorkBuddy','stdio'],['custom','教育局自研 Agent','服务端'],
      ['codex','Codex','--bearer-token-env-var']
    ]) {
      await page.getByLabel('选择助手').selectOption(agent);
      for (const os of ['Windows','macOS']) {
        await page.getByLabel('操作系统').selectOption(os);
        await page.getByRole('button',{name:'复制给 AI'}).click();
        const task = await page.evaluate(() => window.copy);
        assert.ok(task.includes(name) && task.includes(hint),name);
        assert.ok(task.includes(os));
        assert.ok(task.includes(os==='Windows'?'Windows 凭据管理器':'macOS 钥匙串'));
        assert.ok(!task.includes(os==='Windows'?'macOS':'Windows'));
        if (agent!=='qwen') assert.ok(!task.includes('Qwen Go'));
        assert.match(task,/实际调用只读工具 search_nodes/);
        assert.ok(await page.locator('#mcp-dialog').evaluate(el => el.scrollWidth <= el.clientWidth));
      }
    }
    assert.deepEqual(requests,['GET']);
  } finally { await browser.close(); }
});

test('knowledge health is a separate read-only admin action with per-case guidance on mobile', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:375,height:760}});
    page.setDefaultTimeout(2500);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    let account = 'T01';
    const calls = [];
    const nodes = ['a','b'].map(id => ({id,label:'Case',name:'示例 '+id,status:'internal',links:[]}));
    await page.route('https://kg.test/', r => r.fulfill({contentType:'text/html',
      body:html.replace('<body>', '<body data-cloud="true" data-account="'+account+'" data-sharing="true">')}));
    await page.route('https://kg.test/api/graph', r => r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('https://kg.test/api/ai-sharing', r => {
      const req = r.request();
      if (req.method()==='GET') return r.fulfill({json:{manage:account!=='T01',nodes}});
      calls.push(req.postDataJSON());
      if (calls.length===1) return r.fulfill({status:403});
      return r.fulfill({json:{
        counts:{published:9,restricted:1,internal:3,shared:5,pending:2,ready:3},web_search:'unavailable',
        cases:[{id:'a',status:'internal',activities:2,missing:1,unshared:3},
               {id:'b',status:'ready',activities:0,missing:0,unshared:0}]
      }});
    });
    const check = page.getByRole('button',{name:'知识库健康检查'});
    for (account of ['T01','DEMO','OWNER']) {
      await page.goto('https://kg.test/');
      await page.click('#sharing-open');
      await page.locator('#sharing-list article').first().waitFor();
      if (account==='T01') {
        assert.ok(!await check.isVisible());
        continue;
      }
      assert.ok(await check.isVisible());
      await page.selectOption('#sharing-case','a');
      if (account==='DEMO') {
        assert.ok(await check.isDisabled());
        await page.fill('#sharing-key','invalid');
        await check.click();
        await page.getByText(/未获授权/).waitFor();
        assert.equal(await page.inputValue('#sharing-key'),'');
        await page.fill('#sharing-key','demo-test-key');
      }
      await check.click();
      const report = page.locator('#health-dialog');
      await report.getByText(/活动内容缺失/).waitFor();
      for (const s of ['已发布 9','受限 1','仅园内 3','已授权 5','向量待处理 2','向量就绪 3',
        '关键词','活动内容缺失 1','关联未共享 3','重新授权']) assert.ok((await report.innerText()).includes(s),s);
      await report.getByRole('combobox').selectOption('b');
      assert.match(await report.innerText(),/尚未关联活动/);
      assert.ok(await report.evaluate(el => el.scrollWidth <= el.clientWidth));
      await page.keyboard.press('Escape');
      assert.equal(await page.inputValue('#sharing-key'),'');
      assert.ok(await page.isVisible('#sharing-dialog'));
      assert.ok(!(await page.content()).includes('demo-test-key'));
    }
    assert.deepEqual(calls,[{check:'health',key:'invalid'},{check:'health',key:'demo-test-key'},{check:'health'}]);
  } finally { await browser.close(); }
});

test('reviewing a supplement focuses the original case and separates mobile relationship decisions', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="OWNER" data-sharing="true" data-reviews="true">';
    const main = {label:'Case',id:'dye',props:{name:'扎染',purpose:'观察'}};
    const resource = {label:'Resource',id:'cloth',props:{name:'棉布'}};
    const edge = {type:'USES_RESOURCE',id:'link',from:'dye',to:'cloth'};
    const draft = {author:'T01',id:1,draft_id:'more',revision:1,graph:{nodes:[resource],edges:[edge]}};
    const posts = [];
    let published = false;
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>', flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:published?'2':'1',
      graph:{nodes:published?[main,resource]:[main],edges:published?[edge]:[]}}}));
    await page.route('**/api/reviews**',r=>{
      if (r.request().method()==='POST') published=true;
      return r.fulfill({json:{independent_links:true,reviewer:true,drafts:published?[]:[draft],more:false}});
    });
    await page.route('**/api/ai-sharing',r=>{
      if (r.request().method()==='POST') {
        posts.push(r.request().postDataJSON());
        return r.fulfill({json:{changed:1}});
      }
      return r.fulfill({json:{manage:true,nodes:[
        {label:'Case',id:'dye',name:'扎染',status:'ready',audience:'agent',links:[['USES_RESOURCE','cloth']]},
        {label:'Resource',id:'cloth',name:'棉布',status:posts.length?'keyword':'internal',
          audience:posts.length?'agent':'internal',revision:'v1',links:[]}],
        edges:[{id:'link',type:edge.type,src:'dye',dst:'cloth',revision:'v'+posts.length,
          status:['blocked','internal','shared','internal'][posts.length]}]}});
    });
    page.on('dialog',d=>d.accept());
    await page.goto('https://kg.test/');
    await page.click('#review-open');
    await page.waitForSelector('[data-decision=approve]');
    assert.match(await page.innerText('#review-dialog'),/新增资料 1 条.*新增关系 1 条.*单独授权/);
    await page.click('[data-decision=approve]');
    await page.click('#review-sharing');
    await page.waitForSelector('#sharing-list article');
    assert.equal(await page.inputValue('#sharing-case'),'dye');
    assert.deepEqual(posts,[]);
    await page.selectOption('#sharing-kind','edges');
    const list = page.locator('#sharing-list');
    assert.match(await list.innerText(),/扎染.*向量已就绪.*→.*棉布.*仅园内.*先共享/s);
    assert.equal(await list.locator('input').count(),0);
    await page.selectOption('#sharing-kind','nodes');
    async function submit() {
      await page.click('#sharing-all');
      await page.click('#sharing-apply');
      await page.waitForSelector('#sharing-list article');
    }
    await submit();
    await page.selectOption('#sharing-kind','edges');
    await submit();
    assert.match(await list.innerText(),/已共享/);
    await page.selectOption('#sharing-mode','internal');
    await submit();
    assert.deepEqual(posts,[
      {audience:'agent',nodes:[{id:'cloth',revision:'v1'}]},
      {audience:'agent',edges:[{id:'link',revision:'v1'}]},
      {audience:'internal',edges:[{id:'link',revision:'v2'}]}]);
    assert.ok(await page.locator('#sharing-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
  } finally { await browser.close(); }
});

test('resource supplement prompt checks identity and asks before submitting', async () => {
  const browser = await chromium.launch();
  try {
    for (const account of ['T01','DEMO']) {
      const {page,requests} = await openGuide(browser,account);
      await page.evaluate(()=>{navigator.clipboard.writeText=async t=>{window.copy=t;};});
      await page.click('#agent-supplement-copy');
      const task = await page.evaluate(()=>window.copy);
      assert.match(task,account==='T01'?/正式库.*\/mcp-live/:/DEMO 演示库.*\/mcp。/);
      assert.match(task,/check_connection.*原账号.*get_node.*search_nodes.*Case.*停止.*不要新建.*related_nodes.*USES_RESOURCE.*validate_draft.*明确确认.*save_draft/s);
      assert.doesNotMatch(task,/kg_|Bearer|T01/);
      await page.evaluate(()=>{navigator.clipboard.writeText=async ()=>{throw new Error('denied');};});
      await page.click('#agent-supplement-copy');
      assert.ok(await page.isVisible('#agent-supplement'));
      assert.equal(await page.textContent('#agent-supplement'),task);
      assert.deepEqual(requests,['GET']);
    }
  } finally { await browser.close(); }
});

test('sharing diagnostics guide a teacher to the field and recheck after a successful save', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="T01" data-sharing="true">';
    const graph = {nodes:[{id:'act',label:'Activity',props:{name:'观察',content:'李老师'}}],edges:[]};
    let saved = false;
    const requests = [];
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>{
      if (r.request().method()==='PUT') {
        assert.equal(r.request().postDataJSON().graph.nodes[0].props.content,'分组观察');
        saved=true;
      }
      return r.fulfill({json:{version:saved?'v2':'v1',graph}});
    });
    await page.route('**/api/ai-sharing',r=>{
      requests.push(r.request().method());
      return r.fulfill({json:{manage:false,edges:[],nodes:[
        {id:'act',name:'观察',label:'Activity',links:[],audience:'internal',status:saved?'internal':'restricted',
          checks:saved?[]:[{code:'person',field:'content'}],fields:saved?{content:'分组观察'}:null},
        {id:'blocked',name:'排除项',label:'Activity',links:[],status:'withheld',checks:[{code:'withheld',field:'node'}]}]}});
    });
    await page.goto('https://kg.test/');
    await page.waitForFunction(()=>graph.nodes[0]?.id==='act');
    await page.click('#sharing-open');
    const list=page.locator('#sharing-list');
    await list.locator('article').first().waitFor();
    assert.match(await list.innerText(),/活动内容.*疑似.*称呼/);
    assert.doesNotMatch(await list.innerText(),/李老师/);
    assert.equal(await list.getByText('前往修改').count(),1);
    await list.getByText('重新检查').click();
    await list.getByText('前往修改').click();
    assert.equal(await page.evaluate(()=>document.activeElement.id),'f_content');
    await page.fill('#f_content','分组观察');
    await page.getByText('保存并复查',{exact:true}).click();
    await list.getByText('仅园内',{exact:true}).waitFor();
    assert.deepEqual(requests,['GET','GET','GET']);
    assert.ok(await page.isHidden('#sharing-actions'));
    assert.ok(await page.locator('#sharing-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
  } finally { await browser.close(); }
});

test('anonymous role sharing requires separate review and DEMO management key', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="DEMO" data-sharing="true">';
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    const posts = [], prompts = [];
    page.on('dialog',async d=>{prompts.push(d.message());await d.accept();});
    await page.route('**/api/ai-sharing',r=>{
      if (r.request().method()==='POST') {
        posts.push(r.request().postDataJSON());
        return r.fulfill({json:{changed:1}});
      }
      return r.fulfill({json:{manage:true,edges:[],nodes:[
        {id:'rs-guide',label:'Resource',name:'李老师',links:[],revision:'v1',status:posts.length?'keyword':'restricted',
          audience:posts.length?'agent':'internal',checks:posts.length?[]:[{code:'human',field:'node'}],
          role_options:posts.length?[]:['讲解员','领域专家'],shared_role:posts.length?'讲解员':null}]}});
    });
    await page.goto('https://kg.test/');
    await page.click('#sharing-open');
    const list = page.locator('#sharing-list');
    await list.locator('article').waitFor();
    assert.equal(await list.locator('input').count(),0);
    assert.match(await list.innerText(),/匿名岗位/);
    assert.match(await list.innerText(),/独立管理码/);
    const button = list.getByText('确认共享岗位',{exact:true});
    await list.getByLabel('匿名岗位').selectOption('讲解员');
    assert.ok(await button.isDisabled());
    await page.fill('#sharing-key','demo-test');
    await button.click();
    await list.getByText(/AI 可见岗位.*讲解员/).waitFor();
    assert.match(prompts[0],/rs-guide.*讲解员/s);
    assert.doesNotMatch(prompts[0],/李老师|demo-test/);
    assert.deepEqual(posts,[{audience:'role',nodes:[{id:'rs-guide',revision:'v1',role:'讲解员'}],key:'demo-test'}]);
    assert.equal(await page.inputValue('#sharing-key'),'');
    assert.ok(await page.locator('#sharing-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
  } finally { await browser.close(); }
});

test('privacy preview separates manual approval from optional advice on a phone', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(2500);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="DEMO" data-sharing="true">';
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    const posts = [], confirmations = [];
    let enabled=false;
    page.on('dialog',d=>{ confirmations.push(d.message()); return d.accept(); });
    await page.route('**/api/ai-sharing',r=>{
      const n = {id:'show',revision:'v1',name:'小小画展',label:'Activity',links:[],audience:'internal',
        status:'restricted',manual_review:true,fields:null,checks:[{code:'person',field:'content'}]};
      if (r.request().method()==='GET') return r.fulfill({json:{manage:true,model_enabled:enabled,edges:[],nodes:[n]}});
      const data=r.request().postDataJSON();
      posts.push(data);
      if (!data.check) return r.fulfill({json:{changed:1}});
      const assessed=data.check==='privacy';
      return r.fulfill({json:{...n,fields:{content:'每个小朋友 <b>画画</b>'},model_enabled:enabled,
        revision:assessed?'v3':'v1',hint:assessed?'context':null,
        model_revision:'rev-a',destination:'https://approved.test/v1 · sample'}});
    });
    await page.goto('https://kg.test/');
    await page.click('#sharing-open');
    const list=page.locator('#sharing-list'), modal=page.locator('#privacy-dialog');
    const review=list.getByText('逐条复核',{exact:true});
    await review.waitFor();
    assert.ok(await review.isDisabled());
    assert.equal(await list.locator('input').count(),0);
    assert.match(await list.innerText(),/待人工复核/);
    await page.fill('#sharing-key','test');
    await review.click();
    await modal.locator("#privacy-grant:enabled").waitFor();
    assert.match(await modal.innerText(),/每个小朋友 <b>画画<\/b>/);
    assert.ok(await modal.locator('#privacy-assess').isHidden());
    await modal.getByText('关闭',{exact:true}).click();
    assert.equal(await page.inputValue('#sharing-key'),'');
    enabled=true;
    await page.click('#sharing-refresh');
    await review.waitFor();
    await page.fill('#sharing-key','test');
    await review.click();
    await modal.locator('#privacy-assess').click();
    await modal.getByText(/上下文/).first().waitFor();
    assert.ok(await modal.evaluate(el=>el.scrollWidth<=el.clientWidth));
    await modal.getByText('已核实脱敏，授权此条',{exact:true}).click();
    await page.waitForSelector('#sharing-status:has-text("已授权")');
    assert.deepEqual(posts.map(p=>p.check || p.audience),['preview','preview','privacy','reviewed']);
    assert.equal(posts[2].model_revision,'rev-a');
    assert.match(confirmations[0],/approved\.test/);
    assert.deepEqual(posts.at(-1),{audience:'reviewed',key:'test',nodes:[{id:'show',revision:'v3'}]});
    assert.equal(await page.inputValue('#sharing-key'),'');
  } finally { await browser.close(); }
});

test('model settings on mobile keep keys transient and require a separate review decision', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="DEMO" data-models="verify" data-sharing="true">';
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('**/api/ai-sharing',r=>r.fulfill({json:{manage:true,edges:[],nodes:[]}}));
    const state={revision:'v1',endpoints:['https://review.test/v1','https://new.test/v1'],models:[],
      review:{enabled:false,model_id:'',policy:'standard'}};
    const requests=[],prompts=[];
    page.on('dialog',async d=>{prompts.push(d.message());await d.accept();});
    await page.route('**/api/model-settings',r=>{
      const body=r.request().postDataJSON();
      requests.push(body);
      if(body.key!=='dummy-code') return r.fulfill({status:403});
      if(body.action==='test') return r.fulfill({json:{ok:true}});
      if(body.action==='save'){
        const {model,base_url,provider}=body.profile;
        state.models=[{model,base_url,provider,id:'one'}];state.revision='v2';
      }
      if(body.action==='review') {
        state.review=body.review; state.revision='v3';
      }
      return r.fulfill({json:state});
    });
    await page.goto('https://kg.test/');
    await page.click('#sharing-open');
    await page.locator('#sharing-key').waitFor();
    assert.ok(await page.isHidden('#models-open'));
    assert.ok(await page.isHidden('#models-unlock'));
    assert.equal(requests.length,0);
    await page.fill('#sharing-key','wrong');
    await page.click('#models-unlock');
    await page.locator('#sharing-status:has-text("未获授权")').waitFor();
    assert.doesNotMatch(await page.locator('body').innerText(), /系统设置|AI 模型配置|AI 审核设置/);
    assert.equal(requests.shift().key,'wrong');
    await page.fill('#sharing-key','dummy-code');
    await page.click('#models-unlock');
    await page.getByRole('heading',{name:'系统设置'}).waitFor();
    await page.fill('#models-provider','校内服务');
    await page.fill('#models-name','demo-model');
    await page.fill('#models-secret','demo-only-secret');
    await page.click('#models-test');
    await page.locator('#models-status:has-text("测试通过")').waitFor();
    await page.click('#models-save');
    await page.locator('#models-status:has-text("已保存")').waitFor();
    assert.equal(await page.inputValue('#models-secret'),'');
    assert.equal(state.review.enabled,false);
    await page.selectOption('#models-url',state.endpoints[1]);
    assert.ok(await page.isDisabled('#models-test'));
    await page.selectOption('#models-url',state.endpoints[0]);
    await page.click('#models-policy-tab');
    await page.selectOption('#models-selected','one');
    await page.selectOption('#models-policy','context');
    await page.check('#models-enabled');
    await page.click('#models-apply');
    await page.locator('#models-status:has-text("已启用")').waitFor();
    assert.deepEqual(state.review,{enabled:true,model_id:'one',policy:'context'});
    assert.ok(await page.locator('#models-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
    assert.deepEqual(requests.map(p=>p.action),['read','test','save','review']);
    assert.equal(requests[3].revision,'v2');
    assert.ok(requests.every(p=>p.key==='dummy-code'));
    assert.ok(prompts.some(p=>p.includes('https://review.test/v1')));
    assert.doesNotMatch(prompts.join(''),/demo-only-secret|dummy-code/);
    await page.click('#models-close');
    await page.locator('#models-dialog').waitFor({state:'hidden'});
    assert.equal(await page.inputValue('#sharing-key'),'');
    assert.ok(await page.isHidden('#models-unlock'));
    await page.waitForFunction(()=>document.getElementById('models-profiles').options.length===0);
    assert.equal(await page.isChecked('#models-enabled'),false);
    assert.equal(await page.inputValue('#models-policy'),'standard');
    assert.doesNotMatch(await page.locator('body').innerText(), /系统设置|AI 模型配置|AI 审核设置/);
    assert.equal(await page.inputValue('#models-secret'),'');
    assert.doesNotMatch(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage])),/demo-only-secret|dummy-code/);
  } finally { await browser.close(); }
});


test('owner sees settings without an approved service but cannot use a model', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="OWNER" data-models="true" data-sharing="true">';
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('**/api/model-settings',r=>r.fulfill({json:{revision:'v1',endpoints:[],models:[],
      review:{enabled:false,model_id:'',policy:'standard'}}}));
    await page.goto('https://kg.test/');
    await page.click('#models-open');
    await page.locator('#models-profile').waitFor();
    assert.match(await page.innerText('#models-dialog'),/暂无获准/);
    for (const id of ['secret','test','save']) assert.ok(await page.isDisabled('#models-'+id));
    await page.click('#models-policy-tab');
    assert.ok(await page.isDisabled('#models-enabled'));
    assert.ok(await page.isDisabled('#models-apply'));
    await page.click('#models-backup-tab');
    assert.match(await page.innerText('#models-backups'), /尚未启用/);
    assert.ok(await page.isDisabled('#models-create'));
    assert.ok(await page.isDisabled('#models-verify'));
    assert.ok(await page.isHidden('#models-unlock'));
  } finally { await browser.close(); }
});

test('human resource review shows the exact editable title and keeps it out of bulk approval', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="OWNER" data-sharing="true">';
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    const original = '园内水电工师傅（材料与结构咨询）', edited = '水电工（材料与结构咨询）';
    const posts = [], prompts = [];
    page.on('dialog',async d=>{prompts.push(d.message());await d.accept();});
    await page.route('**/api/ai-sharing',r=>{
      if (r.request().method()==='POST') {
        posts.push(r.request().postDataJSON());
        return r.fulfill(posts.length===1 ? {status:422} : {json:{changed:1}});
      }
      const shared = posts.length === 2;
      return r.fulfill({json:{manage:true,edges:[],nodes:[
        {id:'rs-worker',label:'Resource',name:original,links:[],revision:'v1',status:shared?'keyword':'restricted',
          audience:shared?'agent':'internal',checks:shared?[]:[{code:'human',field:'node'}],
          role_options:shared?[]:['工作人员'],shared_role:shared?edited:null}]}});
    });
    await page.goto('https://kg.test/');
    await page.click('#sharing-open');
    const list = page.locator('#sharing-list');
    await list.locator('article').waitFor();
    assert.match(await page.locator('#sharing-status').innerText(),/待审核岗位 1 条/);
    assert.match(await list.innerText(),/待审核岗位/);
    assert.doesNotMatch(await list.innerText(),/禁止共享|未通过共享检查/);
    const title = list.getByLabel('AI 可见名称');
    const button = list.getByText('确认共享岗位',{exact:true});
    assert.equal(await title.inputValue(),original);
    assert.equal(await list.locator('input[type=checkbox]').count(),0);
    await list.getByLabel('匿名岗位').selectOption('工作人员');
    assert.equal(await title.inputValue(),'工作人员');
    await title.fill('工'.repeat(81));
    assert.ok(await button.isDisabled());
    assert.match(await list.innerText(),/请缩短/);
    await title.fill('   ');
    assert.ok(await button.isDisabled());
    await title.fill('张老师');
    await button.click();
    await list.getByText(/请修改共享名称/).waitFor();
    assert.equal(await title.inputValue(),'张老师');
    await title.fill(edited);
    await button.click();
    await list.getByText(/AI 可见岗位.*材料与结构咨询/).waitFor();
    assert.match(prompts[1],/rs-worker.*水电工（材料与结构咨询）/s);
    assert.ok(!prompts[1].includes(original));
    assert.deepEqual(posts[1],{audience:'role_text',nodes:[{id:'rs-worker',revision:'v1',role:edited}]});
    assert.ok(await page.locator('#sharing-dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
  } finally { await browser.close(); }
});

test('role warnings identify symbols, protect contact details and require a fresh decision', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="DEMO" data-sharing="true">';
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    const posts = [], prompts = [], reasons = ['symbol:5','person','email','person'];
    page.on('dialog',async d=>{prompts.push(d.message());await d.accept();});
    await page.route('**/api/ai-sharing',r=>{
      if (r.request().method()==='POST') {
        posts.push(r.request().postDataJSON());
        const reason = reasons.shift();
        return r.fulfill(reason ? {status:422,json:{reason}} : {json:{changed:1}});
      }
      return r.fulfill({json:{manage:true,edges:[],nodes:[{id:'rs-guide',label:'Resource',
        name:'讲解员…★',links:[],revision:'v1',status:'restricted',audience:'internal',
        checks:[{code:'human',field:'node'}],role_options:['讲解员']}] }});
    });
    await page.goto('https://kg.test/');
    await page.click('#sharing-open');
    const list = page.locator('#sharing-list'), title = list.getByLabel('AI 可见名称');
    const send = async () => {
      await page.fill('#sharing-key','demo-test');
      await list.locator('[data-role]').click();
    };
    await send();
    await list.getByText(/第 5 个字符/).waitFor();
    assert.equal(await title.evaluate(t=>t.value.slice(t.selectionStart,t.selectionEnd)),'★');
    const confirm = list.getByText('已核对，确认共享',{exact:true});
    await title.fill('带班老师');
    await send();
    await confirm.waitFor();
    assert.ok(await confirm.isDisabled());
    assert.equal(posts.length,2);
    await title.fill('助教＠example.org');
    assert.ok(await confirm.isHidden());
    await send();
    await list.getByText(/邮箱/).waitFor();
    assert.ok(await confirm.isHidden());
    assert.equal(posts[2].audience,'role_text');
    await title.fill('带班老师');
    await send();
    await confirm.waitFor();
    await send();
    await page.waitForSelector('#sharing-status:has-text("已授权")');
    assert.equal(posts[4].audience,'role_reviewed');
    assert.equal(posts[4].nodes[0].role,'带班老师');
    assert.match(prompts[4],/称呼/);
  } finally { await browser.close(); }
});

test('development philosophies survive editing, reload and JSON round-trip', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    const types = {DevelopmentNeed:'儿童发展需要', DevelopmentGoal:'儿童发展目标', KeyExperience:'关键经验', EducationVision:'园本育人愿景'};
    const names = ['核心价值','教育观/儿童观','实践准则','课程观', ...Object.values(types)];
    const choices = page.locator('#f__subtype option:not([value=""])');
    const ids = [];
    for (const [key, name] of Object.entries(types)) {
      await page.click('#btn-add-node');
      await page.selectOption('#f__label', 'Philosophy');
      assert.deepEqual((await choices.allTextContents()).map(s => s.split(' · ')[0]), names);
      await page.selectOption('#f__subtype', key);
      await page.fill('#f_name', name);
      await page.fill('#f_statement', '交换观察记录');
      await page.click('#m-save');
      assert.ok((await page.innerText('#detail .subtype')).includes(name));
      ids.push(await page.evaluate(() => selectedId));
      await page.click('#btn-edit');
      assert.equal(await page.inputValue('#f__subtype'), key);
      await page.fill('#f_statement', '对照观察记录');
      await page.click('#m-save');
    }
    await page.evaluate(() => select('cs-nap'));
    await page.click('[data-add-rel="ALIGNS_WITH"]');
    await page.selectOption('#e_other', ids[2]);
    await page.click('#m-save');
    await page.reload();
    const [download] = await Promise.all([page.waitForEvent('download'), page.click('#btn-export')]);
    const json = await readFile(await download.path(), 'utf8');
    await page.evaluate(text => importGraph(text), json);
    await page.click('#imp-replace');
    const nodes = await page.evaluate(ids => ids.map(nodeById), ids);
    assert.deepEqual(nodes.map(n => n.subtype), Object.keys(types));
    assert.ok(nodes.every(n => n.props.statement === '对照观察记录'));
    assert.deepEqual(await page.evaluate(() => graph.edges), JSON.parse(json).edges);
    await page.evaluate(() => select('cs-nap'));
    await page.click(`#detail [data-goto="${ids[2]}"]`);
    assert.equal(await page.innerText('#detail h2'), '关键经验');
  } finally {
    await browser.close();
  }
});

test('import rejects unknown philosophy subtypes before replacing the graph', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(URL_);
    await assert.rejects(page.evaluate(() => importGraph(JSON.stringify({
      nodes:[{...nodeById('ph-rhythm'), subtype:'DevelopmentGola'}], edges:[]
    }))), /办园理念子类型/);
  } finally {
    await browser.close();
  }
});

test('graph history previews changes and conflicts before undo on mobile', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:390,height:844}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const calls = [];
    const v = {id:104, actor:'T03', author:'T01', draft_id:'visit', revision:1, source:'publication',
      recorded:'2026-11-01T02:30:00Z', counts:{nodes:{added:1,modified:0,deleted:0},edges:{added:0,modified:0,deleted:0}}};
    let conflict = true;
    await page.route('https://kg.test/', r => r.fulfill({contentType:'text/html',
      body:html.replace('<body>', '<body data-cloud="true" data-account="OWNER" data-history="true">')}));
    await page.route('**/api/graph', r => r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('**/api/history', r => {
      const req = r.request().postDataJSON();
      calls.push(req);
      const plan = {changes:{nodes:{bird:[null,{label:'Case',props:{name:'<img src=x>观察鸟'}}]},edges:{}},
        totals:{nodes:[11,10],edges:[0,0]},sharing:{nodes:['bird'],edges:[]},conflicts:conflict?['关系 later 仍需节点 bird']:[],token:conflict?null:'proof'};
      const list = {versions:[v],started:v.recorded,admin:true,reviewer:true,latest:104};
      return r.fulfill({json:req.action==='list'?list:req.action==='preview'?plan:{id:106}});
    });
    await page.goto('https://kg.test/');
    await page.click('#history-open');
    const dialog = page.locator('#history-dialog');
    await dialog.getByText('撤销本次变更').click();
    await dialog.getByText(/later/).waitFor();
    assert.equal(await dialog.locator('img').count(),0);
    assert.equal(await dialog.getByText('确认撤销').count(),0);
    assert.ok(await dialog.evaluate(el=>el.scrollWidth <= el.clientWidth));
    await dialog.getByText('返回列表').click();
    conflict = false;
    await dialog.getByText('撤销本次变更').click();
    await dialog.locator('summary').filter({hasText:'观察鸟'}).waitFor();
    assert.deepEqual(calls.map(c=>c.action),['list','preview','list','preview']);
    page.once('dialog', d=>d.accept());
    await dialog.getByText('确认撤销').click();
    await dialog.getByText(/已生成 V106/).waitFor();
    assert.deepEqual(calls.find(c=>c.action==='undo'),{action:'undo',id:104,token:'proof'});
  } finally { await browser.close(); }
});

test('graph history separates forward changes from restoring the whole graph', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:390,height:844}});
    page.setDefaultTimeout(3000);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const calls = [];
    const v = {id:7,actor:'OWNER',author:'OWNER',source:'import',recorded:'2026-11-01T02:30:00Z',
      counts:{nodes:{added:1,modified:0,deleted:0}, edges:{added:0,modified:0,deleted:0}}};
    const changes = {nodes:{one:[null,{label:'Resource',props:{name:'<img src=x>纸'}}]},edges:{}};
    const list = {versions:[{...v,id:8},v],latest:8,admin:true,reviewer:true,started:v.recorded};
    await page.route('https://kg.test/', r => r.fulfill({contentType:'text/html',
      body:html.replace('<body>','<body data-cloud="true" data-account="OWNER" data-history="true">')}));
    await page.route('**/api/graph', r => r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('**/api/history', r => {
      const req = r.request().postDataJSON();
      calls.push(req);
      const plan = {latest:8,later:1,changes,remove_all:true,totals:{nodes:[1,0],edges:[0,0]},
        conflicts:[],token:'restore-proof',sharing:{nodes:[],edges:[]}};
      return r.fulfill({json:({list,detail:{changes},preview_restore:plan,restore:{id:9}})[req.action]});
    });
    await page.goto('https://kg.test/');
    await page.click('#history-open');
    const dialog = page.locator('#history-dialog');
    await dialog.getByText('当前版本').waitFor();
    assert.equal(await dialog.getByText('恢复到此版本').count(),1);
    await dialog.getByText('查看变更').first().click();
    await dialog.locator('summary').filter({hasText:'新增节点'}).waitFor();
    assert.doesNotMatch(await dialog.innerText(), /删除节点|确认撤销|确认恢复/);
    assert.equal(await dialog.locator('img').count(),0);
    await dialog.getByText('返回列表').click();
    await dialog.getByText('恢复到此版本').click();
    await dialog.getByText(/将移除全部/).waitFor();
    assert.match(await dialog.innerText(),/1 → 0/);
    assert.match(await dialog.innerText(),/删除 1 · 还原 0 · 恢复 0/);
    assert.ok(await dialog.evaluate(el=>el.scrollWidth <= el.clientWidth));
    const apply = dialog.getByRole('button',{name:'确认恢复'});
    assert.ok(await apply.isDisabled());
    await dialog.getByRole('checkbox').check();
    page.once('dialog', d=>d.dismiss());
    await apply.click();
    assert.deepEqual(calls.map(c=>c.action),['list','detail','list','preview_restore']);
    page.once('dialog', d=>d.accept());
    await apply.click();
    await dialog.getByText(/已生成 V9/).waitFor();
    assert.deepEqual(calls.find(c=>c.action==='restore'),
      {action:'restore',id:7,token:'restore-proof',confirm_remove_all:true});
  } finally { await browser.close(); }
});

test('backup settings on mobile show a migration preview, integrity and a separate drill', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(2500);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags = '<body data-cloud="true" data-account="OWNER" data-backups="true">';
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    let latest=null, failed=null;
    const calls=[], id='a'.repeat(32);
    await page.route('**/api/backups',r=>{
      const data=r.request().postDataJSON();
      calls.push(data);
      const running = data.action==='create'?'create':null;
      if (running) latest={id,captured:'2027-01-01T03:00:00Z',verified:1798772400,nodes:244,edges:322,
        versions:8,drafts:12,model_key:true,references:6,rebuild:true,compatible:true};
      if (data.action==='verify') { failed='verify'; latest.verified=null; }
      return r.fulfill({json:{scope:'live',latest,failed,running,drill:null}});
    });
    await page.goto('https://kg.test/');
    await page.click('#models-open');
    const panel=page.locator('#models-backups');
    await panel.getByText(/暂无备份/).waitFor();
    assert.ok(await page.isHidden('#models-profile-tab'));
    assert.ok(await page.isDisabled('#models-verify'));
    page.once('dialog',d=>d.dismiss());
    await page.click('#models-create');
    assert.deepEqual(calls,[{action:'status'}]);
    page.once('dialog',d=>d.accept());
    await page.click('#models-create');
    await panel.getByText(/244/).waitFor();
    await page.locator('#models-verify:enabled').waitFor({timeout:5000});
    assert.deepEqual(calls,[{action:'status'},{action:'create'},{action:'status'}]);
    await panel.getByText('迁移影响预览').click();
    for(const word of ['322','6','主密钥','重新授权','重建','暂无恢复演练']) assert.ok((await panel.innerText()).includes(word));
    assert.ok(await panel.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
    await page.click('#models-verify');
    await panel.getByText(/校验失败/).waitFor();
    assert.doesNotMatch(await panel.innerText(),/文件校验通过/);
    assert.deepEqual(calls.at(-1),{action:'verify',id});
    await page.click('#models-close');
    await page.waitForFunction(()=>!document.querySelector('#models-backups').textContent.includes('244'));
  } finally {await browser.close();}
});

test('DEMO backup tab shares manager verification, clears model secret and shows a drill receipt', async () => {
  const browser=await chromium.launch();
  try {
    const page=await browser.newPage();
    page.setDefaultTimeout(2500);
    const html=await readFile(join(ROOT,'builder/index.html'),'utf8');
    const flags='<body data-cloud="true" data-account="DEMO" data-sharing="true" data-models="verify" data-backups="verify">';
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',body:html.replace('<body>',flags)}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('**/api/ai-sharing',r=>r.fulfill({json:{manage:true,edges:[],nodes:[]}}));
    await page.route('**/api/model-settings',r=>r.fulfill({json:{revision:'v1',endpoints:['https://test.example'],models:[],
      review:{enabled:false,model_id:'',policy:'standard'}}}));
    const calls=[];
    await page.route('**/api/backups',r=>{
      calls.push(r.request().postDataJSON());
      return r.fulfill({json:{scope:'demo',running:null,failed:null,latest:null,
        drill:{id:'b'.repeat(32),completed:1798772400,seconds:26}}});
    });
    await page.goto('https://kg.test/');
    await page.click('#sharing-open');
    await page.fill('#sharing-key','dummy-code');
    await page.click('#models-unlock');
    await page.fill('#models-secret','sensitive');
    await page.click('#models-backup-tab');
    await page.locator('#models-backups').getByText(/26 秒/).waitFor();
    assert.deepEqual(calls,[{action:'status',key:'dummy-code'}]);
    assert.equal(await page.inputValue('#models-secret'),'');
    await page.click('#models-policy-tab');
    assert.ok(await page.isHidden('#models-backups'));
    assert.ok(await page.isVisible('#models-review'));
    await page.click('#models-close');
    await page.route('**/api/model-settings',r=>r.fulfill({status:503}));
    await page.fill('#sharing-key','dummy-code');
    await page.click('#models-unlock');
    await page.locator('#models-backups').getByText(/26 秒/).waitFor();
    assert.ok(await page.isHidden('#models-profile-tab'));
  } finally {await browser.close();}
});

test('pending drafts show lost endpoints and precise relation positions before publication', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:360,height:760}});
    page.setDefaultTimeout(2500);
    const html = await readFile(join(ROOT,'builder/index.html'),'utf8');
    const missing = Array.from({length:9},(_,i)=>'prior-'+(i+1));
    const nodes = [{id:'new',label:'Philosophy',props:{name:'新目标'}}];
    const edges = Array.from({length:30},(_,i)=>({id:'e'+i,type:'PART_OF',
      from:i===29?'prior-1':'new',to:missing[i%9]}));
    const draft = {id:20,draft_id:'new-goals',revision:1,author:'T01',graph:{nodes,edges}};
    const calls=[];
    let lost=true;
    await page.route('https://kg.test/',r=>r.fulfill({contentType:'text/html',
      body:html.replace('<body>','<body data-cloud="true" data-account="OWNER" data-reviews="true">')}));
    await page.route('**/api/graph',r=>r.fulfill({json:{version:'1',graph:{nodes:[],edges:[]}}}));
    await page.route('**/api/reviews**',r=>{
      if(r.request().method()==='POST'){
        calls.push(r.request().postDataJSON());
        lost=true;
        return r.fulfill({status:409,json:{error:'9 个关系端点不可用，暂未发布。'}});
      }
      return r.fulfill({json:{drafts:[draft],reviewer:true,more:false,missing_endpoints:lost?{20:missing}:{}}});
    });
    await page.goto('https://kg.test/');
    await page.click('#review-open');
    const dialog=page.locator('#review-dialog'), alert=dialog.locator('.endpoint-warning');
    await alert.waitFor();
    assert.match(await alert.innerText(),/9 个端点.*30 条关系/);
    assert.equal(await dialog.locator('[data-decision=approve]').count(),0);
    assert.equal(await dialog.locator('[data-decision=reject]').count(),1);
    await alert.locator('summary').click();
    const detail=await alert.innerText();
    for(const id of missing) assert.ok(detail.includes(id));
    assert.match(detail,/第 30 条.*起点.*prior-1.*终点.*prior-3/);
    assert.ok(await dialog.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
    assert.deepEqual(calls,[]);
    lost=false;
    await page.click('#review-refresh');
    page.on('dialog',d=>d.accept());
    await dialog.locator('[data-decision=approve]').click();
    await alert.waitFor();
    const status=await page.innerText('#review-status');
    assert.match(status,/暂未发布/);
    assert.doesNotMatch(status,/关联方向/);
    assert.deepEqual(calls,[{action:'approve',id:20,revision:1}]);
  } finally {await browser.close();}
});

test('curriculum links use subtype and direction, preserve old hierarchies and round-trip', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    await page.goto(URL_);
    const data = {
      nodes:['DevelopmentGoal','DevelopmentNeed','KeyExperience','EducationVision'].map(subtype =>
        ({id:subtype, label:'Philosophy', subtype, props:{name:subtype,statement:'分工'}})),
      edges:[{id:'old',type:'PART_OF',from:'DevelopmentGoal',to:'DevelopmentNeed'}]
    };
    await page.evaluate(data => importGraph(JSON.stringify(data)), data);
    await page.click('#imp-replace');
    const selectNode = id => page.evaluate(id => select(id), id);
    await selectNode('DevelopmentGoal');
    assert.match(await page.innerText('#detail'), /建议.*回应需要/);
    const marks = await page.evaluate(() => {
      const text = [], fill = ctx.fillText;
      ctx.fillText = s => text.push(s);
      try { draw(); } finally { ctx.fillText = fill; }
      return text;
    });
    for (const mark of ['目标','需要','愿景','经验']) assert.ok(marks.includes(mark),mark);
    await page.click('#btn-edit');
    await page.check('#f_domain input[value="社会"]');
    await page.check('#f_domain input[value="语言"]');
    await page.click('#m-save');
    for (const [type, target] of [['RESPONDS_TO:out','DevelopmentNeed'],['SUPPORTS_GOAL:in','KeyExperience'],
                                  ['FULFILLS_VISION:out','EducationVision']]) {
      await page.click('[data-add-rel=""]');
      assert.equal(await page.locator('#e_type option[value="RESPONDS_TO:in"]').count(),0);
      await page.selectOption('#e_type', type);
      assert.deepEqual(await page.locator('#e_other option').evaluateAll(os=>os.map(o=>o.value)),['NEW:Philosophy',target]);
      await page.selectOption('#e_other', target);
      await page.click('#m-save');
    }
    await page.reload();
    await selectNode('DevelopmentNeed');
    assert.match(await page.innerText('#detail'), /由这些目标回应/);
    await page.click('#btn-edit');
    assert.equal(await page.isVisible('#f_domain'),false);
    await page.selectOption('#f__subtype','CoreValue');
    await page.click('#m-save');
    assert.match(await page.innerText('#form-err'),/回应需要/);
    await page.click('#m-cancel');
    await page.selectOption('#goal-domain','社会');
    assert.deepEqual(await page.evaluate(()=>visible().nodes.map(n=>n.id)),['DevelopmentGoal']);
    await page.selectOption('#goal-domain','');
    const [download] = await Promise.all([page.waitForEvent('download'),page.click('#btn-export')]);
    const saved = JSON.parse(await readFile(await download.path(),'utf8'));
    assert.deepEqual(saved.nodes[0].props.domain,['语言','社会']);
    assert.equal(saved.edges.length,4);
    assert.equal(saved.edges[2].from,'KeyExperience');
    await page.evaluate(data=>importGraph(JSON.stringify(data)),saved);
    await page.click('#imp-replace');
    const bad = structuredClone(saved);
    bad.edges[1].to='KeyExperience';
    await assert.rejects(page.evaluate(data=>importGraph(JSON.stringify(data)),bad),/回应需要/);
    bad.edges[1].type='FUTURE_RELATION';
    await assert.rejects(page.evaluate(data=>importGraph(JSON.stringify(data)),bad),/未知/);
    const replaceNeed = {...saved.nodes[1],subtype:'CoreValue'};
    await page.evaluate(n=>importGraph(JSON.stringify({nodes:[n],edges:[]})),replaceNeed);
    await page.click('#imp-merge');
    assert.match(await page.innerText('#modal'),/回应需要/);
    assert.deepEqual(await page.evaluate(()=>graph),saved);
  } finally { await browser.close(); }
});

test('curriculum relation edits preserve the ID and narrow screens can filter goals', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:920,height:770}});
    page.setDefaultTimeout(2500);
    await page.goto(URL_);
    await page.evaluate(()=>importGraph(JSON.stringify({
      nodes:['DevelopmentGoal','DevelopmentNeed'].map(subtype=>({
        id:subtype,label:'Philosophy',subtype,props:{name:subtype,statement:'示例'}
      })),
      edges:[{id:'legacy',type:'PART_OF',from:'DevelopmentGoal',to:'DevelopmentNeed'}]
    })));
    await page.click('#imp-replace');
    await page.evaluate(()=>select('DevelopmentGoal'));
    assert.ok(await page.isVisible('#goal-domain'));
    await page.click('[data-edit-edge="legacy"]');
    await page.selectOption('#e_type','RESPONDS_TO:out');
    await page.click('#m-save');
    assert.deepEqual(await page.evaluate(()=>graph.edges),[
      {id:'legacy',type:'RESPONDS_TO',from:'DevelopmentGoal',to:'DevelopmentNeed',props:{}}
    ]);
    await page.click('[data-add-rel=""]');
    await page.selectOption('#e_type','SUPPORTS_GOAL:in');
    await page.selectOption('#e_other','NEW:Philosophy');
    await page.click('#m-save');
    assert.equal(await page.inputValue('#f__subtype'),'KeyExperience');
    assert.equal(await page.isDisabled('#f__subtype'),true);
    await page.fill('#f_name','对照方案');
    await page.fill('#f_statement','比较不同方案');
    await page.click('#m-save');
    assert.equal(await page.evaluate(()=>graph.edges[1].to),'DevelopmentGoal');
  } finally { await browser.close(); }
});
