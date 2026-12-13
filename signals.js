// Calculations use observations strictly before the selected report for baselines.
function percentile(value,base){
 const clean=base.filter(Number.isFinite)
 if(!Number.isFinite(value)||clean.length<5)return null
 return 100*(clean.filter(x=>x<value).length+0.5*clean.filter(x=>x===value).length)/clean.length
}
function features(s,list){
 const v=[0,0,0,0],tones=[]
 for(const r of list){
  if(r[9])r[9].forEach((x,i)=>v[i]+=x)
  if(Number.isFinite(r[10]))tones.push(r[10])
 }
 const classified=v[0]+v[1]
 return Object.assign(s,{v,ai:avg(tones),aiN:tones.length,
  stance:classified?100*(v[0]-v[1])/classified:null,
  split:classified?200*Math.min(v[0],v[1])/classified:null})
}
function deriveSignals(series,days,dates,prices){
 for(let i=0;i<days.length;i++){
  const day=days[i],s=series.get(day),prev=days.slice(Math.max(0,i-20),i).map(d=>series.get(d))
  let j=dates.findLastIndex(d=>d<day),old=dates[j-5],now=dates[j]
  if(!now || Date.parse(day)-Date.parse(now)>12*dayms)now=undefined
  s.closeDay=now
  s.momentum=prices[old]&&prices[now]&&Date.parse(now)-Date.parse(old)<=16*dayms?100*(prices[now][0]/prices[old][0]-1):null
  s.parts=['a','c','ai','stance','momentum'].map(k=>percentile(s[k],prev.map(p=>p[k])))
  s.fg=s.parts.every(Number.isFinite)&&s.articles>=3&&s.v[0]+s.v[1]>=5?avg(s.parts):null
  s.center=s.fg==null?null:s.fg-50
  const base=prev.map(p=>p.c).filter(Number.isFinite)
  s.shift=base.length>=5&&s.c!=null?s.c-avg(base):null
  s.div=s.shift==null||s.momentum==null?'資料不足':
    Math.abs(s.shift)<5||Math.abs(s.momentum)<1?'變化未達門檻':
    s.shift*s.momentum>=0?'同方向':s.shift>0?'價跌、留言轉暖':'價漲、留言轉冷'
 }
}
function spikes(today,history){
 if(history.length<5)return []
 const shares=history.map(list=>{
  const values=new Map()
  for(let r of list)for(let k of r[2])values.set(k,(values.get(k)||0)+1/list.length)
  return values
 })
 return [...group(today,r=>r[2])].filter(([k,v])=>v.length>=2).map(([k,v])=>{
  const prior=shares.map(m=>m.get(k)||0),base=avg(prior),share=v.length/today.length
  const sigma=Math.sqrt(avg(prior.map(x=>(x-base)**2)))
  return {k,n:v.length,base,share,delta:share-base,alert:v.length>=3&&share-base>=Math.max(0.05,2*sigma)}
 }).sort((a,b)=>Number(b.alert)-Number(a.alert)||b.delta-a.delta)
}
function research(){
 const el=$('research')
 if(!selected){el.innerHTML='';return}
 const s=series.get(selected),i=days.indexOf(selected),hist=days.slice(Math.max(0,i-20),i)
 const byDay=group(rows,r=>[r[0]]),today=byDay.get(selected)
 const names=['文章用詞','留言用詞','標題語氣','多空表態','五日動能']
 const level=s.fg==null?'樣本不足':s.fg<20?'極度恐懼':s.fg<40?'恐懼':s.fg<=60?'中性':s.fg<=80?'貪婪':'極度貪婪'
 const v=s.v,known=v[0]+v[1]
 const scores=s.parts.map((x,j)=>'<div class="meter"><span>'+names[j]+'</span><div><i style="width:'+(x||0)+'%"></i></div><b>'+fmt(x)+'</b></div>').join('')
 const alternative=s.fg==null?null:avg(s.parts.filter((_,i)=>i!==3))
 const coverage=s.n?100*known/s.n:null
 const data=D.flows[s.closeDay]
 const money=x=>signed(x/1e8,' 億')
 const flows=data?table(['市場項目','淨額／餘額','表列日增減'],[
  ['外資及陸資',money(data[0]),'—'],['投信',money(data[1]),'—'],['自營商',money(data[2]),'—'],
  ['融資',fmt(data[3]/1e8)+' 億',money(data[4])],['融券',fmt(data[5])+' 單位',signed(data[6])]]):'<p>此交易日尚無已核對的籌碼資料。</p>'
 const movers=spikes(today,hist.map(d=>byDay.get(d))).slice(0,8)
 const buzz=movers.length?table(['股票','篇數','當日占比','較均值'],movers.map(m=>[
  '<button class="link" data-code="'+esc(m.k)+'">'+esc(m.k+' '+D.names[m.k])+'</button>'+(m.alert?' <b class="up">異常</b>':''),
  m.n,fmt(m.share*100)+'%',signed(100*m.delta,' pp')])):'<p>需要至少 5 個歷史觀察日及當日提及 2 篇以上的股票。</p>'
 const sources=[...group(today,r=>[r[8]])].map(([k,list])=>{
  const a=aggregate(list)
  return [esc(k),a.articles,a.n,signed(a.a),signed(a.c),signed(a.stance)]
 })
 const history=days.slice(Math.max(0,i-19),i+1).reverse().map(d=>{
  const h=series.get(d)
  return ['<button class="link" data-day="'+d+'">'+d+'</button>',fmt(h.fg),signed(h.ai),signed(h.stance),fmt(h.split),signed(h.momentum,'%'),h.div]
 })
 el.innerHTML=`<div class="researchGrid"><section class="gauge"><h2>恐懼與貪婪　<small>實驗指標 · 0–100</small></h2>
 <div class="flex"><b class="big">${s.fg==null?'—':s.fg.toFixed(1)}</b><b>${level}</b></div>
 <div class="scale">${s.fg==null?'':'<i style="left:'+s.fg+'%"></i>'}</div>
 <div class="flex"><small>恐懼</small><small>貪婪</small></div>${scores}
 <small>相較前 ${hist.length} 個觀察日的百分位，各占 20%。依目前篩選及行情標的重算。<br>移除多空項，四項等權為 ${fmt(alternative)}。</small></section>
 <section><h2>標題與留言立場</h2><p>FinBERT 標題語氣　${signed(s.ai)}　<small>${s.aiN} 篇</small></p>
 <p>偏多 ${fmt(v[0])}　偏空 ${fmt(v[1])}　分歧度 ${fmt(s.split)}</p>
 <div class="bar"><i style="width:${100*v[0]/(known||1)}%;background:#cf6447"></i><i style="flex:1;background:${known?'#147b71':'#ddd'}"></i></div>
 <small>多空可判讀 ${fmt(known)}／${fmt(s.n)} 則（${coverage==null?"—":fmt(coverage)+"%"}）。疑似反串或戲謔 ${fmt(v[3])}，其他未分類 ${fmt(v[2])}。</small>
 ${coverage!=null&&coverage<5?'<p class="notice">明確表態不足 5%，僅代表少數留言。</p>':''}
 <hr><h2>${s.div}</h2><p>${esc($('asset').selectedOptions[0].text)} 五日報酬 ${signed(s.momentum,'%')}<br>留言相對均值 ${signed(s.shift,' 分')}</p><small>比較前收與五個交易日前收盤。門檻為 1% 及 5 分。</small></section>
 <section><h2>上市市場籌碼　<small>${s.closeDay||'—'}</small></h2><div class="scroll">${flows}</div><small>全市場，單位為新台幣或交易單位。信用交易增減採當日表列前日餘額差。</small></section></div>
 <div class="split"><section><h2>來源對照 · 當日</h2><div class="scroll">${table(['來源','篇數','留言','文章','留言分','多空'],sources)}</div>
 <small>${sources.length<2?'此篩選只有一個來源，無法做跨站比較。':''} 分數由本機自行計算，YouTube 每筆為一部影片的留言集合。YouTube 與 Threads 的合成標題不列入模型。</small>
 <details><summary>最近 20 個觀察日 · 點日期切換</summary><div class="scroll">${table(['日期','恐貪','標題','多空','分歧','動能','背離'],history)}</div></details></section>
 <section><h2>個股聲量異常</h2><div class="scroll">${buzz}</div><small>比較當日文章占比與歷史均值。至少 3 篇，增加達 5 個百分點及 2 個標準差才標記。個股篩選會影響分母。</small></section></div>`
}

