const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict')
const elements={},$=id=>elements[id]||=({innerHTML:'',value:'',onchange:null})
const D={names:{'9876':'合成公司'},corporateActions:{as_of:'<time>',codes:{}}}
const ctx={D,$,selected:'2025-02-05',esc:x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;'),fmt:x=>x??'—',signed:(x,u)=>String(x)+u,table:(h,r)=>JSON.stringify([h,r])}
vm.createContext(ctx);vm.runInContext(fs.readFileSync(__dirname+'/actions_view.js','utf8'),ctx)
const r={status:'available',source_complete:true,missing_count:0,price_series:{'2025-02-01':100,'2025-02-02':90,'2025-02-03':99},series:{'2025-02-01':100,'2025-02-02':100,'2025-02-03':110},events:[{day:'2025-02-02',kind:'dividends',cash:10,shares:1,pre_close:100,reference:90,unsupported:false}]}
let w=ctx.actionWindow(r,'2025-02-04',3);assert.equal(w.status,'available');assert.equal(w.points.at(-1).theory,110.00000000000001)
assert.equal(ctx.actionWindow(r,'2025-02-03',3).status,'insufficient_history')
assert.equal(ctx.actionWindow({...r,status:'unsupported'},'2025-02-04',3).status,'unsupported')
assert.equal(ctx.actionWindow({...r,series:{}},'2025-02-04',3).status,'invalid')
D.corporateActions.codes['9876']=r;$('corporate-period').value='3';ctx.corporatePanel()
assert.match($('corporate-panel').innerHTML,/&lt;time&gt;/);assert.match($('corporate-panel').innerHTML,/未替換/);assert.match($('corporate-panel').innerHTML,/polyline/)
r.status='unsupported';ctx.corporatePanel();assert.match($('corporate-panel').innerHTML,/停止計算全段/);assert.doesNotMatch($('corporate-panel').innerHTML,/polyline/)
console.log('Passed corporate-action window, missing-data and theoretical-return labels')
