import { expect, mock, test } from 'claude-code/testing'

const said = (v: unknown) => ({ value: { content: [{ type: 'text' as const, text: typeof v === 'string' ? v : JSON.stringify(v) }], isError: false } })
const start = { cwd: '/x', surface: 'terminal', isInteractive: true } as const

for (const drop of [false, true]) test(`a question is taken once and its outcome told: drop ${drop}`, async ($, on) => {
  const clock = mock.clock(on)
  const calls: any[] = [], submitted: any[] = []
  on('mcp.call', async (_, e: any) => {
    calls.push(e.args)
    if (calls.length === 1) return { deny: 'not connected' }
    if (e.args.take === 'q1') return said({ offer: null, question: { id: 'q1', text: ' why?' } })
    if (!submitted.length) return said({ offer: 'q1', question: null })
    await clock.sleep(45_000)
    return said({ offer: null, question: null })
  })
  on('prompt.submit', (_, e) => { submitted.push(e); return drop ? { drop: 'stopped' } : { text: e.text } })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start(start as any)
  await clock.advance(2000)
  expect(submitted.map(s => [s.text, s.origin?.asUser])).toEqual([[' why?', true]])
  expect(calls.some(c => c.done.some((d: any) => d.id === 'q1' && d.entered === !drop))).toBe(true)
})

for (const slow of [false, true]) test(`context is attached unless late: ${slow}`, async ($, on) => {
  const clock = mock.clock(on)
  const got: any[] = []
  on('mcp.call', async (_, e: any) => { if (slow) await clock.sleep(5000); return said('AT m.py') })
  on('prompt.submit', (_, e) => { got.push(e.context); return { text: e.text } })
  const p = $.prompt.submit({ text: 'hi', wait: false, origin: { kind: 'composer' } } as any)
  await clock.advance(400)
  await p
  expect(got).toEqual([slow ? undefined : ['AT m.py']])
})
