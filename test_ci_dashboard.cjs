// Execute only the synthetic report produced by ci_fixture.py in this checkout.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const {pathToFileURL} = require('node:url')

const file = path.join(__dirname, '.ci-synthetic', 'dashboard.html')
const html = fs.readFileSync(file, 'utf8')
assert.doesNotMatch(html, /__DATA__|\/\*SIGNALS\*\//)
const payload = html.split('type="application/json">')[1].split('</script>')[0]
const data = JSON.parse(payload)
assert.equal(data.synthetic, true)
assert.ok(data.rows.every(row => row.length === 14 && row[8] === 'synthetic'))
for(const row of Object.values(data.optionSkew?.days||{}))if(row.status==='ok')assert.ok(Math.abs(row.skew_pp-100*(row.put_iv25-row.call_iv25))<1e-9)
const days = [...new Set(data.rows.map(row => row[0]))].sort()
assert.ok(days.length >= 100 && Object.keys(data.market).length >= 100)

function checkDom() {
  const controls = {}
  for (const [, id] of html.split('<script>')[0].matchAll(/ id="([\w-]+)"/g)) {
    controls[id] = {value: '', innerHTML: '', textContent: '', add() {}, append() {},
      firstChild: {}, selectedOptions: [{text: '加權指數'}]}
  }
  for(const key of ['signal','mode','basis','horizon','rule'])controls['family-'+key]={value:''}
  controls['family-count']={textContent:''};controls['family-results']={innerHTML:''}
  controls['emotion-export']={onclick:null}
  controls.data.textContent = payload
  controls['sector-market'].value='twse'
  controls['corporate-period'].value='90'
  controls['total-return-period'].value='90'
  for (const [id, value] of Object.entries({asset: 'TAIEX', signal: 'a', period: '0', scope: 'day'})) {
    controls[id].value = value
  }
  const script = html.split('<script>')[1].split('</script>')[0]
  vm.runInNewContext(script, {URL,document: {getElementById: id => controls[id]}, Option: function() {}},
    {filename: 'synthetic-dashboard.js', timeout: 10000})
  assert.match(controls['family-panel'].innerHTML,/固定清單 432 項/)
  assert.match(controls['family-results'].innerHTML,/1.53e-5/)
  assert.match(controls['family-count'].textContent,/432 \/ 432/)
  controls['family-mode'].value='point_in_time';controls['family-mode'].onchange()
  assert.match(controls['family-count'].textContent,/216 \/ 432/)
  controls['family-mode'].value='';controls['family-mode'].onchange()
  assert.match(controls['health-panel'].innerHTML,/Windows已接受通知要求/)
  assert.match(controls['health-panel'].innerHTML,/歷史回補 · 最近一輪失敗/)
  assert.match(controls['emotion-native'].innerHTML,/符合情緒觀察門檻/)
  assert.match(controls['emotion-native'].innerHTML,/匯出背景通知設定/)
  assert.match(controls['corporate-panel'].innerHTML,/理論權息/)
  assert.match(controls['corporate-panel'].innerHTML,/polyline/)
  assert.ok(controls.headline.textContent.includes(days.at(-1)))
  assert.match(controls.observation.innerHTML, /符合 3 項門檻/)
  assert.match(controls.watchlist.innerHTML, /自選股情緒熱力圖/)
  assert.match(controls.reasonList.innerHTML, /&lt;範例&gt;/)
  assert.match(controls.lens.innerHTML, /模擬甲業/)
  assert.match(controls.patterns.innerHTML, /已映射 12 \/ 12 篇/)
  assert.match(controls['sector-rotation-list'].innerHTML, /成交資料/)
  assert.match(controls['total-return-panel'].innerHTML, /共同資料 90 \/ 90/)
  assert.match(controls['option-skew-panel'].innerHTML, /25Δ賣權IV/)
  assert.match(controls['option-skew-panel'].innerHTML, /期貨中價/)
  controls['total-return-period'].value='20';controls['total-return-period'].onchange()
  assert.match(controls['total-return-panel'].innerHTML, /共同資料 20 \/ 20/)
  controls['total-return-period'].value='90';controls['total-return-period'].onchange()
  assert.match(controls['sector-rotation-list'].innerHTML, /<svg/)
  controls['sector-market'].value='tpex';controls['sector-market'].onchange()
  assert.match(controls['sector-rotation-list'].innerHTML, /上櫃成交資料/)
  controls['sector-market'].value='twse';controls['sector-market'].onchange()
  assert.match(controls.patterns.innerHTML, /排除相同／近似候選後/)
  assert.match(controls.posts.innerHTML, /品質候選/)
  assert.match(controls.insights.innerHTML, /<polyline/)
  assert.match(controls['event-list'].innerHTML,/中央通訊社/)
  assert.match(controls['event-list'].innerHTML,/&lt;範例&gt;/)
  controls['event-mode'].value='saved';controls['event-mode'].onchange()
  assert.match(controls['event-list'].innerHTML,/截止前已取得/)
  assert.doesNotMatch(controls['event-list'].innerHTML,/>合成新聞</)
  controls['event-mode'].value='latest';controls['event-mode'].onchange()
  assert.match(controls.returns.innerHTML, /n=\d+/)
  controls.search.value = 'NO_MATCH'
  controls.search.onchange()
  assert.equal(controls.export.disabled, true)
  assert.equal(controls.observation.innerHTML, '')
  assert.equal(controls.cards.innerHTML, '')
  console.log('Passed synthetic dashboard DOM checks')
}

async function checkBrowser() {
  const {chromium} = require('playwright')
  const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHANNEL || undefined})
  try {
    for (const [width, height] of [[1440, 900], [390, 844]]) {
      const mobile = width < 600
      const page = await browser.newPage({viewport: {width, height}, isMobile: mobile, hasTouch: mobile,
        offline: true, serviceWorkers: 'block'})
      page.setDefaultTimeout(10000)
      const errors = []
      page.on('pageerror', error => errors.push(error.message))
      page.on('request', request => {
        if (/^https?:/.test(request.url())) errors.push('Unexpected network request')
      })
      await page.goto(pathToFileURL(file).href)
      assert.deepEqual(errors, [])
      assert.match(await page.innerText('#stamp'), /synthetic/)
      assert.match(await page.innerText('#corporate-panel'),/理論權息/)
      await page.selectOption('#corporate-period','20')
      assert.equal(await page.locator('#corporate-panel polyline').count(),2)
      await page.selectOption('#corporate-period','250')
      assert.match(await page.innerText('#corporate-panel'),/行情不足/)
      await page.selectOption('#corporate-period','90')
      await page.fill('[data-alert-key="change"]','25')
      await page.dispatchEvent('[data-alert-key="change"]','change')
      const [configDownload]=await Promise.all([page.waitForEvent('download'),page.click('#emotion-export')])
      const exported=JSON.parse(fs.readFileSync(await configDownload.path(),'utf8'))
      assert.equal(exported.schema_version,1)
      assert.equal(exported.native_enabled,true)
      assert.deepEqual(exported.scopes,['market'])
      assert.equal(exported.thresholds.change,25)
      assert.doesNotMatch(JSON.stringify(exported),/synthetic|合成|SECRET/)
      await page.fill('[data-alert-key="change"]','15')
      await page.dispatchEvent('[data-alert-key="change"]','change')
      assert.match(await page.innerText('#family-panel'),/固定清單 432 項/)
      await page.selectOption('#family-mode','point_in_time')
      assert.match(await page.innerText('#family-count'),/216 \/ 432/)
      await page.selectOption('#family-signal','c')
      assert.match(await page.innerText('#family-count'),/24 \/ 432/)
      await page.selectOption('#family-signal','')
      await page.selectOption('#family-mode','')
      assert.match(await page.innerText('#health-panel'),/Windows已接受通知要求/)
      assert.match(await page.innerText('#health-panel'),/不代表你已在螢幕看到/)
      assert.match(await page.innerText('#observation'), /符合 3 項門檻/)
      await page.selectOption('#event-mode','saved')
      assert.match(await page.innerText('#event-list'),/合成事件/)
      assert.doesNotMatch(await page.innerText('#event-list'),/合成新聞/)
      await page.fill('#keyword','合成事件')
      await page.press('#keyword','Enter')
      assert.match(await page.innerText('#event-list'),/合成事件/)
      await page.fill('#keyword','')
      await page.press('#keyword','Enter')
      await page.selectOption('#event-mode','latest')
      assert.ok(await page.isVisible('#plot svg.chart'))
      assert.match(await page.innerText('#option-skew-panel'), /25Δ賣權IV/)
      await page.locator('#option-skew-panel details').first().locator('summary').click()
      assert.ok(await page.locator('#option-skew-panel table').count())
      assert.match(await page.innerText('#total-return-panel'), /共同資料 90 \/ 90/)
      await page.selectOption('#total-return-period','20')
      assert.match(await page.innerText('#total-return-panel'), /共同資料 20 \/ 20/)
      assert.equal(await page.locator('#total-return-panel svg').count(),1)
      await page.selectOption('#total-return-period','90')
      assert.match(await page.innerText('#sector-rotation-list'), /上市成交資料/)
      await page.selectOption('#sector-market','tpex')
      assert.match(await page.innerText('#sector-rotation-list'), /上櫃成交資料/)
      assert.ok(await page.locator('#sector-rotation-list svg').count())
      await page.selectOption('#sector-market','twse')
      assert.match(await page.innerText('#patterns'), /已映射/)
      assert.match(await page.innerText('#patterns'), /不是機器人|不代表機器人/)
      await page.fill('#watchlist-code', 'T001')
      await page.click('#watchlist button[type="submit"]')
      const cells = page.locator('[data-watch-code="T001"]')
      assert.equal(await cells.count(), 20)
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
        'Page must fit the ' + width + 'px viewport with the heatmap open')
      await page.reload()
      assert.equal(await cells.count(), 20)
      assert.match(await page.innerText('#observation'), /本次新增 0 筆/)
      await cells.first().click()
      assert.equal(await page.inputValue('#search'), 'T001')
      assert.ok((await page.innerText('#headline')).includes(days.at(-20)))
      assert.doesNotMatch(await page.innerText('#posts'), /合成乙/)
      await page.click('[data-watch-remove="T001"]')
      assert.equal(await cells.count(), 0)
      await page.click('#reset')
      await page.selectOption('#period', '7')
      assert.match(await page.innerText('#coverage'), /^7 個觀察日/)
      assert.deepEqual(errors, [])
      await page.close()
      console.log('Passed Chromium synthetic dashboard checks at ' + width + 'x' + height)
    }
  } finally {
    await browser.close()
  }
}

if (process.argv.includes('--browser')) {
  checkBrowser().catch(error => { console.error(error); process.exitCode = 1 })
} else {
  checkDom()
}
