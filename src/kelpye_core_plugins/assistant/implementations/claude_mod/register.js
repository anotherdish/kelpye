// @ts-check
// What kelpye runs inside a Claude Code it starts (ClaudeCode in
// assistant/interfaces/harnesses.py). It tells kelpye what Claude is doing and
// puts the user's questions in Claude's queue (agent-harness-sync, described in
// kelpye's runtime/harness.py), and attaches where the user is in the editor to
// what they type. If kelpye can't be reached, prompts go through unchanged.

const SERVER = 'kelpye'
const CONTEXT_MS = 300 // a prompt never waits longer for its context
const RETRY_MS = 500 // the MCP server connects some time after the session starts

const load = crypto.randomUUID()
/** @type {'working' | 'idle' | 'needs-you'} */
let state = 'idle'
let seq = 0
/** @type {string | null} */
let take = null
/** @type {{ id: string, entered: boolean | null }[]} */
let done = []
/** @type {Set<string>} */
const taken = new Set()

/** @param {import('claude-code').EngineInterface} $ @param {string} tool @param {Record<string, unknown>} args */
async function call($, tool, args) {
  const r = await $.mcp.call(SERVER, tool, args, { asApp: true })
  const block = r.content[0]
  if (r.isError || block?.type !== 'text') throw new Error('refused')
  return block.text
}

// Says all there is to say, and is held until kelpye has a question.
/** @param {import('claude-code').EngineInterface} $ */
async function sync($) {
  const mine = ++seq
  const told = [...done]
  const a = JSON.parse(await call($, 'agent-harness-sync', { load, seq: mine, state, take, done: told }))
  done = done.filter(d => !told.includes(d))
  if (a.question && !taken.has(a.question.id)) {
    taken.add(a.question.id)
    void submit($, a.question.id, a.question.text)
  }
  if (mine === seq) take = a.offer && !taken.has(a.offer) ? a.offer : null
}

/** @param {import('claude-code').EngineInterface} $ @param {string} id @param {string} text */
async function submit($, id, text) {
  /** @type {boolean | null} */
  let entered = null // a failed call says nothing of whether it entered
  try {
    entered = (await $.prompt.submit({ text, asUser: true, wait: false })).drop === undefined
  } catch {}
  done.push({ id, entered })
  await sync($).catch(() => undefined) // else the loop says it
}

/** @param {import('claude-code').EngineInterface} $ */
async function loop($) {
  let wait = 1
  try { await sync($) } catch { wait = RETRY_MS }
  $.clock.after(wait, () => { void loop($) })
}

/** @param {import('claude-code').EngineInterface} $ */
async function context($) {
  try { return await call($, 'agent-prompt-context', {}) } catch { return '' }
}

/** @type {import('claude-code').Register} */
export const register = on => {
  on('session.start', ($, e, next) => {
    $.clock.after(1, () => { void loop($) })
    return next(e)
  })
  on('session.state', ($, e, next) => {
    state = e.status === 'busy' ? 'working' : e.status === 'waiting' ? 'needs-you' : 'idle'
    void sync($).catch(() => undefined)
    return next(e)
  })
  on('prompt.submit', async ($, e, next) => {
    if (e.origin.kind !== 'composer') return next(e) // only what the user typed here
    /** @type {Promise<string>} */
    const late = new Promise(resolve => { $.clock.after(CONTEXT_MS, () => resolve('')) })
    const text = await Promise.race([context($), late])
    return next(text ? { ...e, context: [...(e.context ?? []), text] } : e)
  })
}
