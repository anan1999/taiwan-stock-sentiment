// Indicative same-month close quotes. Not an official TAIFEX skew or trading signal.
function selectSkew(data,calendar,before){
 const day=calendar.filter(d=>d<before).sort().at(-1)
 return {day,record:data?.schema_version===1&&day?data.days?.[day]:null}
}
function skewHistory(data,calendar,before,limit=20){
 if(data?.schema_version!==1)return []
 return calendar.filter(d=>d<before).sort().slice(-limit).map(day=>{
  const r=data?.days?.[day]
  return {day,value:r?.status==='ok'&&Number.isFinite(r.skew_pp)?r.skew_pp:null,contract:r?.contract||null}
 })
}
function skewHistoryChart(points){
 const known=points.filter(p=>Number.isFinite(p.value))
 if(!known.length)return '<p>尚無足夠報價可畫偏斜歷史。</p>'
 const low=Math.min(0,...known.map(p=>p.value)),high=Math.max(0,...known.map(p=>p.value)),span=Math.max(1,high-low)
 const x=i=>45+650*i/Math.max(1,points.length-1),y=v=>205-155*(v-low)/span
 let svg='<svg class="chart" viewBox="0 0 750 255" role="img" aria-label="25delta賣權減買權IV偏斜，缺值與換月不連線"><line x1="45" x2="695" y1="'+y(0)+'" y2="'+y(0)+'" stroke="#bccac5"/>',path='',previous=null
 points.forEach((p,i)=>{
  if(!Number.isFinite(p.value)){previous=null;return}
  path+=(previous&&previous.contract===p.contract?'L':'M')+x(i)+' '+y(p.value)
  svg+='<circle cx="'+x(i)+'" cy="'+y(p.value)+'" r="3" fill="#655384"><title>'+esc(p.day+' '+p.contract+' '+p.value.toFixed(2)+' pp')+'</title></circle>'
  previous=p
 })
 return svg+'<path d="'+path+'" fill="none" stroke="#655384" stroke-width="2"/><text x="45" y="240" font-size="13">'+esc(points[0].day)+'</text><text x="695" y="240" text-anchor="end" font-size="13">'+esc(points.at(-1).day)+'</text></svg>'
}
function skewCaptureNote(record,before){
 const stamp=Date.parse(record?.fetched_at),cutoff=Date.parse(before+'T09:00:00+08:00')
 return !Number.isFinite(stamp)||!Number.isFinite(cutoff)?'本機擷取時間無紀錄':stamp<cutoff?'本機紀錄為截止前取得':'本機紀錄為截止後取得，無法證明當時已保存'
}
function skewPanel(){
 const el=$('option-skew-panel')
 if(!selected){el.innerHTML='';return}
 const data=D.optionSkew||{days:{},source:{},coverage:{}},pick=selectSkew(data,Object.keys(D.market),selected)
 const r=pick.record,source=data.source||{},history=skewHistory(data,Object.keys(D.market),selected)
 const reasons={no_matching_month:'沒有符合存續期且可配對的月契約',expiry_mismatch:'到期日無法配對',invalid_future_quote:'期貨報價未通過篩選',unbracketed_delta:'買權或賣權無法以有效報價夾住目標delta'}
 let content='<p>資料日 '+esc(pick.day||'—')+'（嚴格早於觀察日） · 來源 '+esc(source.status||'尚未更新')+'</p>'
 if(!r||Date.parse(selected)-Date.parse(pick.day)>12*86400000){
  content+='<p>該日尚無可用的期貨與選擇權成對資料，不以更早一日代填。</p>'
 }else{
  content+='<p class="muted">'+esc(skewCaptureNote(r,selected))+'</p>'
  content+='<p>月契約 '+esc(r.contract||'—')+' · 預定到期 '+esc(r.expiry||'—')+' · 剩 '+fmt(r.days_to_expiry)+' 天 · 同月期貨中價 '+fmt(r.forward)+'</p>'
  if(r.status==='ok'){
   content+='<div class="cards">'+[['25Δ賣權IV',100*r.put_iv25,'%'],['25Δ買權IV',100*r.call_iv25,'%'],['賣權減買權',r.skew_pp,' pp']].map(([label,value,unit])=>'<div><span>'+esc(label)+'</span><b class="big">'+fmt(value)+unit+'</b></div>').join('')+'</div>'
   const nodes=[...(r.put_nodes||[]),...(r.call_nodes||[])]
   content+='<details><summary>報價與插值節點</summary><div class="scroll">'+table(['方向','履約價','買價','賣價','成交量','未平倉','模型IV','delta'],nodes.map(n=>[n.kind==='P'?'賣權':'買權',fmt(n.strike),fmt(n.bid),fmt(n.ask),fmt(n.volume),fmt(n.open_interest),fmt(100*n.iv)+'%',fmt(n.delta)]))+'</div></details>'
  }else content+='<p class="notice">'+esc(reasons[r.reason]||'資料不足，未產生完整偏斜值')+'，數值留空。</p>'
  content+='<p class="muted">選擇權價差／中價上限 '+fmt(100*r.settings?.max_relative_spread)+'%，期貨上限 '+fmt(100*r.settings?.max_future_spread)+'%；最低成交量 '+fmt(r.settings?.min_volume)+'、未平倉 '+fmt(r.settings?.min_open_interest)+'，delta夾距上限 '+fmt(r.settings?.max_delta_gap)+'。</p>'
  content+='<p class="muted">篩選後有效 '+fmt(r.counts?.valid_quotes)+' / '+fmt(r.counts?.selected_quotes)+' 筆；利率假設 '+fmt(100*r.rate)+'%／年，'+esc(r.settings?.min_days)+' 至 '+esc(r.settings?.max_days)+' 天月契約。</p>'
 }
 const known=history.filter(p=>p.value!=null).length
 content+='<details><summary>近期歷史 · '+fmt(known)+' / '+fmt(history.length)+' 日有值</summary>'+skewHistoryChart(history)+'</details>'+
  '<small>Black–76以一般交易時段最後最佳買賣價中價反解IV，使用同月份TX期貨中價；25Δ為未貼現期貨delta，IV以小數計算再換算為百分比。預定到期日來自TXO欄位，同月TX依商品規則配對；來源沒有兩邊同步時間戳，無法保證即時可成交。預設利率0為模型假設，並非當期無風險利率。每側需有報價夾住25Δ，拒絕外插，週契約與品質不足資料不估算；接近到期會換月，圖遇換月或缺值斷線。此值非固定30天指標、非期交所官方偏斜，也不等於VIX。正值表示賣權IV較高，不能直接推論未來跌幅。此面板不加入情緒指數、提示或回測。</small>'
 el.innerHTML=content
}
