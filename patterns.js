// Retrospective content-quality candidates; scoring and backtests stay unchanged.
const patternLabels={exact_duplicate:'相同內容',near_duplicate:'近似內容',rapid_posts:'短時多篇',shared_burst:'相似內容集中出現'}
function patternStats(allRows,scope,report){
 if(report?.schema_version!==1||!Array.isArray(report.checked_rows))return null
 const index=new Map(allRows.map((r,i)=>[r,String(i)])),checked=new Set(report.checked_rows)
 const counts=Object.fromEntries(Object.keys(patternLabels).map(k=>[k,0]))
 let covered=0,flagged=0,removed=0
 const original=[0,0,0,0],retained=[0,0,0,0]
 for(const row of scope){
  const i=index.get(row),flags=checked.has(i)&&Array.isArray(report.rows?.[i])?report.rows[i].filter(k=>Object.hasOwn(patternLabels,k)):[]
  const unique=new Set(flags)
  if(checked.has(i))covered++
  if(unique.size)flagged++
  for(const key of unique)counts[key]++
  const drop=unique.has('exact_duplicate')||unique.has('near_duplicate')
  if(drop)removed++
  for(let k=0;k<4;k++){original[k]+=row[3][k];if(!drop)retained[k]+=row[3][k]}
 }
 const score=a=>{const n=a.reduce((x,y)=>x+y,0);return n?100*(2*a[0]/n-1):null}
 return {total:scope.length,covered,flagged,removed,retained:scope.length-removed,counts,
         originalScore:score(original),retainedScore:score(retained)}
}
function patternFlags(row){
 const i=D.rows.indexOf(row),raw=D.patterns?.rows?.[String(i)]
 return Array.isArray(raw)?[...new Set(raw.filter(k=>Object.hasOwn(patternLabels,k)))]:[]
}
function patternBadges(row){
 const labels=patternFlags(row).map(k=>patternLabels[k])
 return labels.length?'<br><small class="muted">品質候選：'+esc(labels.join('、'))+'</small>':''
}
function patternsPanel(){
 const el=$('patterns')
 if(!selected){el.innerHTML='';return}
 const scope=rows.filter(r=>r[0]===selected),report=D.patterns,s=patternStats(D.rows,scope,report)
 if(!s){el.innerHTML='<section><h2>內容品質觀察</h2><p>尚未執行內容品質分析。</p></section>';return}
 const limits=report.limits||{},warn=[]
 if(limits.near_truncated)warn.push('近似比對已達上限，結果不完整')
 if(limits.source_unreadable_files)warn.push('有無法讀取的來源檔')
 if(limits.unmatched_dashboard_rows||limits.unsupported_dashboard_rows)warn.push('部分看板文章未涵蓋')
 const tableRows=Object.entries(patternLabels).map(([k,label])=>[esc(label),fmt(s.counts[k])+' 篇'])
 el.innerHTML='<section><h2>內容品質觀察</h2><p>'+esc(selected)+' · 已映射 '+fmt(s.covered)+' / '+fmt(s.total)+' 篇，'+fmt(s.flagged)+' 篇含候選標記。</p>'+
  (warn.length?'<p class="notice">'+esc(warn.join('；'))+'</p>':'')+
  '<div class="split"><div class="scroll">'+table(['候選線索','本日篇數'],tableRows)+'</div><div><p>原始文章情緒 '+signed(s.originalScore)+'</p>'+
  '<p>排除相同／近似候選後 '+signed(s.retainedScore)+' · 剩 '+fmt(s.retained)+' 篇</p><small>僅作敏感度比較，候選群全部暫時移除，並非保留代表文章的去重估計；未涵蓋文章仍保留。主指數、提示及回測維持原始資料。</small></div></div>'+
  '<p class="muted">全庫限制：缺少作者資訊 '+fmt(limits.missing_authors||0)+' 篇、時間無法核對 '+fmt(limits.invalid_timestamps||0)+' 篇、過長未做近似比對 '+fmt(limits.near_excluded_long||0)+' 篇、未達正文長度 '+fmt(report.counts?.short_posts||0)+' 篇、復原來源檔 '+fmt(limits.source_recovered_files||0)+' 份、來源無效列 '+fmt(limits.source_invalid_rows||0)+' 筆。</p>'+
  '<small>相同與近似內容可能來自新聞轉貼、引用或正常討論。短時多篇與相似內容集中出現只是人工核對候選，不代表機器人或操縱。全庫事後比對含後來的文章，沒有當時可得保證；映射成功也不代表每種檢查都有足夠資料。未標記不代表已排除異常。熱門討論會顯示候選標籤。</small></section>'
}
