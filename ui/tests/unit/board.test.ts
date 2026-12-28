import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { boardMoves, boardPlaces, runName, type Board, type BoardWork } from '../../app/utils/board'

const sample = () => (JSON.parse(readFileSync(`${process.cwd()}/tests/e2e/fixtures/default/board.json`, 'utf8')) as Board).works
const names = (works: BoardWork[], first = false) => boardPlaces(works, first).map(place => place.name)
const FIVE = ['Planned', 'Building', 'Checking', 'Waiting for you', 'Finished']

describe('places', () => {
  it('puts every Work in the one place its state names', () => {
    const places = boardPlaces(sample())
    expect(places.map(place => place.name)).toEqual(FIVE)
    expect(places.map(place => place.works.length)).toEqual([2, 1, 1, 1, 1])
  })
  it('starts a phone with what waits, and only then', () => {
    expect(names(sample(), true)[0]).toBe('Waiting for you')
    expect(names(sample().filter(work => work.state !== 'waiting'), true)).toEqual(FIVE)
  })
})

describe('moves', () => {
  it('is quiet when nothing changed place', () => {
    const next = sample().map(work => ({ ...work, run: null, problem: 'Something' })).reverse()
    expect(boardMoves(sample(), next)).toEqual({ works: [], boxes: [], said: '' })
  })
  it('moves a Work whose state changed, and says so', () => {
    const next = sample().map(work => work.id === 'w-3' ? { ...work, state: 'building' as const } : work)
    expect(boardMoves(sample(), next)).toEqual({ works: ['w-3'], boxes: [], said: 'Faster order history: Building' })
  })
  it('moves only the box when the planner regroups, and nothing for a new Work', () => {
    const before = sample()
    const [group, single] = [before[0]!, before[1]!]
    const next = [{ ...group, issues: [group.issues[0]!] }, { ...single, issues: [...single.issues, group.issues[1]!] }, { ...group, id: 'new', issues: [] }]
    expect(boardMoves(before, next)).toEqual({ works: [], boxes: ['example/shop#55'], said: '' })
  })
})

it('names a run by its ordinal', () => {
  expect([1, 2, 3, 4, 11, 21].map(ordinal => runName({ template: 'builder', ordinal })))
    .toEqual(['builder', 'builder · 2nd run', 'builder · 3rd run', 'builder · 4th run', 'builder · 11th run', 'builder · 21st run'])
})
