// Pure helpers, shared by the report and offline tests.
function regimeTurn(values){
 const last=values.slice(-3)
 if(last.length<3||!last.every(Number.isFinite))return null
 const [a,b,c]=last
 return a>b&&c-b>=10?'回升':a<b&&b-c>=10?'回落':null
}
function panicStats(series,dates,prices,horizon){
 const entries=new Set(),returns=[]
 for(const [d,s] of series){
  if(!Number.isFinite(s.fg)||s.fg>=20)continue
  const i=dates.findIndex(k=>k>d),exit=i+horizon
  if(i<0||exit>=dates.length||entries.has(i))continue
  if(Date.parse(dates[i])-Date.parse(d)>12*86400000)continue
  if(dates.slice(i,exit+1).some((k,j)=>!(prices[k]?.[0]>0)||(j&&Date.parse(k)-Date.parse(dates[i+j-1])>12*86400000)))continue
  entries.add(i)
  returns.push((prices[dates[exit]][0]/prices[dates[i]][0]-1)*100)
 }
 const n=returns.length,sorted=[...returns].sort((a,b)=>a-b)
 function percentile(p){
  if(!n)return null
  const i=(n-1)*p,lo=Math.floor(i)
  return sorted[lo]+(i-lo)*(sorted[Math.ceil(i)]-sorted[lo])
 }
 return {n,returns,mean:n?returns.reduce((a,b)=>a+b,0)/n:null,median:percentile(.5),
         p10:percentile(.1),p90:percentile(.9),win:n?100*returns.filter(x=>x>0).length/n:null}
}
function rotation(list,history,sectors){
 function shares(batch){
  const grouped=group(batch,r=>[...new Set(r[2].map(c=>sectors[c]||'未分類'))])
  return new Map([...grouped].map(([k,v])=>[k,{pct:100*v.length/batch.length,count:v.length,score:aggregate(v).a}]))
 }
 const now=shares(list),prior=history.map(shares)
 const all=new Set([...now.keys(),...prior.flatMap(m=>[...m.keys()])])
 return [...all].map(k=>{
  const a=now.get(k),base=avg(prior.map(m=>m.get(k)?.pct||0))
  return {name:k,pct:a?.pct||0,n:a?.count||0,score:a?.score,delta:history.length===5?(a?.pct||0)-base:null}
 }).sort((a,b)=>Math.abs(b.delta)-Math.abs(a.delta)||b.n-a.n)
}
function regimeView(){
 const panel=$('lens'),distribution=$('panic')
 if(!selected){panel.innerHTML='';distribution.innerHTML='';return}
 const byDay=group(rows,r=>[r[0]]),i=days.indexOf(selected),list=byDay.get(selected)
 const sectors=rotation(list,days.slice(Math.max(0,i-5),i).map(k=>byDay.get(k)),D.sectors||{})
 const s=series.get(selected),flows=D.flows[s.closeDay],ptt=list.filter(r=>r[8]==='PTT'&&r[13])
 const [irony,long,short]=[0,1,2].map(j=>sum(ptt.map(r=>r[13][j])))
 const score=long+short?100*(long-short)/(long+short):null
 const net=flows?sum(flows.slice(0,3))/1e8:null
 const status=net==null||score==null||!net||!score?'未判定':score*net<0?'方向相反':'方向一致'
 const turns=[]
 for(let j=2;j<=i;j++){
  const keys=days.slice(j-2,j+1),vals=keys.map(k=>series.get(k).fg)
  const label=regimeTurn(vals)
  if(label)turns.push([keys[2],label,vals.map(v=>v.toFixed(1)).join(' → '),Math.round((Date.parse(keys[2])-Date.parse(keys[0]))/86400000)])
 }
 const latest=turns.at(-1)
 panel.innerHTML=`<div class="split"><section><h2>產業聲量輪動</h2>
 <small>當日文章占比相較前 5 個觀察日均值，依變動幅度排序。每篇每產業只算一次，可跨產業。</small>
 <div class="scroll compact">${sectors.length?table(['產業','篇數','占比','變動','文章分'],sectors.map(x=>[esc(x.name),x.n,fmt(x.pct)+'%',signed(x.delta,' pp'),signed(x.score)])):'沒有可歸類的文章。'}</div>
 <small>依目前公司產業代碼分類，pp 為百分點。這裡顯示的是討論熱度，無法推論資金流向。</small></section>
 <section><h2>法人與股板　<small>${status}</small></h2>
 <p>前收三大法人淨額　${signed(net,' 億元')}</p>
 <p>PTT 明確表態　${signed(score)}<br>偏多 ${fmt(long)}　偏空 ${fmt(short)}　疑似反串 ${fmt(irony)}</p>
 <small>全上市市場淨額對照篩選後的 PTT 留言。新增規則排除疑似反串與歧義。留言者身分未知，無法直接代表散戶部位。</small>
 <hr><b>當日恐貪轉折　${latest?.[0]===selected?latest[1]:'未觸發'}</b>
 <details><summary>歷史轉折 ${turns.length} 次</summary>連續三個有觀察紀錄的日期，先降後升或先升後降，最後一次變動至少 10 分。缺值不觸發。
 <div class="scroll">${table(['日期','轉折','三筆分數','跨度（日）'],turns.reverse())}</div></details></section></div>`
 const percent=n=>n==null?'—':(n>0?'+':'')+n.toFixed(2)+'%'
 const summary=[1,5,20].map(h=>{
  const p=panicStats(series,dates,prices,h)
  return [h+' 日',p.n,percent(p.p10),percent(p.median),percent(p.p90),percent(p.mean),p.win==null?'—':fmt(p.win)+'%']
 })
 distribution.innerHTML='<h2>極度恐懼後的報酬分布 · '+esc($('asset').selectedOptions[0].text)+'</h2><div class="scroll">'+table(['持有期','樣本','第 10 百分位','中位數','第 90 百分位','平均','上漲率'],summary)+'</div><p class="muted">所選期間內恐貪低於 20 分，以下一交易日收盤為基準。同一入場日只計一次。缺行情、未滿期或行情間隔超過 12 天時排除。樣本可能重疊。樣本不足 10 筆時，請勿以分布推論未來績效。</p>'
}

