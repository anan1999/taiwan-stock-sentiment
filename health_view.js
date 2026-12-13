// Operational status is independent of the selected historical observation day.
function healthPanel(){
 const el=$('health-panel'),h=D.health||{},status={unchecked:'尚未檢查',ok:'目前檢查未發現異常',attention:'需要留意',state_invalid:'狀態紀錄無法驗證',monitor_error:'監看程式異常'}
 const native={disabled:h.native_enabled?'Windows通知已停用':'專案未啟用通知',not_attempted:'尚無通知送出紀錄',accepted:'Windows已接受通知要求',failed:'送出失敗',uncertain:'送出結果不確定',unavailable:'此環境無法送出'}
 const jobs={snapshot:'社群快照',daily:'每日日報',backfill:'歷史回補'}
 const kinds={job_failure:'最近一輪失敗',job_stuck:'逾時尚無完成紀錄',snapshot_stale:'缺少近期快照紀錄',daily_stale:'缺少應完成日報',state_invalid:'狀態紀錄無法驗證',job_recovered:'這一輪已正常結束'}
 const label=r=>esc(jobs[r?.job]||'監看程式')+' · '+esc(kinds[r?.kind]||'狀態紀錄')
 const issues=Array.isArray(h.issues)?h.issues:[],events=Array.isArray(h.events)?h.events.slice(-30).reverse():[]
 el.innerHTML='<p><b>'+esc(status[h.status]||status.unchecked)+'</b> · 最近檢查 '+esc(h.last_check||'—')+'</p>'+
  '<p>本機通知：'+esc(native[h.native?.status]||native.not_attempted)+(h.native?.history_match?'（已比對本程式的通知中心紀錄）':'')+'</p>'+
  '<small>這是報表產生時的執行狀態快照，不隨歷史觀察日切換；重新產生報表才會更新。Windows接受或通知中心留存不代表你已在螢幕看到，畫面顯示尚未驗證。電腦須開機且使用者登入。</small>'+
  (issues.length?'<div class="notice">'+issues.map(label).join('<br>')+'</div>':'<p>目前無列出的異常；尚未檢查時不代表更新正常。</p>')+
  '<details><summary>近期監看紀錄 · '+events.length+' 筆</summary><div class="scroll">'+table(['時間','工作狀態','通知回執'],events.map(r=>[esc(r.at||'—'),label(r),esc(native[r.delivery]||'未送出')]))+'</div><small>恢復只表示最近一輪正常結束，不表示歷史缺口已補齊。</small></details>'
}
