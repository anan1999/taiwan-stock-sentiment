// Test the published JS and rendered markup strings without browser access.
const fs=require('node:fs'),assert=require('node:assert/strict')
const html=fs.readFileSync('dashboard.html','utf8')
const payload=html.split('type="application/json">')[1].split('</script>')[0]
const D=JSON.parse(payload)
assert(!D.ids && !payload.includes('留言者') && !payload.includes('e_ip":'))
const js=html.split('<script>')[1].split('</script>')[0]
const elements=Object.fromEntries([...html.matchAll(/ id="([\w-]+)"/g)].map(([,id])=>[id,{value:'',textContent:'',innerHTML:'',add(){},append(){},firstChild:{},selectedOptions:[{text:'加權指數'}]}]))
for(const [k,v] of Object.entries({data:payload,signal:'a',asset:'TAIEX',scope:'day',period:'0'})){
 elements[k].value=v;elements[k].textContent=v
}
function run(data){
 elements.data.textContent=JSON.stringify(data)
 return new Function('document','Option',js+'\nreturn {get:()=>series.get(selected),deriveSignals,series,days,dates,percentile,spikes,render,testRows}')(
  {getElementById:k=>elements[k]},function(){})
}
const t=run(D),s=t.get()
console.log(t.days.at(-1),s)
assert(elements.research.innerHTML.includes('FinBERT'))
assert(elements.observation.innerHTML.includes('數據日報'))
assert(elements.watchlist.innerHTML.includes('自選股'))
assert(!elements.observation.innerHTML.includes('NaN'))
t.render()
assert(elements.observation.innerHTML.includes('本次新增 0 筆'))

assert(!elements.research.innerHTML.includes('NaN'))
assert.equal(t.percentile(0,[0,0,0,0,0]),50)
assert.equal(t.percentile(1,[0,0,0,0]),null)
const sample=[['','',['2330']],['','',['2330']],['','',['2330']]]
assert.equal(t.spikes(sample,Array(5).fill([['','',[]]]))[0].alert,true)
assert.equal(t.spikes(sample,Array(5).fill(sample))[0].alert,false)
assert(s.closeDay<t.days.at(-1))
assert(elements.insights.innerHTML.includes('臺灣 VIX'))
if(D.rows.some(r=>r[0]===t.days.at(-1)&&r[12]?.review))assert(elements.reasonList.innerHTML.includes('Qwen'))
assert(elements.lens.innerHTML.includes('產業聲量'))
assert(elements.panic.innerHTML.includes('極度恐懼'))
console.log('Panic',elements.panic.innerHTML.replace(/<[^>]+>/g,' ').slice(0,290))
for(const key of ['pc','oi','vix']){
 assert.equal(s.chain[key].value,D.options[s.closeDay][key])
 assert.equal(s.chain[key].base.length,20)
}
const mixed=JSON.parse(JSON.stringify(D))
mixed.rows=[['2026-12-13','測試',['2330','2317'],[1,0,0,0],[0,0,0,0],0,0,0,'PTT',[0,0,0,0],null,{'2330':100,'2317':-100},{}]]
elements.search.value='台積'
assert.equal(run(mixed).get().aspect,100)
elements.search.value='2317'
assert.equal(run(mixed).get().aspect,-100)
elements.search.value=''
assert.equal(run(mixed).get().aspect,0)
delete mixed.options['2026-12-11']
assert.equal(run(mixed).get().chain.pc.value,null)
run(D)
for(let signal of ['aspect','vix','oi','pc','center','stance','c','ai','a']){
 elements.signal.value=signal;elements.signal.onchange()
 console.log(signal,t.testRows().length)
 assert(t.testRows().length>0)
}
const earlier=t.days.at(-2),before=t.series.get(earlier).fg
t.series.get(t.days.at(-1)).ai=-9999
t.deriveSignals(t.series,t.days,t.dates,D.market)
assert.equal(t.series.get(earlier).fg,before)
elements.asset.value='2330'
elements.search.value='2330'
t.render()
assert(t.get().articles>0)
elements.search.value='noSuchCompany'
t.render()
assert.equal(elements.research.innerHTML,'')
elements.search.value='';elements.asset.value='TAIEX'
D.rows.push([t.days.at(-1),'<img src=x>',['2330'],[1,0,0,0],[0,1,0,0],1,0,0,'Other',[0,1,0,0],null])
run(D)
assert(elements.research.innerHTML.includes('Other'))
elements.source.value='Other';elements.source.onchange()
assert(elements.posts.innerHTML.includes('&lt;img src=x&gt;'))
assert(!elements.posts.innerHTML.includes('<img src=x>'))
console.log('Passed dashboard calculation and markup tests')
