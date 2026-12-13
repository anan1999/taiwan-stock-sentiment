// Unit tests for the calculation functions in the dashboard template. No browser required.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const src = fs.readFileSync('watch.html','utf8').split('<script>')[1].split('</script>')[0]
new Function(src)
const extra=fs.readFileSync('signals.js','utf8')+'\n'
const math = extra+ src.slice(src.indexOf('const fmt='),src.indexOf('const table='))+
 src.slice(src.indexOf('function aggregate'),src.indexOf('function render'))+
 src.slice(src.indexOf('function testRows'),src.indexOf('function backtest'))
const D = JSON.parse(fs.readFileSync('watch_cache/summary.json','utf8'))
const dates = Object.keys(D.market).sort()
const f = new Function('dates','prices','days','series','$','dayms',math+';return {mood,aggregate,group,testRows}')
const helpers=f(dates,D.market,[],new Map(),()=>({value:'a'}),86400000)
assert.equal(helpers.mood([0,0,0,0]),null)
assert.equal(helpers.mood([3,1,1,1]),0)
const series = new Map([...helpers.group(D.rows,r=>[r[0]])].map(([d,v])=>[d,helpers.aggregate(v)]))
const samples=f(dates,D.market,[...series.keys()],series,()=>({value:'a'}),86400000).testRows()
assert(samples.length>0 && samples.every(s=>s.ret.every(n=>n===null||Number.isFinite(n))))
let mock={'2026-12-11':[55],'2026-12-14':[100],'2026-12-15':[110]}
let sample=f(Object.keys(mock),mock,['2026-12-11'],new Map([['2026-12-11',{a:4}]]),()=>({value:'a'}),86400000).testRows()[0]
assert.equal(sample.ret[0].toFixed(1),'10.0')
assert.equal(sample.ret[1],null)
console.log('Backtest sample counts:',[0,1,2].map(i=>samples.filter(s=>s.ret[i]!=null).length))
console.log('Latest:',series.get([...series.keys()].sort().at(-1)))

const filt = new Function('enrichSeries','deriveSignals','dates','D','$','last','dayms','group','aggregate','draw','detail','backtest',
 src.slice(src.indexOf('const fmt='),src.indexOf('const table='))+'let observationSuppress=false;let series,days,rows,selected,prices;'+src.slice(src.indexOf('function render'),src.indexOf('function detail'))+';render();return rows')
for(const term of ['2330','台積電','無股票匹配','']){
 const controls=id=>({value: id==='search'?term:id==='asset'?'TAIEX':''})
 const a=filt(()=>{},()=>{},dates,D,controls,'2026-12-13',86400000,helpers.group,helpers.aggregate,()=>{},()=>{},()=>{})
 if(term==='2330')assert(a.length && a.every(r=>r[2].includes('2330')))
 if(term==='無股票匹配')assert.equal(a.length,0)
 console.log(term,a.length)
}
