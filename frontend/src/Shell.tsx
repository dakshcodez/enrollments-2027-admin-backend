import { useEffect, useRef, useState } from 'react'
import { Link, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom'
import {
  BookOpen,
  ChevronDown,
  CircleHelp,
  LayoutGrid,
  ListMusic,
  LogOut,
  Menu,
  RotateCcw,
  Settings as SettingsIcon,
  Shapes,
  ShieldCheck,
  Trophy,
  Users,
  CircleUserRound,
  X,
} from 'lucide-react'
import { useSession, useSetup } from './portal'
import { Confirm, Logo, Modal } from './ui'
import Dashboard from './Dashboard'
import Domains from './Domains'
import Rounds from './Rounds'
import Questions from './Questions'
import RoundConfigs from './RoundConfigs'
import Results from './Results'
import Settings from './Settings'
import Candidates from './Candidates'
import Profile from './Profile'
import Admins from './Admins'
import { localBackend } from './runtime'

const links = [
  { url: '/', title: 'Dashboard', icon: LayoutGrid, section: 'Overview' },
  { url: '/domains', title: 'Domains', icon: Shapes, section: 'Recruitment setup' },
  { url: '/rounds', title: 'Rounds', icon: ListMusic },
  { url: '/questions', title: 'Question bank', icon: BookOpen },
  { url: '/round-configurations', title: 'Round configuration', icon: SettingsIcon },
  { url: '/candidates', title: 'Candidates', icon: Users, section: 'Evaluation' },
  { url: '/results', title: 'Results', icon: Trophy },
  { url: '/settings', title: 'Settings', icon: SettingsIcon, section: 'Portal' },
  { url: '/admins', title: 'Admins', icon: ShieldCheck, godOnly: true },
  { url: '/profile', title: 'Account', icon: CircleUserRound },
]
export default function Shell() {
  const { data, error, isFetching, refetch } = useSetup()
  const { admin, logout, demo } = useSession()
  const [sidebar, showSidebar] = useState(false)
  const [popup, show] = useState<'guide' | 'demo' | 'reset' | null>(null)
  const profile = useRef<HTMLDetailsElement>(null)
  const mobileNav = useRef<HTMLDialogElement>(null)
  const { pathname } = useLocation()
  const initials = admin.name
    .trim()
    .split(/\s+/)
    .map((part) => part[0])
    .slice(0, 2)
    .join('')
  useEffect(() => {
    showSidebar(false)
    window.scrollTo(0, 0)
    document.title = (links.find((item) => pathname === item.url || pathname.startsWith(item.url + '/'))?.title || 'Dashboard') + ' · IEEE-CS Admin'
  }, [pathname])
  useEffect(() => {
    if (sidebar) mobileNav.current?.showModal()
    else mobileNav.current?.close()
  }, [sidebar])
  useEffect(() => {
    function dismiss(e: Event) {
      if (profile.current && !profile.current.contains(e.target as Node)) profile.current.open = false
    }
    function escape(e: KeyboardEvent) {
      if (e.key === 'Escape' && profile.current) profile.current.open = false
    }
    document.addEventListener('pointerdown', dismiss)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('pointerdown', dismiss)
      document.removeEventListener('keydown', escape)
    }
  }, [])
  const nav = (
    <div className="nav-inner">
      <div className="nav-brand">
        <Logo />
        <button
          aria-label="Close navigation"
          className="icon-btn mobile-only"
          onClick={() => showSidebar(false)}
        >
          <X />
        </button>
      </div>
      <nav aria-label="Admin navigation">
        {links.filter(link => !link.godOnly || admin.role === 'god').map(({ url, title, icon: Icon, section }) => (
          <div key={url}>
            {section && <h2 className="eyebrow">{section}</h2>}
            <NavLink to={url} onClick={() => showSidebar(false)}>
              <Icon size={20} />
              {title}
            </NavLink>
          </div>
        ))}
      </nav>
      <div className="nav-foot">
        <img className="cassette" alt="" src="/cassette.svg" />
        <button
          onClick={() => {
            showSidebar(false)
            show('guide')
          }}
        >
          <CircleHelp />
          Quick guide
        </button>
        <button onClick={() => void logout()}>
          <LogOut />
          Log out
        </button>
      </div>
    </div>
  )
  return (
    <>
      <aside className="sidebar">{nav}</aside>
      <dialog
        ref={mobileNav}
        className="nav-dialog"
        aria-label="Navigation"
        onCancel={() => showSidebar(false)}
        onClick={(e) => {
          if (e.target === e.currentTarget) showSidebar(false)
        }}
      >
        {nav}
      </dialog>
      <div className="workspace">
        <header className="topbar">
          <button
            className="icon-btn mobile-only"
            aria-label="Open navigation"
            onClick={() => showSidebar(true)}
          >
            <Menu />
          </button>
          <div className="cycle">Enrollments {data?.config.current_cycle}</div>
          {data && (
            <span className={'enrollment ' + (data.config.flags.enrollment_open ? 'is-open' : '')}>
              <i />
              Enrollment {data.config.flags.enrollment_open ? 'open' : 'closed'}
            </span>
          )}
          <div className="spacer" />
          {localBackend && <span className="demo-link" title="Local FastAPI and DynamoDB. Use test data only.">Local API</span>}
          {demo && (
            <button className="demo-link" onClick={() => show('demo')}>
              Demo mode
            </button>
          )}
          <details ref={profile} className="account">
            <summary>
              <span className="avatar">{initials}</span>
              <span className="profile-name">{admin.name}</span>
              <ChevronDown size={16} />
            </summary>
            <div className="profile-menu">
              <strong>{admin.name}</strong>
              <small>{admin.email}</small>
              <Link to="/profile" onClick={() => { profile.current!.open = false }}><CircleUserRound /> My account</Link>
              {demo && (
                <button
                  onClick={() => {
                    profile.current!.open = false
                    show('reset')
                  }}
                >
                  <RotateCcw />
                  Reset demo data
                </button>
              )}
              <button onClick={() => void logout()}>
                <LogOut />
                Log out
              </button>
            </div>
          </details>
        </header>
        <main className="content">
          {error && (
            <div className="load-error" role="alert">
              {error.message}{' '}
              <button className="btn" onClick={() => void refetch()} disabled={isFetching}>
                Retry
              </button>
            </div>
          )}
          {!data && !error && (
            <div role="status" className="empty">
              Loading portal…
            </div>
          )}
          {data && (
            <Routes>
              <Route path="/" element={<Dashboard />} />
              <Route path="/domains" element={<Domains />} />
              <Route path="/rounds" element={<Rounds />} />
              <Route path="/questions" element={<Questions />} />
              <Route path="/round-configurations" element={<RoundConfigs key={data.config.current_cycle} />} />
              <Route path="/candidates/:tab?" element={<Candidates key={data.config.current_cycle + pathname} />} />
              <Route path="/profile" element={<Profile />} />
              {admin.role === 'god' && <Route path="/admins" element={<Admins />} />}
              <Route path="/results" element={<Results key={data.config.current_cycle} />} />
              <Route path="/settings" element={<Settings />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          )}
        </main>
      </div>
      {popup === 'demo' && (
        <Modal title="Demo mode" onClose={() => show(null)}>
          <div className="form-stack">
            <p>
              This workspace uses sample data. Changes stay in this browser and never reach the enrollment
              server.
            </p>
            <button className="btn" onClick={() => show('reset')}>
              Reset demo data
            </button>
          </div>
        </Modal>
      )}
      {popup === 'reset' && (
        <Confirm
          title="Reset demo data?"
          description="Your local changes will be replaced with the original sample data."
          pending={false}
          confirmLabel="Reset demo"
          onClose={() => show(null)}
          onConfirm={() => {
            localStorage.removeItem('ieeecs.admin.demo.v1')
            window.location.assign('/')
          }}
        />
      )}
      {popup === 'guide' && (
        <Modal title="Quick guide" onClose={() => show(null)}>
          <div
            className="form-stack guide"
            onClick={(e) => {
              if ((e.target as Element).closest('a')) show(null)
            }}
          >
            {admin.role === 'admin' ? <>
              <p><Link to="/questions">Question bank</Link> Add and edit questions. You can delete a question while its round is in draft.</p>
              <p><Link to="/candidates/evaluation">Evaluation</Link> Review submissions while a round is active. Enter the first score for unscored answers. Only a super admin can change saved scores.</p>
              <p><Link to="/results">Results</Link> Check rankings and qualification. You can also view student profiles, applications, recruitment setup and settings.</p>
            </> : <>
            <p>
              <Link to="/domains">1. Set up domains</Link> Create a domain, then add the subdomains candidates
              can select.
            </p>
            <p>
              <Link to="/rounds">2. Create a draft round</Link> Give the round a unique number. Keep it in
              draft while preparing questions.
            </p>
            <p>
              <Link to="/questions">3. Build the question bank</Link> Filter by round and subdomain, then add
              and preview questions. Check answer keys and timers.
            </p>
            <p>
              <Link to="/rounds">4. Activate the round</Link> Close any active round first. Review the
              questions before activation. Only draft questions can be deleted.
            </p>
            <p>
              <Link to="/candidates/evaluation">5. Evaluate submissions</Link> MCQs are graded automatically as answers arrive.
              Filter by unscored submissions to mark written answers.
            </p>
            <p>
              <Link to="/results">6. Apply cutoffs</Link> Check each subdomain before publishing in Settings.
              To record a final decision, open an <Link to="/candidates/applicants">applicant’s profile</Link> and select an application.
            </p>
            </>}
          </div>
        </Modal>
      )}
    </>
  )
}
