type NavigateFn = (to: string) => void

let navigateSink: NavigateFn | null = null

export function setAppNavigate(fn: NavigateFn | null): void {
  navigateSink = fn
}

export function navigateApp(to: string): void {
  if (navigateSink) {
    navigateSink(to)
    return
  }
  if (typeof window !== 'undefined' && typeof window.history?.pushState === 'function') {
    window.history.pushState({}, '', to)
    window.dispatchEvent(new PopStateEvent('popstate'))
  }
}
