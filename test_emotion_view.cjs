const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict')
const elements={},$=id=>elements[id]||=({innerHTML:'',onclick:null}),D={names:{'2330':'合成股票'}}
const ctx={D,$,fmt:n=>n??'—',signed:n=>n==null?'—':String(n),esc:x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;'),table:(h,r)=>JSON.stringify([h,r])}
vm.createContext(ctx);vm.runInContext(fs.readFileSync(__dirname+'/observation.js','utf8')+fs.readFileSync(__dirname+'/emotion_view.js','utf8'),ctx)
const config=ctx.emotionExportConfig({change:20},['2330','2330','SECRET','<bad>'],D.names)
assert.deepEqual(JSON.parse(JSON.stringify(config)),{schema_version:1,native_enabled:true,scopes:['market','2330'],thresholds:{change:20,buzz:2,gap:20,minArticles:5,cooldownHours:24}})
ctx.emotionNativePanel();assert.match($('emotion-native').innerHTML,/尚未檢查/)
D.emotionAlerts={status:'attention',native_enabled:true,native:{status:'accepted'},last_check:'<time>',events:[{at:'<event>',day:'2025-01-01',scope:'2330',id:'change',delivery:'accepted'}]}
ctx.emotionNativePanel();assert.match($('emotion-native').innerHTML,/Windows已接受通知要求/);assert.match($('emotion-native').innerHTML,/&lt;time&gt;/);assert.match($('emotion-native').innerHTML,/&lt;event&gt;/)
assert.match($('emotion-native').innerHTML,/才會套用並啟用/);assert.match($('emotion-native').innerHTML,/不代表橫幅已顯示/)
assert.match($('emotion-native').innerHTML,/可能屬於先前日期或其他範圍/);assert.match($('emotion-native').innerHTML,/每日更新完成後才檢查/)
console.log('Passed native emotion view and private settings export schema checks')
