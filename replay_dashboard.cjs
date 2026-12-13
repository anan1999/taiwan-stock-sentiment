// Use only trusted, locally generated snapshots. This test evaluates the embedded local script.
const fs=require('node:fs'),crypto=require('node:crypto'),assert=require('node:assert/strict')
const digest=o=>crypto.createHash('sha256').update(JSON.stringify(o)).digest('hex')
function load(path){
 const html=fs.readFileSync(path,'utf8'),payload=html.split('type="application/json">')[1].split('</script>')[0]
 const D=JSON.parse(payload)
 const js=html.split('<script>')[1].split('</script>')[0]
 const elements=Object.fromEntries([...html.matchAll(/ id="([\w-]+)"/g)].map(([,id])=>[id,{value:'',innerHTML:'',textContent:'',add(){},append(){},firstChild:{},selectedOptions:[{text:'加權指數'}]}]))
 elements.data.textContent=payload
 elements.signal.value='a';elements.asset.value='TAIEX';elements.scope.value='day';elements.period.value='0'
 const state=new Function('document','Option',js+'\nreturn {series,days,dates}')({getElementById:id=>elements[id]},function(){})
 return {...state,rows:D.rows,market:D.market}
}
const baseline=load(process.argv[2]),candidate=load('dashboard.html')
assert.deepEqual(candidate.dates,baseline.dates)
assert.deepEqual(candidate.market,baseline.market)
assert.deepEqual(candidate.days,baseline.days)
assert.equal(candidate.rows.length,baseline.rows.length)
const keys=['a','c','n','p','b','articles','ai','stance','split','fg','center','momentum','div','closeDay']
function batch(input,dates){
 let mismatches=0,lookahead=0,sourceChanges=0
 const samples=dates.map(d=>{
  const s=input.series.get(d),ref=baseline.series.get(d)
  if(keys.some(k=>s[k]!==ref[k]))mismatches++
  if(s.closeDay!==input.dates.filter(k=>k<d).at(-1))lookahead++
  const rows=input.rows.filter(r=>r[0]===d).map(r=>r.slice(0,baseline.rows[0].length))
  const id=digest([d,rows])
  if(id!==digest([d,baseline.rows.filter(r=>r[0]===d)]))sourceChanges++
  return id
 })
 return {samples,metrics:{mismatches,lookahead,sourceChanges}}
}
// Deterministic split. Holdout assesses engineering regressions, not model generalization.
const pair=baseline.days.filter((_,i)=>i%5!==1),held=baseline.days.filter((_,i)=>i%5===1)
const report={targets:{mismatches:['max',0],lookahead:['max',0],sourceChanges:['max',0]},
 before:batch(baseline,pair),after:batch(candidate,pair),holdout:batch(candidate,held)}
fs.mkdirSync('watch_cache/replay',{recursive:true})
fs.writeFileSync('watch_cache/replay/.gitignore','*\n')
fs.writeFileSync('watch_cache/replay/report.json',JSON.stringify(report,null,2))
console.log('Paired',pair.length,report.after.metrics,'held',held.length,report.holdout.metrics)

