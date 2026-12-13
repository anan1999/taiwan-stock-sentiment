function actionWindow(record,before,length){
 const days=Object.keys(record?.price_series||{}).filter(d=>d<before).sort().slice(-length)
 if(days.length!==length)return {status:'insufficient_history',days,points:[]}
 if(record.status!=='available')return {status:record.status,days,points:[]}
 const first=days[0],raw=record.price_series[first],wealth=record.series?.[first]
 if(!Number.isFinite(raw)||raw<=0||!Number.isFinite(wealth)||wealth<=0)return {status:'invalid',days,points:[]}
 const points=days.map(day=>({day,price:100*(record.price_series[day]/raw),theory:100*(record.series?.[day]/wealth)}))
 if(points.some(p=>!Number.isFinite(p.price)||p.price<=0||!Number.isFinite(p.theory)||p.theory<=0))return {status:'invalid',days,points:[]}
 return {status:'available',days,points}
}
function actionChart(points){
 const values=points.flatMap(p=>[p.price,p.theory]),low=Math.min(...values),high=Math.max(...values),span=Math.max(1,high-low)
 const x=i=>45+650*i/Math.max(1,points.length-1),y=v=>205-165*((v-low)/span)
 let svg='<svg class="chart" viewBox="0 0 750 255" role="img" aria-label="未還原價格與理論權息報酬，起點均設100">'
 for(const [key,color] of [['price','#78908a'],['theory','#137c74']])svg+='<polyline fill="none" stroke="'+color+'" stroke-width="2" points="'+points.map((p,i)=>x(i)+','+y(p[key])).join(' ')+'"/>'
 return svg+'<text x="45" y="240">'+esc(points[0].day)+'</text><text x="695" y="240" text-anchor="end">'+esc(points.at(-1).day)+'</text></svg>'
}
function corporatePanel(){
 const el=$('corporate-panel'),control=$('corporate-code'),source=D.corporateActions||{},codes=Object.keys(source.codes||{}).sort()
 const options=codes.map(code=>'<option value="'+esc(code)+'">'+esc(code+' '+(D.names[code]||''))+'</option>').join('')
 if(control.innerHTML!==options){const old=control.value;control.innerHTML=options;control.value=codes.includes(old)?old:codes[0]||''}
 control.onchange=corporatePanel;$('corporate-period').onchange=corporatePanel
 if(!selected||!codes.length){el.innerHTML='<p>'+esc(source.status==='invalid'?'來源或快取驗證失敗，未顯示個股權息序列。':'尚無可核對的個股權息資料。')+'</p>';return}
 const code=control.value,record=source.codes[code],length=+$('corporate-period').value||90,pick=actionWindow(record,selected,length)
 const reasons={insufficient_history:'所選期間的行情不足',insufficient:'公司行動或行情尚未齊備',unsupported:'有缺少完整權益條件的事件，停止計算全段理論報酬',invalid:'資料驗證失敗'}
 let text='<p>來源核對 '+(record.source_complete?'已完成所需報表':'尚缺 '+fmt(record.missing_count)+' 項')+' · 本機試算時間 '+esc(source.as_of||'—')+'</p>'
 if(pick.status==='available'){
  const last=pick.points.at(-1)
  text+='<p>期間 '+esc(pick.days[0])+' 至 '+esc(pick.days.at(-1))+'，均嚴格早於觀察日；起點設100。</p><div class="legend"><span>灰線：未還原價格 '+signed(last.price-100,'%')+'</span><span>綠線：理論權息 '+signed(last.theory-100,'%')+'</span></div>'+actionChart(pick.points)
 }else{
  const why={pre_close_mismatch:'事件前收與實際前一筆行情不符',missing_action_close:'事件當日缺少收盤價',price_window_changed:'行情範圍已變更，原來源核對範圍不足',unknown_board:'未確認原始行情所屬市場'}
  const problems=(record.problems||[]).filter(p=>typeof p.day==='string'&&p.day<selected)
  text+='<p class="notice">'+esc(why[record.reason]||reasons[pick.status]||'目前無可用權息序列')+'，不以未還原價格假代填入。'+(problems.length?' 涉及日期 '+problems.slice(0,5).map(p=>esc(p.day)).join('、'):'')+'</p>'
 }
 const events=(record.events||[]).filter(e=>e.day<selected&&(!pick.days.length||e.day>pick.days[0]))
 const kinds={dividends:'現金／配股',reduction:'減資',par_value:'面額變更',etf_split:'ETF分割'}
 const precise=n=>Number.isFinite(n)?n.toLocaleString('zh-TW',{maximumFractionDigits:8}):'—'
 text+='<details><summary>期間內公司行動 · '+events.length+' 筆</summary><div class="scroll">'+table(['日期','種類','每舊股現金','新股倍數','前收／參考價','狀態'],events.map(e=>[esc(e.day),esc(kinds[e.kind]||'其他事件'),precise(e.cash),precise(e.shares),precise(e.pre_close)+'／'+precise(e.reference),e.unsupported?'權益條件不足':record.status==='available'?'已核對計算條件':'條件待核對']))+'</div></details>'+
  '<small>理論報酬按每一舊股的現金與換股數計算，假設除權息日已可按收盤將現金再投資並持有可分割的新股；未模擬實際發放日、稅務、整股限制或新股可交易時間。未取得認股、分割受讓股票或其他完整權益時不計算。官方參考價只供條件核對，並未拿參考價比例冒充持股總報酬。只畫有原始收盤價的日期，不補停牌或缺價。來源為目前取得的歷史資料，無法證明當時已保存。此圖未替換主行情、提示或既有回測。</small>'
 el.innerHTML=text
}
