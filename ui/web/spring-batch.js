// Shared selection rule for the filter, batch controls and chain rows in Tune panel.
export function batchTargets(springs, chains, query = '') {
  const q = query.trim().toLowerCase();
  return springs.filter((c) => !(chains[c.key] || {}).off && (!q || c.name.toLowerCase().includes(q)));
}

export function setBatchValue(chains, targets, key, value) {
  for (const c of targets) {
    chains[c.key] = { ...(chains[c.key] || {}), [key]: value };
  }
}
