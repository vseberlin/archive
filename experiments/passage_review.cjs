'use strict';

// Local, offline experiment. Only accept the already reviewed, bound input set.
const assert = require('node:assert/strict');
const {createCipheriv, randomBytes} = require('node:crypto');
const {readFileSync, writeFileSync} = require('node:fs');
const {join} = require('node:path');

const groups = new Set(['directories', 'newspaper_ocr', 'reports_diaries', 'captions_catalogues']);
const hex = /^[a-f0-9]{64}$/;
const template = name => readFileSync(join(__dirname, 'templates', 'research_web',
    'passage_' + name + '.html'), 'utf8');

function validate({version, rows, scans, secret}) {
    assert.equal(typeof version, 'string');
    assert(hex.test(version));
    assert(Array.isArray(rows) && rows.length === 38);
    assert(Array.isArray(scans) && scans.length === rows.length);
    assert(typeof secret === 'string' && Buffer.from(secret, 'base64').length === 32
        && Buffer.from(secret, 'base64').toString('base64') === secret);
    const seen = new Set();
    for (const [i, row] of rows.entries()) {
        assert(groups.has(row.group) && hex.test(row.binding) && !seen.has(row.binding));
        seen.add(row.binding);
        for (const k of ['id', 'unit', 'file', 'text']) assert(typeof row[k] === 'string' && row[k].trim());
        assert(row.page === null || (Number.isSafeInteger(row.page) && row.page > 0));
        assert(Array.isArray(row.span) && row.span.length === 2 && row.span.every(Number.isSafeInteger));
        assert(row.span[0] >= 0 && row.span[1] - row.span[0] === Array.from(row.text).length);
        const scan = scans[i];
        assert(scan.binding === row.binding && typeof scan.label === 'string');
        assert(typeof scan.url === 'string' && scan.url.startsWith('data:image/jpeg;base64,'));
        const data = scan.url.slice('data:image/jpeg;base64,'.length);
        const jpeg = Buffer.from(data, 'base64');
        assert(jpeg.toString('base64') === data && jpeg.length > 4
            && jpeg.readUInt16BE() === 0xffd8 && jpeg.readUInt16BE(jpeg.length - 2) === 0xffd9);
        const b = scan.box;
        if (b !== null) {
            assert(Array.isArray(b) && b.length === 4 && b.every(n => Number.isFinite(n) && n >= 0 && n <= 1));
            assert(b[0] < b[2] && b[1] < b[3]);
        }
    }
}

function render(input, key, mode) {
    assert(mode === 'desktop' || mode === 'mobile');
    assert(Buffer.isBuffer(key) && key.length === 16);
    validate(input);
    // Whitelist the fields sent to each device. Never serialize the entire input.
    const rows = input.rows.map(({group, binding, unit, page, file, id, text, span}) =>
        ({group, binding, unit, page, file, id, text, span}));
    const payload = {version: input.version, secret: input.secret, rows};
    if (mode === 'desktop') {
        payload.scans = input.scans.map(({label, url, box, reason}) => ({label, url, box, reason}));
    }
    const wrapper = template('unlock');
    const policy = wrapper.match(/<meta http-equiv="Content-Security-Policy"[^>]+>/)[0];
    const page = template(mode).replace('<head>', '<head>' + policy);
    assert.equal(page.split('@@INPUT@@').length, 2);
    assert.equal(wrapper.split('@@SEALED@@').length, 2);
    const json = JSON.stringify(payload).replaceAll('<', '\\u003c');
    const nonce = randomBytes(12);
    const cipher = createCipheriv('aes-128-gcm', key, nonce);
    const body = cipher.update(page.replace('@@INPUT@@', () => json), 'utf8');
    const sealed = Buffer.concat([nonce, body, cipher.final(), cipher.getAuthTag()]);
    return wrapper.replace('@@SEALED@@', sealed.toString('base64'));
}

module.exports = {render};
if (require.main === module) {
    process.umask(0o077);
    try {
        const [mode, input, keyFile, output] = process.argv.slice(2);
        assert(process.argv.length === 6 && output);
        const key = readFileSync(keyFile, 'utf8').trim();
        assert(/^[a-f0-9]{32}$/i.test(key));
        const html = render(JSON.parse(readFileSync(input, 'utf8')), Buffer.from(key, 'hex'), mode);
        writeFileSync(output, html, {flag: 'wx', mode: 0o600});
    } catch {
        console.error('Cannot package review. Check mode, private input, key and unused output path.');
        process.exitCode = 1;
    }
}
