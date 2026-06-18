export function computeUnavailable(types, sources) {
  if (!sources) return new Set()
  const set = new Set()
  const has = (d) => (sources[d]?.count > 0) || (sources.documents?.by_category?.[d] > 0)
  Object.entries(types).forEach(([key, meta]) => {
    const reqs = meta.requires || []
    const reqsAny = meta.requires_any
    const allMet = reqs.length === 0 || reqs.every((d) => has(d))
    const anyMet = !reqsAny || reqsAny.length === 0 || reqsAny.some((d) => has(d))
    if (!allMet || !anyMet) set.add(key)
  })
  return set
}

export function confirmRegenerate(confirm, label, cd) {
  const lastDate = cd?.last_generated_at
    ? new Date(cd.last_generated_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
    : null
  return confirm({
    title: `Regenerate ${label}?`,
    message: lastDate
      ? `You generated this on ${lastDate} (${cd.days_remaining} day${cd.days_remaining === 1 ? '' : 's'} until the next auto-refresh). Regenerating costs a real LLM run. Continue?`
      : `Cooldown is active (${cd.days_remaining} day${cd.days_remaining === 1 ? '' : 's'} remaining). Regenerating costs a real LLM run. Continue?`,
    confirmLabel: 'Regenerate',
  })
}
