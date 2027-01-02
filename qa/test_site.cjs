// Optional release QA: NODE_PATH must point at a local Playwright installation.
// Start a static server for site/ first, or pass the public Pages URL.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');
const url = process.argv[2] || 'http://127.0.0.1:4188/';
const published = url.startsWith('https://adarshj173.github.io/inkwisp/');

async function main() {
  const browser = await chromium.launch({channel: 'chromium', headless: true});
  fs.mkdirSync('target/site-qa', {recursive:true});
  const errors = [];
  const names = new Set();
  try {
    const ctx = await browser.newContext({viewport:{width:1440,height:900}, reducedMotion:'reduce'});
    const p = await ctx.newPage();
    p.setDefaultTimeout(10000);
    p.on('pageerror', e => errors.push(e.message));
    p.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    const shot = name => p.screenshot({path:'target/site-qa/' + name + '.jpg', quality:90});
    assert.equal((await p.goto(url)).status(),200);
    await p.evaluate(() => document.fonts.ready);
    const widths = [[1440,900],[1366,768],[1024,740],[768,960],[375,780],[320,660],[390,844]];
    for (const [width,height] of widths) {
      await p.setViewportSize({width,height});
      assert.equal(await p.evaluate(() => document.body.scrollWidth), width);
      assert(await p.locator('h1').evaluate(el => el.clientHeight <= 2.1 * parseFloat(getComputedStyle(el).lineHeight)));
      await shot('hero-' + width);
    }
    await p.click('#sample');
    await p.waitForFunction(() => document.querySelector('#words').textContent.includes('Concord'));
    await p.click('#sample');
    assert(await p.locator('#audio').evaluate(a => a.paused));
    await p.click('#sample');
    await p.waitForFunction(() => document.querySelector('#audio').ended);
    assert.equal(await p.locator('#words').textContent(), 'Concord returned to its place amidst the tents.');
    await shot('spoken');
    await p.click('header a[href="#preview"]');
    for (const view of ['models','voice-check','dictionary','preferences','dictation']) {
      const tab = p.locator('[data-view="' + view + '"]');
      await tab.click();
      await p.waitForSelector('[data-view="' + view + '"][aria-pressed=true]');
      assert((await p.locator('#screen img').getAttribute('src')).endsWith('/' + view + '.webp'));
      await p.locator('#screen img').evaluate(img => img.decode());
    }
    await p.click('#screen');
    assert(await p.locator('dialog').isVisible());
    await p.keyboard.press('Escape');
    assert(!await p.locator('dialog').isVisible());
    await p.click('.actions a');
    await shot('mobile-install');
    await p.setViewportSize({width:1440,height:900});
    await p.click('header a[href="#download"]');
    for (const arch of ['aarch64','x86_64']) {
      await p.click('[data-arch="' + arch + '"]');
      for (const choice of await p.locator('#packages button').all()) {
        await choice.click();
        const target = new URL(await p.locator('#file').getAttribute('href'));
        assert.equal(target.host, 'github.com');
        const file = target.pathname.split('/').pop();
        assert(file.includes(arch) || file.endsWith((arch === 'x86_64' ? 'amd64' : 'arm64') + '.deb'));
        assert((await p.locator('#command').textContent()).includes(file));
        if (fs.existsSync('dist/SHA256SUMS')) assert(fs.existsSync('dist/' + file),file);
        names.add(file);
      }
    }
    assert.equal(names.size,12);
    await p.locator('#packages button').first().click();
    await p.click('#copy-command');
    await p.waitForFunction(() => document.querySelector('#copied').textContent.length > 0);
    console.log('Copy:',await p.locator('#copied').textContent());
    for (const summary of await p.locator('summary').all()) {
      await summary.click();
      assert(await summary.evaluate(el => el.parentNode.open));
      await summary.click();
    }
    if (published) {
      const download = p.waitForEvent('download', {timeout:30000});
      await p.click('#file');
      const file = await download;
      assert(names.has(file.suggestedFilename()));
      await file.saveAs('target/site-qa/' + file.suggestedFilename());
      console.log('Browser download:',file.suggestedFilename());
    }
    await p.emulateMedia({reducedMotion:'no-preference'});
    await p.goto(url);
    await p.evaluate(() => document.fonts.ready);
    await p.evaluate(() => Promise.all(document.querySelector('h1').getAnimations().map(a => a.finished)));
    await shot('desktop');
    assert.deepEqual(errors,[]);
    console.log('Passed: 7 widths, audio and transcript, 5 windows, zoom, 12 files, copy, FAQs, no browser errors.');
  } finally { await browser.close(); }
}
main().catch(e => { console.error(e); process.exitCode = 1; });
