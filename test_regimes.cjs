// Offline tests for regimes.js. Run with: node test_regimes.cjs
const fs = require('node:fs')
const vm = require('node:vm')
const assert = require('node:assert/strict')

const source = fs.readFileSync('regimes.js', 'utf8')
const context = vm.createContext({})
vm.runInContext(`${source}\nglobalThis.__api = { regimeTurn, panicStats }`, context)
const { regimeTurn, panicStats } = context.__api

// Reversal detection uses the final three valid scores and an inclusive 10 point threshold.
assert.equal(regimeTurn([30, 20, 30]), '回升')
assert.equal(regimeTurn([30, 20, 29]), null)
assert.equal(regimeTurn([10, 20, 10]), '回落')
assert.equal(regimeTurn([10, 20, 11]), null)
assert.equal(regimeTurn([40, 30, 20, 30]), '回升')
assert.equal(regimeTurn([1, 2]), null)
assert.equal(regimeTurn([30, null, 30]), null)

const closeTo = (actual, expected, tolerance = 1e-9) =>
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} is not within ${tolerance} of ${expected}`)

// Weekend observations both enter on Monday; duplicate entry dates count once.
const series = new Map([
  ['2024-01-05', { fg: 10 }], // Friday
  ['2024-01-06', { fg: 15 }], // Saturday
  ['2024-01-08', { fg: 19 }], // Monday
  ['2024-01-07', { fg: 20 }], // Sunday, threshold is strictly below 20
  ['2024-01-04', { fg: null }], // Null values do not trigger
  ['2024-01-09', { fg: 25 }], // Tuesday
  ['2024-01-10', { fg: 30 }], // Wednesday
  ['2024-01-11', { fg: 5 }],  // Thursday, too recent for horizon 2
])
const dates = ['2024-01-05', '2024-01-08', '2024-01-09', '2024-01-10', '2024-01-11']
const prices = {
  '2024-01-05': [100],
  '2024-01-08': [110],
  '2024-01-09': [121],
  '2024-01-10': [99],
  '2024-01-11': [105],
}
const result = panicStats(series, dates, prices, 2)
assert.equal(result.n, 2)
const expectedReturns = [-10, (105 / 121 - 1) * 100]
closeTo(result.mean, (expectedReturns[0] + expectedReturns[1]) / 2)
closeTo(result.median, (expectedReturns[0] + expectedReturns[1]) / 2)
assert.equal(result.win, 0)
assert.equal(result.returns.length, expectedReturns.length)
expectedReturns.forEach((value, index) => closeTo(result.returns[index], value))

// No same-day lookahead: the Friday signal enters Monday, and a missing Monday quote is excluded.
const noEntryQuote = panicStats(
  new Map([['2024-01-05', { fg: 10 }]]),
  ['2024-01-05', '2024-01-08', '2024-01-09'],
  { '2024-01-05': [100], '2024-01-09': [120] },
  1,
)
assert.equal(noEntryQuote.n, 0)
assert.equal(noEntryQuote.mean, null)
assert.equal(noEntryQuote.median, null)
assert.equal(noEntryQuote.win, null)
assert.deepEqual(Array.from(noEntryQuote.returns), [])

// Missing exit prices and observations without enough future sessions are omitted.
const incomplete = panicStats(
  new Map([
    ['2024-01-05', { fg: 10 }],
    ['2024-01-08', { fg: 10 }],
  ]),
  ['2024-01-05', '2024-01-08', '2024-01-09'],
  { '2024-01-08': [100], '2024-01-09': [110] },
  2,
)
assert.equal(incomplete.n, 0)
assert.equal(incomplete.mean, null)
assert.equal(incomplete.median, null)
assert.equal(incomplete.win, null)
assert.deepEqual(Array.from(incomplete.returns), [])

console.log('Passed regime reversal and panic statistics tests')

for(const bad of [null,20,undefined,NaN]){
 const singleton=new Map([['2024-01-05',{fg:bad}]])
 assert.equal(panicStats(singleton,dates,prices,1).n,0)
}
assert.ok(result.p10<=result.median && result.p90>=result.median)
