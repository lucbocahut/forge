// The key or pointer press now being held, so that a press begun before a
// question was shown can never answer it. Zero when nothing is held, as when
// assistive technology clicks a button directly.
let held = 0
let count = 0

export const heldPress = () => held

/** Follow presses on this page; returns how to stop. */
export function followPresses(target: Window = window): () => void {
  const down = (event: Event) => { if (!(event as KeyboardEvent).repeat) held = ++count }
  // The click of this press comes right after its release.
  const up = () => { const ended = held; setTimeout(() => { if (held === ended) held = 0 }) }
  const lost = () => { held = 0 }
  // Focus moving inside the page is no release; only the window losing it is.
  const away = (event: Event) => { if (event.target === target) lost() }
  const events: [string, (event: Event) => void][] = [['keydown', down], ['pointerdown', down], ['keyup', up], ['pointerup', up], ['pointercancel', lost], ['blur', away]]
  for (const [name, listener] of events) target.addEventListener(name, listener, true)
  return () => { lost(); for (const [name, listener] of events) target.removeEventListener(name, listener, true) }
}
