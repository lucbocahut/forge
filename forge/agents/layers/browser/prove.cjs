#!/usr/local/bin/node
// Open a page, fill in a form, press the button and take a picture. No internet, no special rights.
const http = require('node:http'), fs = require('node:fs'), assert = require('node:assert');
const {chromium} = require('playwright-core');
process.env.HOME = '/work/home'; fs.mkdirSync('/work/home', {recursive: true});
const page = `<!doctype html><title>Proof</title><body style="background:#fff"><h1>Hello</h1><input id=n><button onclick="document.querySelector('h1').textContent='Hello '+n.value;document.body.style.background='#07c'">Go</button>`;
(async () => {
  assert.notEqual(process.getuid(), 0);
  const server = http.createServer((_, out) => out.end(page)).listen(0, '127.0.0.1');
  await new Promise(ready => server.once('listening', ready));
  const browser = await chromium.launch({executablePath: '/usr/bin/chromium'});
  try {
    const tab = await browser.newPage({viewport: {width: 390, height: 844}});
    await tab.goto(`http://127.0.0.1:${server.address().port}/`);
    const before = await tab.screenshot();
    await tab.fill('#n', 'Kit'); await tab.click('button');
    assert.equal(await tab.textContent('h1'), 'Hello Kit');
    const after = await tab.screenshot({path: '/work/proof.png'});
    assert.equal(after.readUInt32BE(16), 390); assert.equal(after.readUInt32BE(20), 844);
    assert.ok(!before.equals(after));
    console.log('proof-ok');
  } finally { await browser.close(); server.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
