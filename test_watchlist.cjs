// Zero-dependency tests for watchlist.js. Run with: node test_watchlist.cjs
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')

const source = fs.readFileSync('watchlist.js', 'utf8')
const sandbox = { module: { exports: {} }, exports: {}, console }
vm.runInNewContext(source, sandbox, { filename: 'watchlist.js' })
const { parseWatchlist, buildWatchHeatmap } = sandbox.module.exports
assert.equal(typeof parseWatchlist, 'function')
assert.equal(typeof buildWatchHeatmap, 'function')

const names = { '2330': '台積電', '2317': '鴻海', '2454': '聯發科', '2603': '長榮' }
assert.deepEqual(Array.from(parseWatchlist('{broken', names)), [])
assert.deepEqual(Array.from(parseWatchlist(null, names)), [])
assert.deepEqual(Array.from(parseWatchlist('["2330", " 2317 ", "2330", "9999"]', names)), ['2330', '2317'])

// Actual row shape: date at [0], mentioned codes at [2], per-article sentiment at [11].
const row = (date, codes, scores) => {
  const r = Array(12).fill(null)
  r[0] = date
  r[2] = codes
  r[11] = scores
  return r
}
const rows = [
  row('2024-02-02', ['2330', '2317'], { '2330': 80, '2317': 60 }), // one article contributes to both stocks
  row('2024-02-02', ['2330', '2330'], { '2330': 20 }), // repeated ticker in one article counts once
  row('2024-02-02', ['2317'], { '2317': -20 }),
  row('2024-02-03', ['2330'], { '2330': null }),
  row('2024-02-03', ['2317'], { '2317': NaN }),
  row('2024-02-04', ['2454'], { '2454': 65 }),
]
const heat = buildWatchHeatmap(rows, ['2330', '2317', '2330', '2454'], 20)
assert.deepEqual(Array.from(heat.dates), ['2024-02-02', '2024-02-03', '2024-02-04'])
assert.equal(heat.cells['2330']['2024-02-02'].score, 50)
assert.equal(heat.cells['2330']['2024-02-02'].count, 2)
assert.equal(heat.cells['2330']['2024-02-02'].mentions, 2)
assert.equal(heat.cells['2317']['2024-02-02'].score, 20)
assert.equal(heat.cells['2317']['2024-02-02'].count, 2)
assert.equal(heat.cells['2317']['2024-02-02'].mentions, 2)
// Invalid sentiment samples are excluded; a missing score remains missing rather than becoming zero.
assert.equal(heat.cells['2330']['2024-02-03'].score, null)
assert.equal(heat.cells['2330']['2024-02-03'].count, 0)
assert.equal(heat.cells['2317']['2024-02-03'].score, null)
assert.equal(heat.cells['2317']['2024-02-03'].count, 0)
// The date exists in the heatmap, but no synthetic 0 is created for an unmentioned stock.
assert.equal(heat.cells['2330']['2024-02-04'].score, null)
assert.equal(heat.cells['2454']['2024-02-02'].score, null)
assert.equal(heat.cells['2454']['2024-02-04'].score, 65)
assert.equal(heat.cells['2454']['2024-02-04'].count, 1)
assert.equal(heat.cells['2454']['2024-02-04'].mentions, 1)

const manyNames = Object.fromEntries(Array.from({ length: 25 }, (_, i) => [String(1000 + i), `公司${i}`]))
const parsed = parseWatchlist(JSON.stringify(Object.keys(manyNames)), manyNames)
assert.equal(parsed.length, 20)
const limited = buildWatchHeatmap([], Object.keys(manyNames), 100)
assert.equal(Object.keys(limited.cells).length, 20)

// View rendering remains safe when localStorage is absent and names contain markup.
const maliciousNames = { '2330': '<img src=x onerror=alert(1)>' }
const root = {}
const controls = { watchlist: root }
const esc = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;')
const viewSandbox = {
  module: { exports: {} }, exports: {}, D: { names: maliciousNames, rows: [] },
  $: id => controls[id] || null, esc, fmt: value => String(value ?? '—'), signed: value => String(value ?? '—'),
  table: (headers, rows) => '<table><thead>' + headers.join('') + '</thead><tbody>' + rows.map(row => row.join('')).join('') + '</tbody></table>',
}
vm.runInNewContext(source + "\nwatchlistCodes = ['2330']; watchlistView();", viewSandbox, { filename: 'watchlist-view.js' })
assert.match(root.innerHTML, /&lt;img src=x onerror=alert\(1\)&gt;/)
assert.doesNotMatch(root.innerHTML, /<img src=x onerror=alert\(1\)>/)

console.log('Passed watchlist parsing and heatmap tests')
