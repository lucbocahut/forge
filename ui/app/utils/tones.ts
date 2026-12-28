// The one place a state picks its colour. A value line uses a text tone; a
// badge uses the matching UBadge colour. Words always carry the meaning, so
// colour only reinforces it.

type Tone = 'ok' | 'warn' | 'muted'
type BadgeColor = 'primary' | 'warning' | 'neutral'

export const TONE_TEXT: Record<Tone, string> = { ok: 'text-white', warn: 'text-amber-200', muted: 'text-muted' }
export const TONE_BADGE: Record<Tone, BadgeColor> = { ok: 'primary', warn: 'warning', muted: 'neutral' }
