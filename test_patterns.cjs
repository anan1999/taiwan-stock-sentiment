const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm')
const context=vm.createContext({})
vm.runInContext(fs.readFileSync('patterns.js','utf8'),context)
const run=(a,b,r)=>context.patternStats(a,b,r)
const row=(a=[3,1,0,0])=>['2026-01-01','synthetic',[],a]
const a=row(),b=row([0,4,0,0]),c=row([0,0,0,0]),all=[a,b,c]
const report={schema_version:1,checked_rows:['0','1','2'],rows:{'0':['exact_duplicate','near_duplicate','near_duplicate','<img>'],'1':['rapid_posts']}}
const before=JSON.stringify({all,report})
let s=run(all,all,report)
assert.equal(s.total,3);assert.equal(s.covered,3);assert.equal(s.flagged,2);assert.equal(s.removed,1)
assert.equal(s.counts.near_duplicate,1);assert.equal(s.counts.exact_duplicate,1)
assert.equal(s.originalScore,-25);assert.equal(s.retainedScore,-100)
assert.equal(JSON.stringify({all,report}),before)
s=run(all,[a],report);assert.equal(s.retained,0);assert.equal(s.retainedScore,null)
s=run(all,[c],report);assert.equal(s.originalScore,null)
assert.equal(run(all,all,null),null)
assert.equal(run(all,all,{}),null)
console.log('Passed content pattern sensitivity and coverage checks')
