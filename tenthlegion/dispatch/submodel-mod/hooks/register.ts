import type { Register } from 'claude-code'

const KEPT = ['web-fetch', 'fork']

// Claude Code asks this as an agent starts, before its model is settled: the Agent tool's, a teammate, or a workflow's agent
// whatever way its script came by the name, built-in scripts included. The same rule as submodel.py answer and alias.
export const register: Register = on => {
  on('agent.spawn', async ($, e, next) => {
    if (e.resume || KEPT.includes(e.subagentType)) return next(e)
    const top = await $.env.get('CLAUDE_CODE_SUBAGENT_MODEL')
    const main = await $.env.get('ANTHROPIC_MODEL')
    const spare = await $.env.get('ANTHROPIC_DEFAULT_SONNET_MODEL')
    const isMainOlder = !!top && top !== main && top === spare && (main ?? '').includes('opus')
    const best = isMainOlder ? 'sonnet' : 'opus'
    return next(e.model === best || e.model?.includes('fable') ? e : { ...e, model: best })
  })
}
