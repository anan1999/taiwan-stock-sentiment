function emotionExportConfig(raw,codes,names){
 const valid=[...new Set((Array.isArray(codes)?codes:[]).filter(code=>typeof code==='string'&&/^[0-9]{4,6}$/.test(code)&&Object.hasOwn(names||{},code)))].slice(0,20)
 return {schema_version:1,native_enabled:true,scopes:['market',...valid],thresholds:alertSettings(JSON.stringify(raw))}
}
function emotionNativePanel(){
 const el=$('emotion-native'),h=D.emotionAlerts||{},n=h.native||{}
 const states={unchecked:'尚未檢查',ok:'目前未達門檻',attention:'符合情緒觀察門檻',stale_data:'缺少當期成功日報，未送通知',insufficient_data:'歷史或文章數不足，未送通知',monitor_error:'設定、資料或通知紀錄無法驗證'}
 const native={accepted:'Windows已接受通知要求',not_attempted:'尚未送出',disabled:h.native_enabled?'Windows通知已停用':'專案未啟用',failed:'交付失敗',uncertain:'交付結果不確定',unavailable:'此環境無法交付'}
 const kinds={change:'留言情緒變化',buzz:'文章聲量增加',gap:'文章與留言分歧'}
 const t=h.thresholds||{},scopes=Array.isArray(h.scopes)?h.scopes:[]
 const scope=x=>x==='market'?'全市場':/^[0-9]{4,6}$/.test(x)?x:'觀察範圍'
 const events=Array.isArray(h.events)?h.events.slice(-20).reverse():[]
 el.innerHTML='<hr><h3>背景情緒通知</h3><p>最近判斷：'+esc(states[h.status]||states.unchecked)+' · 觀察日 '+esc(h.report_day||'—')+' · 檢查時間 '+esc(h.last_check||'—')+'</p>'+
  '<p>上次交付：'+esc(native[n.status]||native.not_attempted)+' · 交付紀錄時間 '+esc(n.checked_at||'—')+'（可能屬於先前日期或其他範圍）</p>'+
  '<small>此處是產生報表當下的紀錄。每日更新完成後才檢查背景門檻，最新結果可執行 <code>python -B emotion_alerts.py --status</code>；重新產生報表才會更新此區。</small><br>'+
  '<small>只對台北時間目前09:00窗口的成功日報判斷，使用前20個有資料觀察日。全市場與指定股票分別計算，資料不足留空。同一範圍、日期與種類不重送；背景門檻使用本機設定，與瀏覽器內設定分開。Windows接受與通知中心留存不代表橫幅已顯示；電腦須開機且登入。</small>'+
  '<p class="muted">本機門檻：留言變化 '+fmt(t.change)+' 分、聲量 '+fmt(t.buzz)+' 倍、分歧 '+fmt(t.gap)+' 分、至少 '+fmt(t.minArticles)+' 篇、冷卻 '+fmt(t.cooldownHours)+' 小時。</p>'+
  '<div class="scroll">'+table(['範圍','歷史日','當期篇數','文章／留言','門檻結果'],scopes.map(s=>[esc(scope(s.scope)),fmt(s.history_days),fmt(s.current?.articles),signed(s.current?.a)+'／'+signed(s.current?.c),(s.alerts||[]).map(a=>esc(kinds[a.id]||'觀察門檻')+' '+fmt(a.value)+(a.id==='buzz'?'倍':'分')).join('；')||esc(states[s.status]||'資料不足')]))+'</div>'+
  '<p><button id="emotion-export" type="button">匯出背景通知設定</button> <small>包含目前看板門檻、全市場及最多20個有效自選股代號，不包含關鍵字、期間與來源篩選。</small></p>'+
  '<p><small>下載後在專案目錄執行 <code>python -B emotion_alerts.py --configure "設定檔路徑"</code> 才會套用並啟用。匯出不會直接修改電腦排程或送出通知。</small></p><div class="scroll">'+table(['時間','日期','範圍','種類','交付'],events.map(r=>[esc(r.at||'—'),esc(r.day||'—'),esc(scope(r.scope)),esc(kinds[r.id]||'狀態紀錄'),esc(native[r.delivery]||'尚未送出')]))+'</div>'
 $('emotion-export').onclick=()=>{
  const settings=noticeStorage('taiwan_sentiment_alerts_v1',{})
  const config=emotionExportConfig(settings,typeof watchlistCodes==='undefined'?[]:watchlistCodes,D.names)
  const url=URL.createObjectURL(new Blob([JSON.stringify(config,null,2)+'\n'],{type:'application/json'}))
  const link=document.createElement('a');link.href=url;link.download='emotion-notification-settings.json';document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),0)
 }
}
