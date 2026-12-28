// The name each coding provider answers under. Nothing on screen reads this any
// more; tests/test_personas.py still compares it with forge/factory/personas.py,
// so it goes when that module goes.
export const PERSONAS: Record<string, { name: string; providerLabel: string }> = {
  claude: { name: 'Ember', providerLabel: 'Claude' },
  codex: { name: 'Bolt', providerLabel: 'Codex' },
  grok: { name: 'Nova', providerLabel: 'Grok' },
}
