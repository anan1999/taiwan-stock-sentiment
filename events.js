// Event metadata stays separate from social sentiment scoring.
function eventLink(raw){
 try{
  const url=new URL(raw)
  const host=url.hostname
  return url.protocol==='https:'&&!url.username&&!url.password&&!url.port&&(host==='www.cna.com.tw'||host==='openapi.twse.com.tw'||host==='mops.twse.com.tw'||host==='mopsov.twse.com.tw'||host==='www.tpex.org.tw')?url.href:null
 }catch{return null}
}
function selectEvents(items,{code='',codes=null,keyword='',mode='latest',day=null,limit=40}={}){
 const end=day?Date.parse(day+'T09:00:00+08:00'):NaN,start=end-86400000
 const term=keyword.trim().toUpperCase()
 return items.filter(x=>{
  const pub=Date.parse(x.published_at),fetch=Date.parse(x.fetched_at)
  if(!Number.isFinite(pub)||!Number.isFinite(fetch)||!eventLink(x.url)||typeof x.title!=='string'||!Array.isArray(x.codes))return false
  if(code&&!x.codes.includes(code))return false
  if(Array.isArray(codes)&&!codes.some(c=>x.codes.includes(c)))return false
  if(term&&!x.title.toUpperCase().includes(term))return false
  if(mode!=='latest'&&!(Number.isFinite(end)&&start<=pub&&pub<end))return false
  if(mode==='saved'&&fetch>=end)return false
  return true
 }).sort((a,b)=>Date.parse(b.published_at)-Date.parse(a.published_at)||a.id.localeCompare(b.id)).slice(0,limit)
}
function eventsPanel(){
 const el=$('event-list')
 const events=D.events||{items:[],sources:{}}
 const search=$('search').value.trim().split(' ')[0]
 const codes=search?Object.keys(D.names).filter(k=>k===search||D.names[k].includes(search)):null
 const mode=$('event-mode').value||'latest'
 const eventDay=$('event-day').value||last
 if(!$('event-day').value)$('event-day').value=eventDay
 const rows=selectEvents(events.items||[],{codes,keyword:$('keyword').value,mode,day:eventDay})
 const end=eventDay?Date.parse(eventDay+'T09:00:00+08:00'):NaN
 const time=x=>new Date(x).toLocaleString('zh-TW',{timeZone:'Asia/Taipei',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})
 const content=rows.map(x=>{
  const url=eventLink(x.url)
  const note=Number.isFinite(end)?Date.parse(x.published_at)>=end?'截止後發布':Date.parse(x.fetched_at)>=end?'事後取得':'截止前已取得':''
  const source=x.source==='NEWS'?'中央通訊社':x.source
  return [esc(time(x.published_at)),esc(source)+'<br><small>'+esc(x.kind==='announcement'?'公司重大訊息':'財經新聞')+'</small>',
          '<a target="_blank" rel="noopener noreferrer" href="'+esc(url)+'">'+esc(x.title)+'</a><br><small>'+esc(x.codes.join('、'))+' '+esc(note)+'</small>',esc(time(x.fetched_at))]
 })
 const sources=Object.entries(events.sources||{}).map(([name,s])=>{
  const label=name==='NEWS'?'中央通訊社':name
  return esc(label)+' '+esc(s.status||'無紀錄')+(s.updated_at?' · 上次成功 '+esc(time(s.updated_at)):'')+
         (s.error?' · '+esc(s.error):'')
 }).join('　｜　')
 el.innerHTML='<p class="muted">'+(sources||'尚無來源更新紀錄。')+'</p><div class="scroll">'+
  (content.length?table(['發布（台北）','來源','標題與連結','本機擷取'],content):'<p>目前條件沒有可用事件。</p>')+
  '</div><small>最多列出40筆，依發布時間排序。公司代碼及標題關鍵字沿用上方篩選，事件日期以本區輸入為準（台北09:00截止），社群來源與期間條件不影響此區；公告代碼由來源提供，新聞代碼依標題推估，可能漏配或誤配。公告連至官方查詢頁，新聞連至原文。中央通訊社 RSS 僅供個人非商業使用，新聞權利仍屬原權利人。事件不加入情緒指數或回測。</small>'
}
