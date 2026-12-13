const WATCHLIST_KEY = 'taiwan_sentiment_watchlist_v1'
const WATCHLIST_LIMIT = 20
let watchlistCodes

function parseWatchlist(raw, names) {
    let items
    try {
        items = JSON.parse(raw)
    } catch {
        return []
    }
    if (!Array.isArray(items)) return []

    const codes = new Set()
    for (const item of items) {
        if (typeof item !== 'string') continue
        const code = item.trim().toUpperCase()
        if (code && Object.hasOwn(names, code)) codes.add(code)
        if (codes.size === WATCHLIST_LIMIT) break
    }
    return [...codes]
}

function buildWatchHeatmap(rows, codes, limit = 20) {
    const dates = [...new Set(rows.map(row => row[0]))].sort()
    const recent = limit > 0 ? dates.slice(-limit) : []
    const included = new Set(recent)
    const tracked = [...new Set(codes)].slice(0, WATCHLIST_LIMIT)
    const cells = Object.fromEntries(tracked.map(code => [code, Object.fromEntries(
        recent.map(day => [day, { score: null, count: 0, mentions: 0 }])
    )]))
    if (!tracked.length) return { dates: recent, cells }

    for (const row of rows) {
        const [day, , mentioned] = row
        if (!included.has(day)) continue
        for (const code of new Set(mentioned)) {
            if (!Object.hasOwn(cells, code)) continue
            const cell = cells[code][day]
            cell.mentions += 1
            const aspects = row[11]
            const score = aspects && Object.hasOwn(aspects, code) ? aspects[code] : null
            if (!Number.isFinite(score)) continue
            cell.score = (cell.score ?? 0) + score
            cell.count += 1
        }
    }

    for (const byDay of Object.values(cells)) {
        for (const cell of Object.values(byDay)) {
            if (cell.count) cell.score /= cell.count
        }
    }
    return { dates: recent, cells }
}

function watchlistView() {
    const root = $('watchlist')
    if (!root) return
    if (!watchlistCodes) {
        try {
            watchlistCodes = parseWatchlist(localStorage.getItem(WATCHLIST_KEY), D.names)
        } catch {
            watchlistCodes = []
        }
    }

    const { dates, cells } = buildWatchHeatmap(D.rows, watchlistCodes)
    const grid = watchlistCodes.length ? '<div class="scroll" tabindex="0" aria-label="個股情緒熱力圖">' +
        table(['自選股', ...dates.map(day => '<time datetime="' + esc(day) + '">' + esc(day) + '</time>')],
            watchlistCodes.map(code => {
                const name = esc(code + ' ' + D.names[code])
                const remove = '<button type="button" data-watch-remove="' + esc(code) +
                    '" aria-label="移除 ' + name + '" style="padding:2px 6px">移除</button>'
                return [name + '　' + remove, ...dates.map(day => {
                    const { score, count, mentions } = cells[code][day]
                    const label = esc(day + ' ' + code + ' ' + D.names[code] + '，分數 ' + fmt(score) +
                        '，可歸屬 ' + fmt(count) + ' 篇，提及 ' + fmt(mentions) + ' 篇')
                    if (!mentions) return '<span title="' + label + '" aria-label="' + label + '">—</span>'
                    const shade = score == null ? '#f2f5f4' : score === 0 ? '#fbf2da' :
                        (score > 0 ? 'rgba(197,73,51,' : 'rgba(8,120,96,') +
                        (0.1 + 0.18 * Math.min(1, Math.abs(score) / 100)) + ')'
                    return '<button type="button" data-watch-code="' + esc(code) + '" data-watch-date="' +
                        esc(day) + '" title="' + label + '" aria-label="' + label +
                        '" style="min-width:72px;padding:5px;background:' + shade + ';color:inherit">' +
                        signed(score) + '</button>'
                })]
            })) + '</div>' : '<p class="muted">自選股清單目前是空的。輸入股票代號即可開始追蹤。</p>'

    root.innerHTML = '<h2>自選股情緒熱力圖</h2>' +
        '<form class="flex" style="justify-content:flex-start;margin:8px 0">' +
        '<label for="watchlist-code">股票代號</label><input id="watchlist-code" list="codes" size="13" autocomplete="off">' +
        '<button type="submit">新增</button><small>' + watchlistCodes.length + ' / ' + WATCHLIST_LIMIT + '</small></form>' +
        '<div id="watchlist-message" class="muted" role="status"></div>' +
        (watchlistCodes.length ? '<p><small>最近 ' + dates.length + ' 個觀察日。紅色為正向，綠色為負向，黃色為零。' +
            '— 表示當日沒有可歸屬的分數。點選有提及的格子可切換個股與觀察日。</small></p>' : '') + grid

    function save(message) {
        try {
            localStorage.setItem(WATCHLIST_KEY, JSON.stringify(watchlistCodes))
        } catch {
            message += ' 此瀏覽器無法儲存清單，內容只會保留在本頁。'
        }
        watchlistView()
        $('watchlist-message').textContent = message
        $('watchlist-code').focus()
    }

    root.onsubmit = event => {
        event.preventDefault()
        const code = $('watchlist-code').value.trim().split(/\s+/, 1)[0].toUpperCase()
        const status = $('watchlist-message')
        if (!code || !Object.hasOwn(D.names, code)) {
            status.textContent = '請輸入可辨識的股票代號。'
        } else if (watchlistCodes.includes(code)) {
            status.textContent = '清單已包含 ' + code + '。'
        } else if (watchlistCodes.length >= WATCHLIST_LIMIT) {
            status.textContent = '清單已滿，移除一檔後即可新增。'
        } else {
            watchlistCodes.push(code)
            save('已新增 ' + code + '。')
        }
    }

    root.onclick = event => {
        const button = event.target.closest('button')
        if (!button) return
        const { watchRemove, watchCode, watchDate } = button.dataset
        if (watchRemove) {
            watchlistCodes = watchlistCodes.filter(code => code !== watchRemove)
            save('已移除 ' + watchRemove + '。')
        } else if (watchCode && watchDate) {
            $('search').value = watchCode
            render(watchDate, true)
            const resetFilters = !series.has(watchDate)
            if (resetFilters) {
                for (const id of ['source', 'keyword']) $(id).value = ''
                $('period').value = '0'
                render(watchDate, true)
            }
            if (series.has(watchDate)) {
                selected = watchDate
                detail()
                $('watchlist-message').textContent = '已切換至 ' + watchCode + ' 的 ' + watchDate + ' 觀察資料。' +
                    (resetFilters ? ' 已清除來源、標題與期間篩選。' : '')
            }
        }
    }
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = { parseWatchlist, buildWatchHeatmap, watchlistView }
}
