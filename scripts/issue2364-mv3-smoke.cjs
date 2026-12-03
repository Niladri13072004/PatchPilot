'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const { chromium } = require(process.env.PATCHPILOT_PLAYWRIGHT);

async function main() {
  const root = process.argv[2];
  const stage = process.argv[3];
  let context;
  let fixture;
  try {
    const args = ['--disable-background-networking'];
    context = await chromium.launchPersistentContext(path.join(root, stage + '-profile'), {
      channel: 'chromium', headless: true, chromiumSandbox: true, args: stage === 'blank' ? args :
        [...args, '--disable-extensions-except=' + path.join(root, 'smoke-extension'),
          '--load-extension=' + path.join(root, 'smoke-extension')]
    });
    const page = context.pages()[0];
    if (stage === 'blank') {
      await page.goto('chrome://version/');
      const version = await page.locator('#version').innerText();
      const command = await page.locator('#command_line').innerText();
      assert.doesNotMatch(command, /--no-sandbox\b|--disable-seccomp-filter-sandbox\b|--disable-namespace-sandbox\b/);
      console.log('Chromium', version);
      await page.goto('chrome://sandbox/');
      const status = await page.locator('body').innerText();
      console.log(status);
      assert.match(status, /(?:PID namespaces|Namespace Sandbox)\s+Yes/i);
      assert.match(status, /Seccomp-BPF sandbox\s+Yes/i);
      return;
    }
    const worker = context.serviceWorkers()[0] || await context.waitForEvent('serviceworker', { timeout: 10000 });
    fixture = http.createServer((_, response) => {
      response.writeHead(200, { 'Content-Type': 'text/html' });
      response.end('<!doctype html><title>MV3 smoke</title>');
    });
    await new Promise((resolve, reject) => fixture.once('error', reject).listen(0, '127.0.0.1', resolve));
    await page.goto('http://127.0.0.1:' + fixture.address().port);
    const result = await page.waitForFunction(() => document.documentElement.dataset.smoke, null, { timeout: 10000 });
    const reply = JSON.parse(await result.jsonValue());
    assert.equal(reply.message, 'sandbox-smoke');
    assert.ok(Number.isInteger(reply.tab) && reply.tab >= 0);
    assert.equal(reply.frame, 0);
    assert.equal(reply.extensionId, new URL(worker.url()).hostname);
    console.log(JSON.stringify({ worker: worker.url(), reply }));
  } finally {
    await context?.close();
    if (fixture?.listening) {
      fixture.closeAllConnections();
      await new Promise(resolve => fixture.close(resolve));
    }
  }
}

async function prepare(root) {
  const dir = path.join(root, 'smoke-extension');
  await fs.mkdir(dir);
  await fs.writeFile(path.join(dir, 'manifest.json'), JSON.stringify({
    manifest_version: 3, name: 'PatchPilot isolated MV3 smoke', version: '1.0',
    background: { service_worker: 'worker.js' },
    content_scripts: [{ matches: ['http://127.0.0.1/*'], js: ['page.js'] }]
  }));
  await fs.writeFile(path.join(dir, 'worker.js'), `
    chrome.runtime.onMessage.addListener((request, sender, reply) => {
      reply({ message: request.message, tab: sender.tab.id, frame: sender.frameId, extensionId: chrome.runtime.id });
    });
  `);
  await fs.writeFile(path.join(dir, 'page.js'), `
    chrome.runtime.sendMessage({ message: 'sandbox-smoke' }).then(
      reply => { document.documentElement.dataset.smoke = JSON.stringify(reply); },
      error => { document.documentElement.dataset.smoke = JSON.stringify({ error: error.message }); }
    );
  `);
}

const [root, stage] = process.argv.slice(2);
(async () => {
  assert.ok(root && ['blank', 'mv3'].includes(stage));
  if (stage === 'mv3') await prepare(root);
  await main();
})().catch(error => { console.error(error); process.exitCode = 1; });
