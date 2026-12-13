'use strict'
// Synthetic titles only, rendered by the production workbench in a fresh browser.
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const { mkdtempSync, readFileSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { join } = require('node:path')
const { chromium } = require('playwright')
const source = [
  'import sys',
  'from annotation_workbench import render_html,dataset_hash',
  "items=[dict(id='synthetic-a',group_id='a',day='2026-01-01',split='train',text='合成標題 </script><img id=attack src=x onerror=alert(1)>'),dict(id='synthetic-b',group_id='b',day='2026-01-02',split='test',text='合成第二題')]",
  "sys.stdout.buffer.write(render_html(dict(schema_version=1,dataset_id=dataset_hash(items),items=items)).encode('utf-8'))"
].join('\n')
const rendered = spawnSync(process.env.PYTHON || 'python', ['-B', '-X', 'utf8', '-c', source], {cwd:__dirname, encoding:'utf8'})
assert.equal(rendered.status, 0, rendered.stderr)
;(async () => {
  const browser = await chromium.launch({headless:true, ...(process.env.PLAYWRIGHT_CHANNEL ? {channel:process.env.PLAYWRIGHT_CHANNEL} : {})})
  const folder = mkdtempSync(join(tmpdir(), 'annotation-synthetic-'))
  try {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({viewport:{width,height:844},acceptDownloads:true})
      const errors = []
      page.on('pageerror', err => errors.push(err.message))
      await page.route(/^https?:/, route => { errors.push('Unexpected network request'); return route.abort() })
      await page.setContent(rendered.stdout)
      assert.equal(await page.locator('#attack').count(), 0)
      assert.match(await page.innerText('#title'), /<img id=attack/)
      assert.ok(await page.locator('#save').isDisabled())
      await page.fill('#alias','fixtureA')
      assert.ok(await page.locator('#save').isDisabled())
      await page.check('input[name=emotion][value=happy]')
      await page.check('input[name=stance][value=long]')
      assert.ok(await page.locator('#save').isDisabled())
      await page.check('input[name=irony][value=no]')
      assert.ok(await page.locator('#save').isEnabled())
      const ready = page.waitForEvent('download')
      await page.click('#save')
      const download = await ready
      const file = join(folder, 'labels-' + width + '.json')
      await download.saveAs(file)
      const saved = JSON.parse(readFileSync(file, 'utf8'))
      assert.equal(saved.annotator, 'fixtureA')
      assert.equal(saved.labels.length, 1)
      assert.deepEqual(saved.labels[0], {id:'synthetic-a',emotion:'happy',stance:'long',irony:'no'})
      assert.deepEqual(Object.keys(saved).sort(), ['annotator','dataset_id','labels','schema_version'])
      await page.click('#next')
      assert.equal(await page.locator('input:checked').count(), 0)
      await page.click('#prev')
      assert.equal(await page.locator('input:checked').count(), 3)
      await page.click('#clear')
      assert.ok(await page.locator('#save').isDisabled())
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      assert.deepEqual(errors, [])
      await page.close()
      console.log('Passed synthetic annotation UI at width ' + width)
    }
  } finally {
    rmSync(folder,{recursive:true,force:true})
    await browser.close()
  }
})().catch(error => { console.error(error); process.exitCode=1 })
