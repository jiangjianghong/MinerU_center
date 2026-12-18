import test from 'node:test'
import assert from 'node:assert/strict'
import {
  extractResult, imageToDataUri, rewriteMarkdownImages,
  collectBlocks, scaleBbox, buildDebugForm, validateFile,
} from '../src/utils/debug.js'

test('extractResult unwraps results map', () => {
  const r = extractResult({ results: { 'doc': { md_content: '# a' } } })
  assert.equal(r.md_content, '# a')
})

test('extractResult accepts flat object', () => {
  assert.equal(extractResult({ md_content: 'x' }).md_content, 'x')
  assert.equal(extractResult({}), null)
})

test('imageToDataUri prefixes raw base64 only', () => {
  assert.equal(imageToDataUri('data:image/png;base64,AAA'), 'data:image/png;base64,AAA')
  assert.equal(imageToDataUri('AAA'), 'data:image/jpeg;base64,AAA')
})

test('rewriteMarkdownImages swaps path for data uri', () => {
  const md = '![x](images/a.jpg)'
  const out = rewriteMarkdownImages(md, { 'images/a.jpg': 'data:image/jpeg;base64,Z' })
  assert.equal(out, '![x](data:image/jpeg;base64,Z)')
})

test('rewriteMarkdownImages matches by basename and keeps unknown', () => {
  assert.equal(rewriteMarkdownImages('![](a.jpg)', { 'a.jpg': 'Z' }), '![](data:image/jpeg;base64,Z)')
  assert.equal(rewriteMarkdownImages('![](x.jpg)', { 'a.jpg': 'Z' }), '![](x.jpg)')
})

test('collectBlocks flattens pages', () => {
  const mid = { pdf_info: [{ page_idx: 0, page_size: [600, 800], para_blocks: [
    { type: 'title', bbox: [1, 2, 3, 4] }, { type: 'text', bbox: [5, 6, 7, 8] }] }] }
  const blocks = collectBlocks(mid)
  assert.equal(blocks.length, 2)
  assert.deepEqual(blocks[0], { page_idx: 0, bbox: [1, 2, 3, 4], type: 'title', page_size: [600, 800] })
})

test('scaleBbox maps page coords to canvas', () => {
  const r = scaleBbox([0, 0, 300, 400], [600, 800], 1200, 1600)
  assert.deepEqual(r, { left: 0, top: 0, width: 600, height: 800 })
})

test('buildDebugForm merges defaults and omits empty values', () => {
  const fd = buildDebugForm(new Blob(['%PDF']), { priority: 8, instance_id: 'node-1' })
  assert.equal(fd.get('backend'), null)
  assert.equal(fd.get('lang_list'), null)
  assert.equal(fd.get('parse_method'), null)
  assert.equal(fd.get('priority'), '8')
  assert.equal(fd.get('return_md'), 'true')
  assert.equal(fd.get('instance_id'), 'node-1')

  const fdAuto = buildDebugForm(new Blob(['%PDF']), { instance_id: '' })
  assert.equal(fdAuto.get('instance_id'), null)
})

test('validateFile checks type and size', () => {
  assert.equal(validateFile({ name: 'a.pdf', size: 10 }).ok, true)
  assert.equal(validateFile({ name: 'a.txt', size: 10 }).reason, 'type')
  assert.equal(validateFile({ name: 'a.pdf', size: 100 }, { maxBytes: 0 }).ok, true)
  assert.equal(validateFile({ name: 'a.pdf', size: 6 }, { maxBytes: 5 }).reason, 'size')
})

test('validateFile accepts PDF files up to 1GB', () => {
  for (const size of [50 * 1024 * 1024 + 1, 1024 * 1024 * 1024 - 1, 1024 * 1024 * 1024]) {
    assert.deepEqual(validateFile({ name: 'a.pdf', size }), { ok: true })
  }
})

test('validateFile rejects PDF files larger than 1GB', () => {
  assert.deepEqual(validateFile({ name: 'a.pdf', size: 1024 * 1024 * 1024 + 1 }), { ok: false, reason: 'size' })
})
