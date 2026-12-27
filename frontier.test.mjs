import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {mkdtempSync, readFileSync, rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {test} from 'node:test'
import {frontier, pareto2d, parseResults, renderHtmlReport} from './frontier.mjs'

const sample = readFileSync('example.jsonl', 'utf8')
const r = frontier(sample, 6144)
assert.deepEqual(r.choices.map(x => x.model), ['quick'])
assert.deepEqual(r.dominated, [{model: 'steady', by: ['quick']}])
assert.equal(r.excluded[0].reason, 'unknown')
assert.equal(frontier(sample, 3500).choices.length, 0)
const pair = ['a', 'b'].map(model => JSON.stringify({model, passed: 1, total: 2, median_s: 1, vram_mib: 42}))
assert.equal(frontier(pair.join('\n'), 42).choices.length, 2)
assert.throws(() => frontier(sample + '\n' + sample, 6144))

test('parseResults accepts JSON summary exports and validates v2 fields', () => {
  const jsonSummary = JSON.stringify({
    results: [
      {model: 'alpha', passed: 4, total: 5, median_s: 0.4, p95_s: 0.7, ttft_s: 0.1, peak_rss_mib: 1200, vram_mib: 2048},
    ],
  })
  const rows = parseResults(jsonSummary)
  assert.equal(rows.length, 1)
  assert.equal(rows[0].peak_rss_mib, 1200)
  assert.throws(() => parseResults(JSON.stringify({model: 'bad', passed: 1, total: 1, median_s: 1, p95_s: -1})))
  assert.throws(() => parseResults(JSON.stringify({model: 'bad', passed: 1, total: 1, median_s: 1, peak_rss_mib: 1.5})))
})

test('frontier supports peak_rss_mib memory axis and pareto2d', () => {
  const rssRows = [
    JSON.stringify({model: 'lean', passed: 3, total: 4, median_s: 0.5, peak_rss_mib: 900}),
    JSON.stringify({model: 'heavy', passed: 3, total: 4, median_s: 0.7, peak_rss_mib: 1800}),
    JSON.stringify({model: 'huge', passed: 4, total: 4, median_s: 0.9, peak_rss_mib: 5000}),
  ].join('\n')
  const res = frontier(rssRows, 2000, {memoryField: 'peak_rss_mib'})
  assert.deepEqual(res.choices.map(x => x.model), ['lean'])
  assert.deepEqual(res.dominated, [{model: 'heavy', by: ['lean']}])
  assert.deepEqual(res.excluded, [{model: 'huge', reason: 'over budget'}])
  assert.deepEqual(pareto2d(parseResults(rssRows), 'peak_rss_mib').map(p => p.model), ['lean', 'huge'])
  assert.throws(() => frontier(rssRows, 2000, {memoryField: 'invalid'}))
})

test('renderHtmlReport escapes XSS payloads and CLI writes HTML', () => {
  const xssText = JSON.stringify({
    model: '<script>alert("xss")</script>\u2028',
    passed: 2,
    total: 2,
    median_s: 0.25,
    vram_mib: 1024,
  })
  const rows = parseResults(xssText)
  const html = renderHtmlReport(frontier(xssText, 2048), rows, {memoryField: 'vram_mib'})
  assert.ok(html.includes('Content-Security-Policy'))
  assert.ok(!html.includes('<script>alert("xss")</script>'))
  assert.ok(html.includes('&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;'))
  assert.ok(html.includes('\\u003cscript\\u003e'))
  assert.ok(html.includes('\\u2028'))

  const dir = mkdtempSync(join(tmpdir(), 'frontier-test-'))
  try {
    const out = join(dir, 'report.html')
    const stdout = execFileSync(process.execPath, ['frontier.mjs', 'example.jsonl', '6144', '--html', out], {
      encoding: 'utf8',
    })
    assert.deepEqual(JSON.parse(stdout).choices.map(c => c.model), ['quick'])
    assert.ok(readFileSync(out, 'utf8').includes('Budget 6144 MiB'))
    assert.throws(() => execFileSync(process.execPath, ['frontier.mjs', 'example.jsonl', '6144', '--bad-flag'], {stdio: 'pipe'}))
  } finally {
    rmSync(dir, {recursive: true, force: true})
  }
})
