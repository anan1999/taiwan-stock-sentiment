const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm')
const c=vm.createContext({esc:s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')})
vm.runInContext(fs.readFileSync('sector_rotation.js','utf8'),c)
const calendar=['2026-01-01','2026-01-02','2026-01-05','2026-01-06','2026-01-07','2026-01-08','2026-01-09']
const report={days:{}}
for(const [i,day] of calendar.entries())report.days[day]={twse:{day,classification_id:'same',total_amount:100,sectors:{A:{amount:i===6?60:40},B:{amount:i===6?40:60}}}}
const batch=[]
for(let i=1;i<=9;i++)for(let j=0;j<4;j++)batch.push(['2026-01-'+String(i).padStart(2,'0'),'synthetic',[i===9?j<3?'a':'b':j===0?'a':'b']])
// Current report is Jan 10; add its four posts with a 3/4 share of A.
for(let j=0;j<4;j++)batch.push(['2026-01-10','synthetic',[j<3?'a':'b']])
const sectors={a:'A',b:'B',c:'C'},markets={a:'twse',b:'twse',c:'tpex'}
let p=c.sectorComparison(report,'twse','2026-01-10',calendar,batch,sectors,markets)
assert.equal(p.marketDay,'2026-01-09');assert.equal(p.marketReady,true);assert.equal(p.socialReady,true)
assert.equal(p.rows.find(x=>x.name==='A').tradeDelta,20)
// Jan 9 also has 3/4 A, and the other four prior observations have 1/4.
assert.equal(p.rows.find(x=>x.name==='A').socialDelta,40)
const before=JSON.stringify(report)
const broken=JSON.parse(before);broken.days['2026-01-02'].twse.classification_id='different'
p=c.sectorComparison(broken,'twse','2026-01-10',calendar,batch,sectors,markets)
assert.equal(p.marketReady,false);assert.ok(p.rows.every(x=>x.tradeDelta===null))
assert.equal(JSON.stringify(report),before)
const zero=JSON.parse(before);zero.days['2026-01-09'].twse.total_amount=0;for(const value of Object.values(zero.days['2026-01-09'].twse.sectors))value.amount=0
p=c.sectorComparison(zero,'twse','2026-01-10',calendar,batch,sectors,markets)
assert.equal(p.marketReady,false);assert.ok(p.rows.every(x=>x.tradeDelta===null))
const partial=JSON.parse(before);delete partial.days['2026-01-09']
p=c.sectorComparison(partial,'twse','2026-01-10',calendar,batch,sectors,markets)
assert.equal(p.current,undefined);assert.equal(p.marketDay,'2026-01-09')
p=c.sectorComparison(report,'twse','2026-01-10',calendar.slice(0,3),[],sectors,markets)
assert.equal(p.socialReady,false);assert.ok(p.rows.every(x=>x.socialDelta===null))
const m=c.sectorMentions([['d','s',['a','a','b','c']]],sectors,markets,'twse')
assert.equal(m.covered,1);assert.equal(m.counts.get('A'),1);assert.equal(m.counts.get('B'),1);assert.equal(m.counts.has('C'),false)
assert.ok(c.sectorBarChart([{name:'<img>',tradeDelta:3,socialDelta:null}]).includes('&lt;img&gt;'))
assert.ok(!c.sectorBarChart([{name:'<img>',tradeDelta:3,socialDelta:null}]).includes('<img>'))
console.log('Passed sector windows, classification, coverage and chart checks')
