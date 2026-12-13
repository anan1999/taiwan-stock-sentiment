const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm')
const c=vm.createContext({});vm.runInContext(fs.readFileSync('total_return_view.js','utf8'),c)
const prices={'2026-01-01':[100,9,9],'2026-01-02':[100,9,9],'2026-01-05':[100,9,9]}
const series={'2026-01-01':100,'2026-01-02':101,'2026-01-05':102,'2026-01-06':103}
let p=c.pairedIndexSeries(prices,series,'2026-01-06',90)
assert.equal(p.status,'complete');assert.equal(p.total,3);assert.equal(p.priceReturn,0);assert.equal(p.totalReturn,2)
const missing={...series};delete missing['2026-01-02']
p=c.pairedIndexSeries(prices,missing,'2026-01-06',90)
assert.equal(p.status,'insufficient');assert.equal(p.rows.length,3);assert.equal(p.rows[1].price,null);assert.equal(p.rows[1].totalReturn,null);assert.equal(p.totalReturn,null)
p=c.pairedIndexSeries(prices,{'2026-01-02':101,'2026-01-05':102},'2026-01-06',90)
assert.equal(p.status,'insufficient');assert.ok(p.rows.every(r=>r.price===null&&r.totalReturn===null))
p=c.pairedIndexSeries(prices,series,'2026-01-05',1)
assert.equal(p.rows.length,1);assert.equal(p.last,'2026-01-02');assert.equal(p.priceReturn,0)
p=c.pairedIndexSeries(prices,{...series,'2026-01-03':101.5},'2026-01-06',90)
assert.equal(p.total,4);assert.equal(p.status,'insufficient');assert.equal(p.totalReturn,null)
assert.equal(c.pairedIndexSeries({},series,'2026-01-06').status,'empty')
console.log('Passed paired index normalization and missing-date checks')
