import {readFileSync} from 'node:fs'
import {pathToFileURL} from 'node:url'

// Require a strict improvement on at least one axis to keep ties.
export function frontier(text, budget) {
  if (!Number.isSafeInteger(budget) || budget < 0) throw Error('Use a MiB budget')
  const seen = new Set(), excluded = [], candidates = []
  for (const line of text.split(/\r?\n/).filter(s => s.trim())) {
    const r = JSON.parse(line)
    if (typeof r?.model !== 'string' || !r.model.trim() || seen.has(r.model)
      || !Number.isSafeInteger(r.total) || r.total < 1 || !Number.isSafeInteger(r.passed)
      || r.passed < 0 || r.passed > r.total || !Number.isFinite(r.median_s) || r.median_s < 0
      || !(r.vram_mib == null || (Number.isSafeInteger(r.vram_mib) && r.vram_mib >= 0)))
      throw Error('Invalid or duplicate result')
    seen.add(r.model)
    if (r.vram_mib == null || r.vram_mib > budget) {
      excluded.push({model:r.model, reason:r.vram_mib == null ? 'unknown' : 'over budget'})
    } else {
      candidates.push({model:r.model, accuracy:r.passed/r.total, seconds:r.median_s, mib:r.vram_mib})
    }
  }
  if (!seen.size) throw Error('No results')
  const dominates = (a,b) => a.accuracy >= b.accuracy && a.seconds <= b.seconds &&
    a.mib <= b.mib && (a.accuracy > b.accuracy || a.seconds < b.seconds || a.mib < b.mib)
  const choices = [], dominated = []
  for (const row of candidates) {
    const by = candidates.filter(c => dominates(c,row)).map(c => c.model)
    if (by.length) dominated.push({model:row.model, by})
    else choices.push(row)
  }
  return {budget, choices, dominated, excluded}
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    console.log(JSON.stringify(frontier(readFileSync(process.argv[2],'utf8'), Number(process.argv[3])), null, 2))
  } catch (e) { console.error(e.message); process.exitCode = 1 }
}
