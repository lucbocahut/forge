// The one place a state picks its colour. A badge
// uses the matching UBadge colour. Words always carry the meaning, so
// colour only reinforces it.

type Tone = 'ok' | 'warn' | 'muted'
type BadgeColor = 'primary' | 'warning' | 'neutral'

export const TONE_BADGE: Record<Tone, BadgeColor> = { ok: 'primary', warn: 'warning', muted: 'neutral' }
