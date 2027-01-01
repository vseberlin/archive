'use strict';

// Use only generated images, invented readings, random keys and a fresh browser context.
const assert = require('node:assert/strict');
const {createHash, randomBytes} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const {render} = require('./passage_review.cjs');

const hash = text => createHash('sha256').update(text).digest('hex');
function fixture(url) {
    const text = 'Test 42: A & B\r\nÖl 💡 </script> $&';
    const rows = Array.from({length: 38}, (_, i) => ({
        binding: hash('demo' + i), group: 'directories', unit: 'demo', page: i + 1,
        file: 'demo.pdf', id: 'demo-' + i, span: [0, Array.from(text).length], text,
    }));
    return {
        rows, version: hash(JSON.stringify(rows)), secret: randomBytes(32).toString('base64'),
        scans: rows.map(({binding}, i) => ({
            binding, url, label: 'Demo ' + i, box: i < 22 ? [.1, .4, .9, .45] : null,
        })),
    };
}

test('reject misbound images, unsafe sources, duplicate rows and invalid geometry', () => {
    const input = fixture('data:image/jpeg;base64,/9gA/9k=');
    const key = randomBytes(16);
    for (const change of [
        d => d.scans.reverse(),
        d => { d.scans[0].url = 'https://example.invalid/'; },
        d => { d.rows[1] = d.rows[0]; },
        d => { d.scans[0].box = [0, 0, 1, 1.1]; },
        d => { d.rows[0].span[1]++; },
    ]) {
        const copy = structuredClone(input);
        change(copy);
        assert.throws(() => render(copy, key, 'desktop'));
    }
});

test('encrypted mobile import and separate desktop corrections survive reload', async () => {
    const {chromium} = require('playwright');
    const browser = await chromium.launch({
        channel: process.env.CHROME_CHANNEL || undefined, chromiumSandbox: true,
        args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'],
    });
    try {
        const context = await browser.newContext({serviceWorkers: 'block', acceptDownloads: true});
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', e => errors.push(e.name));
        page.setDefaultTimeout(7500);
        const image = await page.evaluate(() => {
            const canvas = document.createElement('canvas');
            canvas.width = 1200;
            canvas.height = 1600;
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = '#fff';
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.fillStyle = '#222';
            ctx.fillText('Demo', 150, 660);
            return canvas.toDataURL('image/jpeg');
        });
        const input = fixture(image);
        const key = randomBytes(16);
        const pages = new Map();
        for (const mode of ['mobile', 'desktop']) {
            const html = render(input, key, mode);
            assert(!html.includes(input.secret) && !html.includes(key.toString('hex')));
            assert(!html.includes('Test 42') && !html.includes(image));
            pages.set('https://review.invalid/' + mode, html);
        }
        await context.route('**/*', route => {
            const html = pages.get(route.request().url());
            if (html) return route.fulfill({contentType: 'text/html', body: html});
            errors.push('unexpected request');
            return route.abort();
        });
        const el = selector => page.locator(selector);
        async function unlock() {
            await el('#code').fill(key.toString('hex'));
            await el('#unlock button').click();
            await el('#work').waitFor();
            assert.equal(await el('#jump option').count(), 38);
        }
        const saved = () => page.waitForFunction(() =>
            document.getElementById('saved').textContent === 'Lokal gesichert');
        await page.goto('https://review.invalid/mobile');
        await unlock();
        await el('#note').fill('Mobile note');
        await saved();
        const mobile = await page.evaluate(() => Object.values(localStorage)[0]);
        assert(!mobile.includes('Mobile note'));
        await page.goto('https://review.invalid/desktop');
        await unlock();
        page.on('dialog', dialog => dialog.accept());
        const load = (name, buffer) => el('#file').setInputFiles({
            name, mimeType: 'application/octet-stream', buffer,
        });
        await load('mobile.iss', Buffer.from(mobile));
        await page.waitForFunction(() => document.getElementById('note').value === 'Mobile note');
        await saved();
        assert.equal(await el('#text').textContent(), input.rows[0].text);
        await el('#box').waitFor();
        await el('#overlay').click();
        assert(await el('#box').isHidden());
        const original = input.rows[0].text.replace(/\r\n/g, '\n');
        await el('#editor').fill('Changed');
        await el('#editor').fill(original);
        assert.equal(await el('#editState').textContent(), 'Original');
        await el('#editor').fill('Desktop correction');
        await el('#store').click();
        await saved();
        await page.reload();
        await unlock();
        assert.equal(await el('#editor').inputValue(), 'Desktop correction');
        assert.equal(await el('#text').textContent(), input.rows[0].text);
        await el('details.paper summary').click();
        const downloaded = page.waitForEvent('download');
        await el('#backup').click();
        const backup = readFileSync(await (await downloaded).path());
        assert(!backup.includes('Desktop correction'));
        await el('#restore').click();
        await saved();
        assert.equal(await el('#editor').inputValue(), original);
        await load('test.issdesktop', backup);
        await page.waitForFunction(() => document.getElementById('editor').value === 'Desktop correction');
        await saved();
        await load('bad.iss', Buffer.from('not a backup'));
        await el('#message').filter({hasText: 'ungültig'}).waitFor();
        assert.equal(await el('#editor').inputValue(), 'Desktop correction');
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
});
