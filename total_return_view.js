// TAIEX price and official total-return index levels; no fabricated volume.
function pairedIndexSeries(prices,total,before,limit=90){
 const raw=Object.keys(prices).filter(d=>d<before).sort(),end=raw.at(-1)
 if(!raw.length)return {status:'empty',rows:[],matched:0,total:0}
 const all=[...new Set([...raw,...Object.keys(total).filter(d=>raw[0]<=d&&d<=end)])].sort().slice(-limit)
 const positive=x=>typeof x==='number'&&Number.isFinite(x)&&x>0
 const first=all[0],baseP=prices[first]?.[0],baseT=total[first],anchor=positive(baseP)&&positive(baseT)
 let matched=0
 const rows=all.map(day=>{
  const p=prices[day]?.[0],t=total[day],okay=positive(p)&&positive(t)
  if(okay)matched++
  return {day,price:okay&&anchor?100*p/baseP:null,totalReturn:okay&&anchor?100*t/baseT:null}
 })
 const complete=anchor&&matched===all.length,last=rows.at(-1)
 return {status:complete?'complete':'insufficient',rows,matched,total:all.length,
         first,last:last.day,priceReturn:complete?last.price-100:null,
         totalReturn:complete?last.totalReturn-100:null}
}
function totalReturnPanel(){
 const el=$('total-return-panel')
 if(!selected){el.innerHTML='';return}
 const source=D.totalReturn||{series:{},source:{},coverage:{}},n=Number($('total-return-period').value)||90
 const p=pairedIndexSeries(D.market,source.series||{},selected,n)
 if(!p.rows.length){el.innerHTML='<p>尚無可比較的指數資料。</p>';return}
 let content=''
 const valid=p.rows.flatMap(r=>[r.price,r.totalReturn]).filter(Number.isFinite)
 if(valid.length){
  const lo=Math.min(...valid),hi=Math.max(...valid),x=i=>45+660*i/Math.max(1,p.rows.length-1),y=v=>220-180*(v-lo)/Math.max(.01,hi-lo)
  let svg='<svg class="chart" viewBox="0 0 760 270" role="img" aria-label="加權價格與官方報酬指數，各自起點為100">'
  for(const [key,color] of [['price','#ad6b3e'],['totalReturn','#246a86']]){
   let path='',connected=false
   p.rows.forEach((r,i)=>{if(!Number.isFinite(r[key])){connected=false;return}path+=(connected?'L':'M')+x(i)+' '+y(r[key]);connected=true})
   svg+='<path d="'+path+'" stroke="'+color+'" fill="none" stroke-width="2"/>'
  }
  content=svg+'<text x="45" y="250" font-size="13">'+esc(p.rows[0].day)+'</text><text x="705" y="250" font-size="13" text-anchor="end">'+esc(p.rows.at(-1).day)+'</text></svg>'
 }
 el.innerHTML='<p>共同資料 '+fmt(p.matched)+' / '+fmt(p.total)+' 個交易日，區間 '+esc(p.first)+' 至 '+esc(p.last)+'，截止 '+esc(selected)+' 09:00 前的收盤資料。</p>'+
  (p.status==='complete'?'':'<p class="notice">缺日期或起點資料，線段中斷，期間報酬留空。</p>')+
  '<div class="legend"><span style="color:#ad6b3e">━ 加權價格指數</span><span style="color:#246a86">━ 官方加權股價報酬指數</span></div>'+content+
  '<p>期間價格報酬 '+signed(p.priceReturn,'%')+'　官方報酬指數變化 '+signed(p.totalReturn,'%')+'</p>'+
  '<small>各自第一個指定交易日設為100；兩者基期不同，不能直接比較原始點數。官方報酬指數考量現金股利因素，不是可直接交易的商品，也不代表ETF或個人稅後實現報酬。期間差異不是現金股息殖利率。這個面板獨立於主圖行情選擇，不改動既有指數、警示或回測；個股仍為未還原價格。來源 '+esc(source.source?.status||'尚未更新')+'。</small>'
}
