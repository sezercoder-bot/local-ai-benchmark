import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {frontier} from './frontier.mjs'
const sample = readFileSync('example.jsonl','utf8')
const r = frontier(sample,6144)
assert.deepEqual(r.choices.map(x=>x.model),['quick'])
assert.deepEqual(r.dominated,[{model:'steady',by:['quick']}])
assert.equal(r.excluded[0].reason,'unknown')
assert.equal(frontier(sample,3500).choices.length,0)
const pair = ['a','b'].map(model => JSON.stringify({model,passed:1,total:2,median_s:1,vram_mib:42}))
assert.equal(frontier(pair.join('\n'),42).choices.length,2)
assert.throws(() => frontier(sample+'\n'+sample,6144))
