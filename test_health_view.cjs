const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm')
const panel={innerHTML:''},D={},esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const sandbox={D,$:()=>panel,esc,table:(h,rs)=>JSON.stringify([h,rs])}
vm.createContext(sandbox);vm.runInContext(fs.readFileSync(__dirname+'/health_view.js','utf8'),sandbox)
sandbox.healthPanel();assert.match(panel.innerHTML,/尚未檢查/)
D.health={status:'attention',last_check:'<bad>',issues:[{job:'daily',kind:'job_failure',message:'SECRET'}],events:[{at:'<time>',job:'daily',kind:'job_recovered',message:'SECRET'}],native:{status:'accepted',history_match:true}}
sandbox.healthPanel();assert.match(panel.innerHTML,/Windows已接受通知要求/);assert.match(panel.innerHTML,/不代表你已在螢幕看到/)
assert.match(panel.innerHTML,/每日日報 · 最近一輪失敗/);assert.match(panel.innerHTML,/&lt;bad&gt;/);assert.match(panel.innerHTML,/&lt;time&gt;/)
assert.doesNotMatch(panel.innerHTML,/SECRET|<bad>|<time>/)
assert.match(panel.innerHTML,/這一輪已正常結束/);assert.match(panel.innerHTML,/不隨歷史觀察日切換/)
console.log('Passed health status projection and HTML escaping checks')
