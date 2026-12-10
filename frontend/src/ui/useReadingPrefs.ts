import { useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react'

export type ReadingVoice = 'sans' | 'serif'
export type ReadingSize = 'sm' | 'md' | 'lg'
export type ReadingMeasure = 'narrow' | 'normal' | 'wide'

export interface ReadingPrefs {
  voice: ReadingVoice
  size: ReadingSize
  measure: ReadingMeasure
}

const STORAGE_KEY = 'mx_reader_prefs_v1'
const SYNC_EVENT = 'mx:reading-prefs-changed'

export const DEFAULT_READING_PREFS: ReadingPrefs = {
  voice: 'sans',
  size: 'md',
  measure: 'normal',
}

function readStoredPrefs(): ReadingPrefs {
  if (typeof window === 'undefined') return DEFAULT_READING_PREFS
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return DEFAULT_READING_PREFS
    const parsed = JSON.parse(raw) as Partial<ReadingPrefs>
    const voice: ReadingVoice = parsed.voice === 'serif' ? 'serif' : 'sans'
    const size: ReadingSize = parsed.size === 'sm' || parsed.size === 'lg' ? parsed.size : 'md'
    const measure: ReadingMeasure =
      parsed.measure === 'narrow' || parsed.measure === 'wide' ? parsed.measure : 'normal'
    return { voice, size, measure }
  } catch {
    return DEFAULT_READING_PREFS
  }
}

export function readingPrefsToCssVars(prefs: ReadingPrefs): CSSProperties {
  const font = prefs.voice === 'serif' ? 'var(--mx-font-serif)' : 'var(--mx-font-sans)'
  const size =
    prefs.size === 'sm' ? '0.9375rem' : prefs.size === 'lg' ? '1.09375rem' : '1rem'
  const measure =
    prefs.measure === 'narrow' ? '40rem' : prefs.measure === 'wide' ? '52rem' : '44rem'
  return {
    '--reader-font': font,
    '--reader-size': size,
    '--reader-measure': measure,
  } as CSSProperties
}

export function useReadingPrefs() {
  const [prefs, setPrefs] = useState<ReadingPrefs>(readStoredPrefs)

  useEffect(() => {
    if (typeof window === 'undefined') return
    const sync = () => setPrefs(readStoredPrefs())
    window.addEventListener(SYNC_EVENT, sync)
    window.addEventListener('storage', sync)
    return () => {
      window.removeEventListener(SYNC_EVENT, sync)
      window.removeEventListener('storage', sync)
    }
  }, [])

  const update = useCallback((patch: Partial<ReadingPrefs>) => {
    setPrefs(prev => {
      const next: ReadingPrefs = { ...prev, ...patch }
      try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
        window.dispatchEvent(new Event(SYNC_EVENT))
      } catch {
        // Ignore storage quota / private mode failures
      }
      return next
    })
  }, [])

  const styleVars = useMemo(() => readingPrefsToCssVars(prefs), [prefs])

  return { prefs, update, styleVars }
}
