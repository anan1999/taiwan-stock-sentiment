// Official turnover and social mentions use separate denominators and windows.
function sectorMentions(batch,sectors,markets,board){
 const counts=new Map();let covered=0
 for(const r of batch){
  const names=new Set(r[2].filter(c=>markets[c]===board&&sectors[c]).map(c=>sectors[c]))
  if(!names.size)continue
  covered++
  for(const name of names)counts.set(name,(counts.get(name)||0)+1)
 }
 return {covered,counts}
}
function sectorComparison(report,board,day,calendar,batch,sectors,markets){
 const prior=calendar.filter(d=>d<day).sort(),marketDay=prior.at(-1),current=report?.days?.[marketDay]?.[board]
 const marketBaselineDays=prior.slice(-6,-1),older=marketBaselineDays.map(d=>report?.days?.[d]?.[board])
 const marketReady=!!current&&current.total_amount>0&&marketBaselineDays.length===5&&older.every(r=>r&&r.classification_id===current.classification_id&&r.total_amount>0)
 const socialDays=[...new Set(batch.map(r=>r[0]).filter(d=>d<day))].sort().slice(-5)
 const social=sectorMentions(batch.filter(r=>r[0]===day),sectors,markets,board)
 const before=socialDays.map(d=>sectorMentions(batch.filter(r=>r[0]===d),sectors,markets,board))
 const socialReady=social.covered>0&&before.length===5&&before.every(x=>x.covered>0)
 const names=new Set([...Object.keys(current?.sectors||{}),...social.counts.keys()])
 const share=(r,name)=>r?.total_amount>0&&r.sectors?.[name]?100*r.sectors[name].amount/r.total_amount:null
 const data=[...names].map(name=>{
  const pct=share(current,name),base=older.map(r=>share(r,name)),n=social.counts.get(name)||0
  const socialPct=social.covered?100*n/social.covered:null
  return {name,amount:current?.sectors?.[name]?.amount??null,tradePct:pct,
   tradeDelta:marketReady&&pct!=null&&base.every(Number.isFinite)?pct-base.reduce((a,b)=>a+b,0)/5:null,
   n,socialPct,socialDelta:socialReady?socialPct-before.reduce((a,b)=>a+100*(b.counts.get(name)||0)/b.covered,0)/5:null}
 }).sort((a,b)=>Math.max(Math.abs(b.tradeDelta||0),Math.abs(b.socialDelta||0))-Math.max(Math.abs(a.tradeDelta||0),Math.abs(a.socialDelta||0))||a.name.localeCompare(b.name))
 return {marketDay,current,marketBaselineDays,marketReady,socialDays,socialReady,socialCovered:social.covered,rows:data}
}
function sectorBarChart(data){
 const rows=data.filter(x=>Number.isFinite(x.tradeDelta)||Number.isFinite(x.socialDelta)).slice(0,12)
 if(!rows.length)return '<p>基準資料不足，暫無可比較的輪動變化。</p>'
 const cap=Math.max(2,...rows.flatMap(r=>[Math.abs(r.tradeDelta||0),Math.abs(r.socialDelta||0)])),center=540,scale=350/cap
 let svg='<svg viewBox="0 0 960 '+(rows.length*49+45)+'" role="img" aria-label="產業成交與社群聲量占比變化，百分點"><line x1="540" y1="10" x2="540" y2="'+(rows.length*49+15)+'" stroke="#acbdb8"/>'
 for(let i=0;i<rows.length;i++){
  const r=rows[i],y=25+i*49
  svg+='<text x="4" y="'+(y+4)+'" font-size="15" fill="#183432">'+esc(r.name)+'</text>'
  for(const [j,k,color] of [[0,'tradeDelta','#bd633b'],[1,'socialDelta','#167e74']]){
   const v=r[k];if(!Number.isFinite(v))continue
   const w=Math.abs(v)*scale,x=v<0?center-w:center
   svg+='<rect x="'+x+'" y="'+(y-10+j*17)+'" width="'+w+'" height="11" fill="'+color+'"><title>'+esc(r.name)+' '+(j?'社群':'成交')+' '+v.toFixed(2)+' pp</title></rect>'
  }
 }
 return svg+'<text x="540" y="'+(rows.length*49+36)+'" text-anchor="middle" font-size="14">0　｜　左右最大 '+cap.toFixed(1)+' pp</text></svg>'
}
function sectorRotationPanel(){
 const el=$('sector-rotation-list')
 if(!selected){el.innerHTML='';return}
 const board=$('sector-market').value||'twse',label=board==='twse'?'上市':'上櫃'
 const report=D.sectorTrading||{days:{},sources:{}},p=sectorComparison(report,board,selected,Object.keys(D.market),rows,D.sectors||{},D.issuerMarkets||{})
 const source=report.sources?.[board]||{},stale=p.marketDay&&Date.parse(selected)-Date.parse(p.marketDay)>12*86400000
 if(!p.current||stale){el.innerHTML='<p>所選觀察日的前一交易日 '+esc(p.marketDay||'—')+' 尚無可用'+label+'產業成交資料。</p><small>來源狀態 '+esc(source.status||'尚未更新')+'；缺資料不當成零，也不以更早資料代填。</small>';return}
 const coverage=p.current.coverage||{}
 const coverageNote=board==='twse'?'已對應 '+fmt(coverage.matched_codes)+' / '+fmt(coverage.issuer_codes)+' 檔目前上市公司；未納入 '+fmt(coverage.unmatched_securities)+' 檔有價證券、成交 '+fmt(coverage.unmatched_amount==null?null:coverage.unmatched_amount/1e8)+' 億元。分類快照 '+(p.current.classification_as_of||'—')+'。':'官方類股報表 '+fmt(coverage.reported_sectors)+' 類，採該日報表分類。'
 el.innerHTML='<p>'+label+'成交資料 '+esc(p.marketDay)+'，社群觀察日 '+esc(selected)+' · 可歸類 '+fmt(p.socialCovered)+' 篇。</p>'+
  (p.socialCovered>0&&p.socialCovered<5?'<p class="notice">本日可歸類文章不足5篇，占比容易受單篇影響。</p>':'')+
  '<p class="muted">'+esc(coverageNote)+' 來源 '+esc(source.status||'尚未更新')+'。</p>'+
  '<div class="legend"><span style="color:#bd633b">■ 成交比重變動</span><span style="color:#167e74">■ 社群聲量占比變動</span></div><div class="scroll sector-chart">'+sectorBarChart(p.rows)+'</div>'+
  '<div class="scroll compact">'+table(['產業','成交額（億元）','成交占比','成交變化','社群篇數','聲量占比','聲量變化'],p.rows.map(r=>[esc(r.name),fmt(r.amount==null?null:r.amount/1e8),r.tradePct==null?'—':fmt(r.tradePct)+'%',signed(r.tradeDelta,' pp'),fmt(r.n),r.socialPct==null?'—':fmt(r.socialPct)+'%',signed(r.socialDelta,' pp')]))+'</div>'+
  '<p><small>成交基準：'+esc(p.marketBaselineDays.join('、')||'不足5日')+'；'+(p.marketReady?'5日資料可比較。':'缺日、總額為零或分類版本不同，變化留空。')+'<br>社群基準：'+esc(p.socialDays.join('、')||'不足5日')+'；'+(p.socialReady?'5個觀察日資料齊備。':'樣本不足，變化留空。')+'</small></p>'+
  '<small>各產業成交額占所選市場本表總額；社群占比以含該市場公司代碼的文章為分母，每篇每產業一次，可跨產業，所以聲量占比合計可超過100%。兩者分母及觀察窗口不同。單一產業在任一基準日缺值時，該類變化留空。圖列變化最大12類，其餘可查表；pp是百分點。公司分類採目前資料，歷史結果含存活與分類偏誤；這是事後觀察，不作交易訊號或回測。成交金額是交易熱度，無法推論產業淨流入或法人淨買入。</small>'
}
