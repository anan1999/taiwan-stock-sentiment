// All comparison windows end before the report date. No carry-forward across missing quotes.
function enrichSeries(data,series,rows,dates,term){
 const quotes=data.options||{},grouped=group(rows,r=>[r[0]])
 const matches=k=>!term||k===term||data.names[k]?.includes(term)
 for(const [day,s] of series){
  const list=grouped.get(day),aspects=list.map(r=>{
   const values=Object.entries(r[11]||{}).filter(([k])=>matches(k)).map(([,v])=>v)
   return avg(values.filter(Number.isFinite))
  }).filter(Number.isFinite)
  s.aspect=avg(aspects);s.aspectN=aspects.length
  s.args=list.filter(r=>r[12]?.evidence).length
  s.chain={}
  const i=dates.indexOf(s.closeDay)
  for(let k of ['pc','oi','vix']){
   const value=quotes[s.closeDay]?.[k]??null
   const base=i<0?[]:dates.slice(Math.max(0,i-20),i).map(d=>quotes[d]?.[k]).filter(Number.isFinite)
   const rank=base.length===20?percentile(value,base):null
   s.chain[k]={value,base,rank}
   s[k]=rank===null?null:rank-50
  }
 }
}
function optionPanel(s){
 const lines=[['vix','臺灣 VIX',''],['pc','成交量 P/C','%'],['oi','未平倉 P/C','%']].map(([k,label,unit])=>{
  const {value,base,rank}=s.chain[k]
  const history=base.length===20&&value!==null?base.concat(value):[]
  let spark='—'
  if(history.length){
   const high=Math.max(...history),low=Math.min(...history),points=history.map((x,i)=>[i*5,27-24*(x-low)/(high-low||1)].join(',')).join(' ')
   spark='<svg width="102" height="30" viewBox="0 0 102 30" aria-label="前二十個交易日至當日"><polyline fill="none" stroke="#148173" stroke-width="2" points="'+points+'"/></svg>'
  }
  return [label,value===null?'—':fmt(value)+unit,spark,rank===null?'—':fmt(rank)]
 })
 const optionsHtml='<h2>臺指選擇權　<small>'+(s.closeDay||'無前收')+'</small></h2><div class="scroll">'+table(['指標','前收','近 21 日','百分位'],lines)+'</div><p class="muted">比率為賣權除以買權。VIX 表示預期波動幅度，不判斷漲跌。百分位以之前 20 個完整交易日計算。</p>'
 const f=D.futures?.[s.closeDay]
 const futuresHtml='<hr><h2>外資期貨未平倉　<small>'+(s.closeDay||'—')+'</small></h2>'+
 (f?'<p>臺股期貨多方 '+fmt(f.long)+' 口，空方 '+fmt(f.short)+' 口，淨額 '+signed(f.net,' 口')+'。</p>':'<p>此交易日尚無已核對的外資期貨資料。</p>')+
 '<small>依期交所外資及陸資類別的臺股期貨部位，多方減空方。不含小型臺指期貨，未平倉不是當日交易量，可能含避險。</small>'
 return optionsHtml+futuresHtml
}
function insights(){
 const el=$('insights')
 if(!selected){el.innerHTML='';return}
 const s=series.get(selected),list=rows.filter(r=>r[0]===selected)
 const term=$('search').value.trim().split(' ')[0]
 const scored=[...group(list,r=>r[2].filter(k=>!term||k===term||D.names[k]?.includes(term)))].map(([k,items])=>{
  const values=items.map(r=>r[11]?.[k]).filter(Number.isFinite)
  return {k,total:items.length,n:values.length,tone:avg(values)}
 }).filter(x=>x.n).sort((a,b)=>b.n-a.n||b.total-a.total)
 const panel=scored.length?table(['個股','可判讀／提及','語氣'],scored.map(x=>['<button class="link" data-stock="'+esc(x.k)+'">'+esc(x.k+' '+D.names[x.k])+'</button>',x.n+' / '+x.total,signed(x.tone)])):'<p>當日沒有可單獨歸屬的個股子句。</p>'
 const evidence=list.filter(r=>r[12]?.evidence).sort((a,b)=>b[5]-a[5])
 const kinds=[...group(evidence,r=>[r[12].kind])].sort((a,b)=>b[1].length-a[1].length)
 const choice=$('kind').value
 const active=kinds.some(([k])=>k===choice)?choice:''
 $('kind').innerHTML='<option value="">全部論點</option>'+kinds.map(([k,v])=>'<option value="'+esc(k)+'">'+esc(k)+'（'+v.length+'）</option>').join('')
 $('kind').value=active
 const matches=evidence.filter(r=>!active||r[12].kind===active)
 const cards=matches.map(r=>{
  const arg=r[12]
  const tagged=Object.entries(r[11]||{}).filter(([,v])=>Number.isFinite(v)).map(([k,v])=>esc(k)+' '+signed(v)).join('　')
  const review=arg.review?'　<span class=\'muted\'>Qwen 複核 '+esc(arg.review)+(arg.review===arg.kind?'（一致）':'（歧異）')+'</span>':''
  return '<article><b>'+esc(r[1])+'</b><p>'+esc(arg.evidence)+'</p><small>'+[arg.kind,arg.horizon,arg.confidence].map(esc).join('　·　')+'　'+tagged+review+'</small></article>'
 }).join('')
 el.innerHTML='<div class="split"><section>'+optionPanel(s)+'</section><section><h2>個股語氣　<small>當日明確指向的子句</small></h2><div class="scroll compact">'+panel+'</div><small>只計可歸屬的多空表態或金融子句。點代號查看個股，行情標的另選。</small></section></div>'
 $('reasonList').innerHTML=cards||'<p>找不到可核對的投資論點。</p>'
 $('reasonCount').textContent=matches.length+' 筆／當日 '+list.length+' 篇'
}

