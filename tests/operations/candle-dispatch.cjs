'use strict'
// Parse the workflow as Actions does. Text matching misses an input nested
// inside another input's definition, which breaks dispatch before a job starts.
const { readFileSync } = require('node:fs')
const { resolve } = require('node:path')
const assert = require('node:assert/strict')
const { parse } = require('yaml')
const source = readFileSync(resolve(__dirname, '../../.github/workflows/recover-archive-candles.yml'), 'utf8')

function validate(text) {
  const workflow = parse(text)
  const inputs = workflow.on.workflow_dispatch.inputs
  assert.deepEqual(Object.keys(inputs).sort(), ['day', 'review_exhausted'])
  for (const opts of Object.values(inputs)) {
    assert.ok(Object.keys(opts).every(k => ['type', 'default', 'description'].includes(k)))
  }
  assert.equal(inputs.day.type, 'string')
  assert.equal(inputs.review_exhausted.type, 'boolean')
  assert.equal(inputs.review_exhausted.default, false)
  assert.deepEqual(workflow.on.workflow_run.branches, ['master'])
  const job = workflow.jobs.recover
  const step = job.steps.find(step => step.id === 'candles')
  assert.equal(step.env.LATE_REVIEW, '${{ inputs.review_exhausted || false }}')
  assert.equal(step.env.SESSION_DAY, '${{ inputs.day }}')
  for (const rule of ["github.actor == github.repository_owner", "github.event_name == 'workflow_dispatch'",
                      "github.triggering_actor == github.repository_owner", "github.run_attempt == '1'",
                      "inputs.day == '2026-12-24'"]) {
    assert.ok(job.if.includes(rule))
  }
}
validate(source)
const invalid = source.replace(/^      review_exhausted:\r?\n(?:        .*\r?\n)+/m,
                               block => block.replace(/^(?= +)/gm, '  '))
assert.throws(() => validate(invalid))
console.log('Recovery dispatch schema and nested-input rejection verified.')
