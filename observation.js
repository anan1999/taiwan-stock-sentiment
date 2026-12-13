// Deterministic alerts from observed data. No background network or model calls.
function alertSettings(raw){
 const defaults={change:15,buzz:2,gap:20,minArticles:5,cooldownHours:24}
 try{
  const parsed=JSON.parse(raw)
  for(const k of Object.keys(defaults)){
   const v=parsed?.[k]
   if(Number.isFinite(v)&&v>0&&v<=(k==='cooldownHours'?720:200))defaults[k]=v
  }
 }catch{}
 return defaults
}
function observationAlerts(current,history,settings){
 if(!current||history.length<5||current.articles<settings.minArticles)return []
 const result=[]
 const prior=history.map(x=>x.c).filter(Number.isFinite)
 if(prior.length>=5&&Number.isFinite(current.c)){
  const change=current.c-avg(prior)
  if(Math.abs(change)>=settings.change)result.push({id:'change',label:'留言情緒變化',value:change,unit:'分'})
 }
 const volume=avg(history.map(x=>x.articles))
 if(volume>0&&current.articles>=volume+5&&current.articles/volume>=settings.buzz){
  result.push({id:'buzz',label:'文章聲量增加',value:current.articles/volume,unit:'倍'})
 }
 if(Number.isFinite(current.c)&&Number.isFinite(current.a)&&sum(current.ct||[])>=5&&sum(current.at||[])>=5){
  const gap=current.c-current.a
  if(Math.abs(gap)>=settings.gap)result.push({id:'gap',label:'文章與留言分歧',value:gap,unit:'分'})
 }
 return result
}
const noticeMemory=new Map()
let observationSuppress=false
function noticeStorage(key,fallback){
 try{return JSON.parse(noticeMemory.has(key)?noticeMemory.get(key):localStorage.getItem(key))??fallback}catch{
  try{return JSON.parse(noticeMemory.get(key))??fallback}catch{return fallback}
 }
}
function saveNotice(key,value){
 noticeMemory.set(key,JSON.stringify(value))
 try{localStorage.setItem(key,JSON.stringify(value))}catch{}
}
function observationPanel(){
 const el=$('observation')
 if(!selected){el.innerHTML='';return}
 const key='taiwan_sentiment_alerts_v1'
 const config=alertSettings(JSON.stringify(noticeStorage(key,{})))
 const i=days.indexOf(selected),s=series.get(selected)
 const history=days.slice(Math.max(0,i-20),i).map(d=>series.get(d))
 const alerts=observationAlerts(s,history,config)
 const search=$('search').value.trim()
 const code=search.split(' ')[0]
 const normalized=Object.hasOwn(D.names,code)?code:search
 const scope=[$('source').value,normalized,$('keyword').value.trim().toUpperCase(),$('period').value,$('asset').value]
 const scopeKey=JSON.stringify(scope)
 let log=noticeStorage('taiwan_sentiment_alert_history_v1',[])
 if(!Array.isArray(log))log=[]
 log=log.filter(x=>x&&typeof x.id==='string'&&typeof x.scope==='string'&&Number.isFinite(x.time)&&typeof x.day==='string').slice(-100)
 let newCount=0
 if(selected===last&&!observationSuppress){
  const now=Date.now()
  for(const a of alerts){
   const prior=log.filter(x=>x.scope===scopeKey&&x.id===a.id)
   if(prior.some(x=>x.day===selected)||prior.some(x=>now-x.time<config.cooldownHours*3600000))continue
   log.push({id:a.id,scope:scopeKey,day:selected,time:now})
   newCount++
  }
  saveNotice('taiwan_sentiment_alert_history_v1',log.slice(-100))
 }
 const field=(k,label)=>'<label>'+label+' <input style="width:72px" type="number" min="0.1" step="0.1" data-alert-key="'+k+'" value="'+config[k]+'"></label>'
 const flag=history.length<5||s.articles<config.minArticles?'目前歷史或文章數不足，暫不判斷異常。':alerts.length?'符合 '+alerts.length+' 項門檻。':'未達設定的異常門檻。'
 const title=$('search').value||'全市場'
 const source=$('source').value||'所有已接來源'
 const daily='<h2>數據日報 · '+esc(title)+'</h2><p>'+esc(selected)+' 觀察日，'+esc(source)+'，共 '+fmt(s.articles)+' 篇、'+fmt(s.n)+' 則截止前留言。</p><p>文章情緒 '+signed(s.a)+'，留言情緒 '+signed(s.c)+'，FinBERT 標題語氣 '+signed(s.ai)+'。</p><p>實驗恐貪 '+fmt(s.fg)+'，可判讀多空 '+fmt(s.v[0]+s.v[1])+' 則。'+(s.closeDay?'所選行情最近前收為 '+esc(s.closeDay)+'。':'尚無所選行情的前收資料。')+'</p><small>每項數字來自目前篩選後的快照統計，可在下方文章與回測核對。這段日報由規則組句，語氣欄位使用本機模型；不解釋未提供的事件因果。</small>'
 el.innerHTML='<div class="split"><section>'+daily+'</section><section><h2>本機異常提示</h2><div class="tools">'+field('change','留言變化（分）')+field('buzz','聲量（倍）')+field('gap','分歧（分）')+field('minArticles','最低篇數')+field('cooldownHours','冷卻（時）')+'</div><p>'+flag+'</p>'+alerts.map(a=>'<p><b>'+a.label+'</b> '+signed(a.value,a.unit)+'</p>').join('')+'<small>前20個有資料觀察日中至少5日可用才判斷。同一篩選、日期、種類不重複登記，冷卻期 '+config.cooldownHours+' 小時。本次新增 '+newCount+' 筆。此處僅在開啟報表時判斷；背景通知另依本機設定與當期成功日報檢查。</small></section></div>'
 el.onchange=e=>{
  const name=e.target.dataset.alertKey
  if(!Object.hasOwn(config,name))return
  const next=alertSettings(JSON.stringify({...config,[name]:Number(e.target.value)}))
  if(next[name]===config[name])return
  Object.assign(config,next)
  saveNotice(key,next);observationPanel()
 }
}
