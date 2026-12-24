import { Suspense, lazy, useEffect } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { Spinner, Toaster, TooltipProvider, toast } from './ui'
import { queryClient } from './app/queryClient'
import { useUpdateCheck } from './app/shell/globalBehaviours'
import { AppUpdatePrompt } from './app/shell/AppUpdatePrompt'
import { useScrollRestoration } from './app/shell/useScrollRestoration'
import { useNewVersionPrompt } from './app/useNewVersionPrompt'
import { setNotifySink } from './services/notify'
import { setAppNavigate } from './app/appNavigation'
import { syncEngine } from './sync/SyncEngine'
import { notesSyncAdapter } from './sync/adapters/notesSyncAdapter'
import { goalsSyncAdapter } from './sync/adapters/goalsSyncAdapter'
import { goalTasksSyncAdapter } from './sync/adapters/goalTasksSyncAdapter'
import { ankiCardsSyncAdapter } from './sync/adapters/ankiCardsSyncAdapter'
import { useAuthStore } from './stores/authStore'
import { usePomodoroStore } from './stores/pomodoroStore'
import { useLocaleStore } from './i18n'
import { syncBrowserTimeZone } from './services/browserTimeZone'
import { listenForHandoffWakeups } from './services/learningHandoffApi'
import { PomodoroTicker } from './features/focus/PomodoroTicker'
import { AuthGate } from './app/AuthGate'
import { SettingsRedirect } from './app/SettingsRedirect'
import { LoginPage } from './features/auth/LoginPage'
import { FolioIntroHost } from './features/onboarding/FolioIntro'

// Rebuilt screens (Mnemox UI kit)
const AppShell = lazy(() => import('./app/shell/AppShell').then(m => ({ default: m.AppShell })))
const TodayPage = lazy(() => import('./features/today/TodayPage').then(m => ({ default: m.TodayPage })))
const ResetPasswordPage = lazy(() => import('./features/auth/ResetPasswordPage').then(m => ({ default: m.ResetPasswordPage })))
const VerifyEmailPage = lazy(() => import('./features/auth/VerifyEmailPage').then(m => ({ default: m.VerifyEmailPage })))
const CoachPage = lazy(() => import('./features/coach/CoachPage').then(m => ({ default: m.CoachPage })))
const ReviewPage = lazy(() => import('./features/review/ReviewPage').then(m => ({ default: m.ReviewPage })))
const FocusPage = lazy(() => import('./features/focus/FocusPage').then(m => ({ default: m.FocusPage })))
const NotesPage = lazy(() => import('./features/notes/NotesPage').then(m => ({ default: m.NotesPage })))
const GoalsPage = lazy(() => import('./features/goals/GoalsPage').then(m => ({ default: m.GoalsPage })))
const WrongQuestionsPage = lazy(() => import('./features/wrong/WrongQuestionsPage').then(m => ({ default: m.WrongQuestionsPage })))
const MaterialsPage = lazy(() => import('./features/materials/MaterialsPage').then(m => ({ default: m.MaterialsPage })))
const CardsPage = lazy(() => import('./features/cards/CardsPage').then(m => ({ default: m.CardsPage })))
const MemoryPage = lazy(() => import('./features/memory/MemoryPage').then(m => ({ default: m.MemoryPage })))
const PlansPage = lazy(() => import('./features/plans/PlansPage').then(m => ({ default: m.PlansPage })))
const MasteryPage = lazy(() => import('./features/mastery/MasteryPage').then(m => ({ default: m.MasteryPage })))
const GraphPage = lazy(() => import('./features/graph/GraphPage').then(m => ({ default: m.GraphPage })))
const ReportPage = lazy(() => import('./features/report/ReportPage').then(m => ({ default: m.ReportPage })))
const ProgressPage = lazy(() => import('./features/progress/ProgressPage').then(m => ({ default: m.ProgressPage })))
const TaskPracticePage = lazy(() => import('./features/learning/TaskPracticePage').then(m => ({ default: m.TaskPracticePage })))
const RoadmapPage = lazy(() => import('./features/roadmap/RoadmapPage').then(m => ({ default: m.RoadmapPage })))
const AgentPage = lazy(() => import('./features/agent/AgentPage').then(m => ({ default: m.AgentPage })))
const KnowledgeLabPage = lazy(() => import('./features/knowledgeLab/KnowledgeLabPage').then(m => ({ default: m.KnowledgeLabPage })))
const ConsentPage = lazy(() => import('./features/oauth/ConsentPage').then(m => ({ default: m.ConsentPage })))
const PrivacyPage = lazy(() => import('./features/legal/PrivacyPage').then(m => ({ default: m.PrivacyPage })))
const LandingPage = lazy(() => import('./features/landing/LandingPage').then(m => ({ default: m.LandingPage })))

// Route services' notifications into the new toast system.
setNotifySink((level, text) => {
  if (level === 'error') toast.error(text)
  else if (level === 'warning') toast.warning(text)
  else if (level === 'success') toast.success(text)
  else toast.info(text)
})

function ScrollReset() {
  const { pathname, search } = useLocation()
  useScrollRestoration('mx-scroll')
  useEffect(() => {
    const params = new URLSearchParams(search)
    const demoCode = params.get('demo')?.trim()
    if (demoCode) {
      try {
        sessionStorage.setItem('maieutor:demo_code', demoCode)
      } catch {
        // Ignore storage errors in restricted browsing modes.
      }
      if (pathname !== '/login') {
        params.delete('demo')
        const qs = params.toString()
        window.history.replaceState(window.history.state, '', `${pathname}${qs ? `?${qs}` : ''}`)
      }
    }
  }, [pathname, search])
  return null
}

/** Legacy /coach deep links route cleanly to Coach home (/), preserving query params such as ?draft=... */
export function CoachRedirect() {
  const { search, hash } = useLocation()
  return <Navigate to={`/${search}${hash}`} replace />
}

/** Direct /register links route cleanly to /login?mode=register, preserving query params such as ?invite=... */
export function RegisterRedirect() {
  const { search, hash } = useLocation()
  const params = new URLSearchParams(search)
  params.set('mode', 'register')
  return <Navigate to={`/login?${params.toString()}${hash}`} replace />
}

/** Legacy /mastery deep links route cleanly into Learning Map or Knowledge Nebula, while preserving guided practice flows. */
export function MasteryRedirect() {
  const { search } = useLocation()
  const sp = new URLSearchParams(search)
  if (sp.get('practice') || sp.get('coach_attempt') || sp.get('practice_done')) return <MasteryPage />
  const concept = sp.get('concept')
  if (concept) return <Navigate to={`/graph?concept=${encodeURIComponent(concept)}`} replace />
  if (sp.get('view') === 'concepts') return <Navigate to="/graph?focus=pending" replace />
  return <Navigate to="/roadmap?tab=materials" replace />
}

function AppBootFallback() {
  return (
    <div
      role="status"
      aria-label="正在加载"
      style={{
        display: 'grid',
        placeItems: 'center',
        minHeight: '100dvh',
        background: 'var(--mx-canvas)',
        color: 'var(--mx-text-3)',
      }}
    >
      <Spinner size={18} />
    </div>
  )
}

function RouterNavigationBridge() {
  const navigate = useNavigate()
  useEffect(() => {
    setAppNavigate(to => navigate(to))
    return () => setAppNavigate(null)
  }, [navigate])
  return null
}

function App() {
  // Subscribe at the root so in-place locale switches re-render every mounted
  // route without remounting or discarding unsaved drafts.
  useLocaleStore(st => st.locale)
  useLocaleStore(st => st.catalogVersion)
  const isAuthenticated = useAuthStore(st => st.isAuthenticated)
  const userId = useAuthStore(st => st.user?.id)
  const refreshPomodoroRecords = usePomodoroStore(st => st.refreshRecordsFromBackend)

  useEffect(() => {
    syncEngine.registerAdapter(notesSyncAdapter)
    syncEngine.registerAdapter(goalsSyncAdapter)
    syncEngine.registerAdapter(goalTasksSyncAdapter)
    syncEngine.registerAdapter(ankiCardsSyncAdapter)
    // wrongQuestionsSyncAdapter is intentionally omitted: WrongQuestionsPage queries the API via React Query and nothing reads db.wrongQuestions.
  }, [])

  useEffect(() => {
    if (isAuthenticated) {
      syncEngine.start(true)
      void refreshPomodoroRecords()
    } else {
      syncEngine.stop()
      // authStore owns account transitions. A first guest render must not
      // cancel LoginPage's in-flight public registration configuration.
    }
    return () => syncEngine.stop()
  }, [isAuthenticated, userId, refreshPomodoroRecords])

  useEffect(() => {
    if (!isAuthenticated || !userId) return
    const stopWakeups = listenForHandoffWakeups()
    const syncIfVisible = () => {
      if (document.visibilityState === 'visible') void syncBrowserTimeZone(userId)
    }
    document.addEventListener('visibilitychange', syncIfVisible)
    window.addEventListener('focus', syncIfVisible)
    return () => {
      stopWakeups()
      document.removeEventListener('visibilitychange', syncIfVisible)
      window.removeEventListener('focus', syncIfVisible)
    }
  }, [isAuthenticated, userId])

  useUpdateCheck(isAuthenticated, userId)
  useNewVersionPrompt()

  return (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <BrowserRouter>
          <RouterNavigationBridge />
          <PomodoroTicker />
          <ScrollReset />
          <FolioIntroHost />
          <Suspense fallback={<AppBootFallback />}>
            <Routes key={userId ?? 'guest'}>
              <Route path="/welcome" element={<LandingPage />} />
              <Route path="/login" element={<LoginPage />} />
              <Route path="/register" element={<RegisterRedirect />} />
              <Route path="/reset-password" element={<ResetPasswordPage />} />
              <Route path="/verify-email" element={<VerifyEmailPage />} />
              <Route path="/privacy" element={<PrivacyPage />} />
              {/* Standalone: approving a connection must not happen inside the app chrome. */}
              <Route path="/oauth/consent" element={<AuthGate><Suspense fallback={null}><ConsentPage /></Suspense></AuthGate>} />
              <Route element={<AuthGate><AppShell /></AuthGate>}>
                <Route path="/today" element={<TodayPage />} />
                <Route path="/dashboard" element={<Navigate to="/today" replace />} />
                <Route path="/" element={<CoachPage />} />
                <Route path="/coach" element={<CoachRedirect />} />
                <Route path="/conversations/:conversationId" element={<CoachPage />} />
                <Route path="/pomodoro" element={<FocusPage />} />
                <Route path="/wrong-questions" element={<WrongQuestionsPage />} />
                <Route path="/review" element={<ReviewPage />} />
                <Route path="/goals" element={<GoalsPage />} />
                <Route path="/notes" element={<NotesPage />} />
                <Route path="/materials" element={<MaterialsPage />} />
                <Route path="/memory" element={<MemoryPage />} />
                <Route path="/mastery" element={<MasteryRedirect />} />
                <Route path="/graph" element={<GraphPage />} />
                <Route path="/progress" element={<ProgressPage />} />
                <Route path="/practice/:taskId" element={<TaskPracticePage />} />
                <Route path="/roadmap" element={<RoadmapPage />} />
                <Route path="/profile" element={<Navigate to="/eda#profile" replace />} />
                <Route path="/prompts" element={<SettingsRedirect section="prompts" />} />
                <Route path="/eda" element={<ReportPage />} />
                <Route path="/intervention" element={<Navigate to="/eda?tab=intervention" replace />} />
                <Route path="/agent" element={<AgentPage />} />
                <Route path="/anki" element={<CardsPage />} />
                <Route path="/plans" element={<PlansPage />} />
                <Route path="/knowledge-lab" element={<KnowledgeLabPage />} />
              </Route>
              <Route path="*" element={<Navigate to="/today" replace />} />
            </Routes>
          </Suspense>
        </BrowserRouter>
        <Toaster />
        <AppUpdatePrompt authenticated={isAuthenticated} />
      </TooltipProvider>
    </QueryClientProvider>
  )
}

export default App
