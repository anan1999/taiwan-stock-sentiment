// Fixed retrospective research snapshot; never select a strategy for live alerts.
function familyP(value){return Number.isFinite(value)?(value<.0001?value.toExponential(2):value.toFixed(4)):'—'}
let familySnapshot=null
function familyPanel(){
 const el=$('family-panel'),data=D.researchFamily||{},summary=data.summary||{}
 if(familySnapshot===D.researchFamily&&el.innerHTML)return
 familySnapshot=D.researchFamily
 if(!['available','stale'].includes(data.status)){el.innerHTML='<p>'+esc(data.status==='invalid'?'研究結果或清單驗證失敗，未顯示數值。':'尚未執行固定清單研究。')+'</p>';return}
 const signals={a:'文章情緒',c:'留言情緒',ai:'FinBERT標題',stance:'留言多空',center:'恐貪減50',aspect:'個股子句',vix:'VIX排名',pc:'成交量P/C排名',oi:'未平倉P/C排名'}
 const modes={point_in_time:'嚴格時點',exploratory:'探索'},bases={price:'價格指數',total_return:'官方報酬指數'}
 const rules={fixed_m20:'固定−20',fixed_0:'固定0',fixed_20:'固定20',walkforward:'訓練期選門檻'}
 const reasons={insufficient_prices:'價格日曆不足',unavailable_signal:'缺可驗證訊號',no_eligible_data:'沒有合格訊號',insufficient_history:'訓練歷史不足',insufficient_effective_data:'有效資料不足'}
 const choices=[['signal',signals],['mode',modes],['basis',bases],['horizon',{'1':'1日','5':'5日','20':'20日'}],['rule',rules]]
 const filters=choices.map(([key,labels])=>'<label>'+({signal:'訊號',mode:'資格',basis:'口徑',horizon:'持有期',rule:'門檻'})[key]+' <select id="family-'+key+'" aria-label="研究'+key+'"><option value="">全部</option>'+Object.entries(labels).map(([k,v])=>'<option value="'+esc(k)+'">'+esc(v)+'</option>').join('')+'</select></label>').join(' ')
 el.innerHTML=(data.status==='stale'?'<p class="notice">資料或程式已變更，以下是前次研究快照；尚未重新執行。</p>':'')+
  '<p>固定清單 '+fmt(summary.planned)+' 項 · 可檢定 '+fmt(summary.tested)+' · 無法檢定 '+fmt(summary.untestable)+' · Holm拒絕 '+fmt(summary.holm_rejections)+' · BY拒絕 '+fmt(summary.by_rejections)+'</p>'+
  '<p class="muted">研究截止 '+esc(data.as_of)+' · 共同風險期間 '+esc(data.risk_window_start||'—')+' 至 '+esc(data.risk_window_end||'—')+'</p>'+
  '<small>目前九訊號 × 兩種資格 × 兩種指數 × 三持有期 × 四門檻規則，共432項。固定回顧比較，並非歷史結果揭露前的事前註冊；不涵蓋未登記的過往實驗。篩選只改顯示，校正分母仍為432，不隨主看板日期／個股重算。</small>'+
  '<div class="tools" style="margin-top:12px">'+filters+'</div><p id="family-count"></p><div class="scroll" id="family-results"></div>'+
  '<small>雙尾檢定衡量相對基準的每日淨報酬差，可代表落後，不表示策略有利。Holm與BY分別校正家族錯誤率及假發現率，仍受區塊重抽樣假設與65,535次抽樣誤差限制。無法檢定項目以1計入校正、畫面留空，不能視為通過。非零日數不等於獨立樣本數。指數非可直接成交商品、成本為假設；模型歷史版本與個股權息仍未驗證。結果不加入即時分數與警示。</small>'
 const draw=()=>{
  const rows=data.members.filter(r=>choices.every(([key])=>!$('family-'+key).value||String(r[key])===$('family-'+key).value))
  $('family-count').textContent='顯示 '+rows.length+' / '+summary.planned+' 項；全部清單的校正不變。'
  const pct=v=>Number.isFinite(v)?signed(100*v,'%'):'—'
  $('family-results').innerHTML=table(['訊號','資格／口徑','持有／規則','交易','策略淨報酬','基準淨報酬','每日差均值','原始p','Holm p','BY q','狀態'],rows.map(r=>[
   esc(signals[r.signal]),esc(modes[r.mode]+'／'+bases[r.basis]),esc(r.horizon+'日／'+rules[r.rule]),fmt(r.trades),pct(r.net),pct(r.benchmark),Number.isFinite(r.mean_excess)?(100*r.mean_excess).toFixed(4)+'%':'—',familyP(r.raw_p),familyP(r.holm_p),familyP(r.by_q),esc(r.status==='tested'?'已計算檢定':reasons[r.reason]||'無法檢定')]))
 }
 choices.forEach(([key])=>{$('family-'+key).onchange=draw});draw()
}
