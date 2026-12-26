import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowUpRight, ChevronLeft, ChevronRight, Download, Plus, Search, Upload } from 'lucide-react'
import { Link, Navigate, useParams, useSearchParams } from 'react-router-dom'
import { useAction, useApi, useCatalog, useIsGod, useSettings } from './portal'
import { Confirm, Modal, PageHeading, roundName } from './ui'
import { ApplicationPanel, ProfilePanel, ReviewPanel, StudentForm, decisionLabels } from './CandidatePanels'
import ContactExport from './ContactExport'
import type { Application, Filters, ImportResult, Page, Round, Student } from './types'
import './candidates.css'

const tabs = [
  ['evaluation', 'Evaluation'], ['users', 'All students'], ['applicants', 'Applicants'],
]
type Row = { id: string; user: Student | null; owner: string; apps: Application[]; score?: number; answers?: number }

export default function Candidates() {
  const { tab = tabs[0][0] } = useParams()
  const [params, setParams] = useSearchParams()
  const api = useApi()
  const { rounds, domains, config } = useCatalog()
  const [text, setText] = useState('')
  const [q, setSearch] = useState('')
  const [adding, setAdding] = useState(false)
  const [importing, setImporting] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [importResult, setImportResult] = useState<ImportResult | null>(null)
  const [importError, setImportError] = useState('')
  const users = tab === 'users'
  const evaluation = tab === 'evaluation'
  const isGod = useIsGod()
  const directory = users || tab === 'applicants'
  // Keep existing application bookmarks working without a separate tab.
  const validTab = tab === 'applications' || tabs.some(([key]) => key === tab)
  const sub = params.get('subdomain') || ''
  const status = params.get('status') || ''
  const scored = params.get('scored') || ''
  const round = rounds.find(r => r.number === Number(params.get('round'))) ??
    rounds.find(r => r.status === 'active') ?? rounds.find(r => r.status === 'closed') ?? rounds[0]
  const number = round?.number
  const subs = domains.flatMap(d => d.subdomains)
  const page = Math.max(1, Math.floor(Number(params.get('page'))) || 1)
  const filters: Filters = { page: String(page), page_size: '10' }
  if (q) filters.q = q
  if (!users && sub) filters.subdomain = sub
  if (!users && !evaluation && status) filters.status = status
  if (evaluation && scored) filters.scored = scored

  function update(changes: Filters, replace = false) {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next, { replace })
  }

  async function handleImport(file: File) {
    setImportError('')
    setImporting(true)
    try {
      const result = await api.importStudents(file)
      setImportResult(result)
    } catch (e) {
      setImportError(e instanceof Error ? e.message : 'Import failed. Please try again.')
    } finally {
      setImporting(false)
    }
  }

  useEffect(() => {
    if (text.trim() === q) return
    const timeout = setTimeout(() => {
      setSearch(text.trim())
      setParams(prev => { prev.delete('page'); return prev }, { replace: true })
    }, 300)
    return () => clearTimeout(timeout)
  }, [text, q, setParams])

  const list = useQuery<Page<Row>>({
    queryKey: ['directory', config.current_cycle, tab, number, filters],
    enabled: validTab && (!evaluation || !!number),
    queryFn: async () => {
      if (users) {
        const data = await api.students(filters)
        return { ...data, items: data.items.map(user => ({ id: user.id, owner: user.id, user, apps: [] })) }
      }
      if (tab === 'applicants') {
        const data = await api.candidates(filters)
        return { ...data, items: data.items.map(c => ({ id: c.user_id, owner: c.user_id, user: c.user, apps: c.applications })) }
      }
      if (evaluation) {
        const data = await api.submissions(number, filters)
        return { ...data, items: data.items.map(a => ({ id: a.id, owner: a.user_id, user: a.user,
          apps: [a], answers: a.responses.length, score: a.result?.score })) }
      }
      const data = await api.applications(filters)
      return { ...data, items: data.items.map(a => ({ id: a.id, owner: a.user_id, user: a.user, apps: [a] })) }
    },
  })
  const data = list.data
  const profile = params.get('student')
  const application = params.get('application')
  const review = params.get('review')
  const roundId = Number(params.get('reviewRound')) || number
  const openApplication = (id: string) => update({ application: id })
  const openReview = (id: string, n: number) => update({ review: id, reviewRound: String(n) })
  const closeReview = () => update({ review: '', reviewRound: '' }, true)
  const rows = data?.items ?? []
  const index = rows.findIndex(row => row.id === review)
  const next = evaluation && index >= 0 ? rows[index + 1] : undefined
  if (!validTab) return <Navigate to="/candidates" replace />
  return <div className="people">
    <PageHeading title="Candidates">
      {isGod && (
        <>
          <div className="candidate-actions">
            <button className="btn primary" onClick={() => setAdding(true)}><Plus size={17}/> Add student</button>
            <button className="btn" disabled={importing} onClick={() => document.getElementById('csv-import')?.click()}>
              <Upload size={17}/> Import CSV{importing ? '…' : ''}
            </button>
            {tab === 'applicants' && <button className="btn" onClick={() => setExporting(true)}>
              <Download size={17}/> Export CSV
            </button>}
          </div>
          <input id="csv-import" type="file" accept=".csv" hidden onChange={e => {
            const file = e.target.files?.[0]
            if (file) void handleImport(file)
          }}/>
        </>
      )}
    </PageHeading>
    <div className="people-tabs" role="navigation" aria-label="Candidate views">
      {tabs.map(([id, title]) => <Link key={id} to={'/candidates/' + id}
        aria-current={tab === id ? 'page' : undefined}>{title}</Link>)}
    </div>
    {isGod && evaluation && round?.status === 'closed' && <GradeMcqs key={round.number} round={round} />}
    <section className="panel people-list">
      <div className="people-filters">
        <label className="field">Search
          <span><Search size={17}/><input type="search" value={text} maxLength={200}
            placeholder="Name, registration no. or email" onChange={e => setText(e.target.value)}/></span>
        </label>
        {evaluation && <label className="field">Round<select value={number || ''} onChange={e => update({round: e.target.value, page: ''})}>
          {rounds.map(r => <option key={r.number} value={r.number}>{roundName(r.number)} · {r.status}</option>)}
        </select></label>}
        {!users && <label className="field">Subdomain<select value={sub} onChange={e => update({subdomain: e.target.value, page: ''})}>
          <option value="">All subdomains</option>
          {subs.map(s => <option key={s.domain_code + s.code} value={s.code}>{s.name}</option>)}
        </select></label>}
        {!users && (evaluation ? <label className="field">Scoring<select value={scored} onChange={e => update({scored: e.target.value, page: ''})}>
          <option value="">All submissions</option><option value="false">Unscored</option><option value="true">Scored</option>
        </select></label> : <label className="field">Decision<select value={status} onChange={e => update({status: e.target.value, page: ''})}>
          <option value="">All decisions</option>
          {Object.entries(decisionLabels).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
        </select></label>)}
      </div>
      {evaluation && !number ? <p className="empty">No rounds available for review.</p> :
        list.isError ? <div className="empty" role="alert">{list.error.message} <button className="btn" onClick={() => void list.refetch()}>Retry</button></div> :
        !data ? <p className="empty" role="status">Loading records…</p> :
        <>
          <div className="people-row people-label"><span>Student</span><span>{users ? 'Email' : directory ? 'Subdomains' : 'Application'}</span>
            <span>{users ? 'Mobile' : evaluation ? 'Score' : directory ? 'Applications' : 'Decision'}</span><span>Action</span></div>
          {rows.map(row => <div className="people-row" key={row.owner + '/' + row.id}>
            <div className="person"><span className="avatar">{initials(row.user?.name)}</span>
              <div><strong>{row.user?.name || 'Name unavailable'}</strong><small>{row.user?.reg_no || row.owner}</small></div>
            </div>
            <div>{users ? row.user?.email : row.apps.map(a => <div key={a.id}>{subs.find(s => s.code === a.subdomain_code)?.name || a.subdomain_code}</div>)}
              {!directory && <small>{row.id}</small>}</div>
            <div>{users ? row.user?.mobile_no || '—' : evaluation ? <><strong>{row.score ?? 'Unscored'}</strong><small>{row.answers} {row.answers === 1 ? 'answer' : 'answers'}</small></> :
              directory ? <span className="track-count">{row.apps.length}</span> :
                <span className={'decision ' + row.apps[0].status}>{decisionLabels[row.apps[0].status]}</span>}</div>
            <button className="btn" onClick={() => directory ? update({student: row.owner}) :
              evaluation ? openReview(row.id, number) : openApplication(row.id)}>
              {directory ? 'Profile' : evaluation ? 'Review' : 'Open'} <ArrowUpRight size={15}/></button>
          </div>)}
          {!rows.length && <p className="empty">{evaluation ? 'No submissions for this selection.' : 'No matching records.'}</p>}
          <footer className="people-footer"><span>{data.total.toLocaleString('en-IN')} {data.total === 1 ? 'record' : 'records'} · {users ? 'All cycles' : config.current_cycle}</span>
            <button className="icon-btn" aria-label="Previous page" disabled={page <= 1} onClick={() => update({page: String(page - 1)})}><ChevronLeft/></button>
            {page} / {Math.max(1, data.total_pages)}
            <button className="icon-btn" aria-label="Next page" disabled={page >= data.total_pages} onClick={() => update({page: String(page + 1)})}><ChevronRight/></button>
          </footer>
        </>}
    </section>
    {isGod && adding && <StudentForm close={() => setAdding(false)} saved={id => {setAdding(false); update({student: id})}}/>}
    {isGod && exporting && tab === 'applicants' && <ContactExport initialSubdomain={sub} close={() => setExporting(false)} />}
    {importResult && (
      <Modal title="CSV import results" onClose={() => setImportResult(null)}>
        <div className="form-stack">
          <div className="people-row people-label"><span>Rows</span><span>Created</span><span>Skipped</span><span>Errors</span></div>
          <div className="people-row">
            <span>{importResult.created + importResult.skipped + importResult.errors}</span>
            <span className={importResult.errors ? 'text-error' : ''}>{importResult.created}</span>
            <span>{importResult.skipped}</span>
            <span>{importResult.errors}</span>
          </div>
          {importError && <p role="alert" className="error">{importError}</p>}
          {importResult.results.length && (
            <div className="form-stack">
              <h3>Per-row results</h3>
              <table className="import-table">
                <thead><tr><th>Row</th><th>Name</th><th>Reg no.</th><th>Email</th><th>Status</th><th>Error</th></tr></thead>
                <tbody>
                  {importResult.results.map(r => (
                    <tr key={r.row}>
                      <td>{r.row}</td>
                      <td>{r.name}</td>
                      <td>{r.reg_no}</td>
                      <td>{r.email}</td>
                      <td className={r.status === 'created' ? 'text-ok' : r.status === 'skipped' ? 'text-warn' : 'text-error'}>
                        {r.reconciled ? 'created (existing account)' : r.status}
                      </td>
                      <td>{r.error || (r.user_id ? `UID ${r.user_id}` : '')}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="form-actions"><button className="btn primary" onClick={() => setImportResult(null)}>Done</button></div>
        </div>
      </Modal>
    )}
    {review ? <ReviewPanel key={review + '/' + roundId} id={review} number={roundId} close={closeReview} evaluation={evaluation}
      next={next ? () => update({review: next.id}, true) : undefined}/> :
      application ? <ApplicationPanel key={application} id={application} close={() => update({application: ''}, true)} review={openReview}/> :
      profile && <ProfilePanel key={profile} id={profile} close={() => update({student: ''}, true)} open={openApplication}/>}
  </div>
}

function GradeMcqs({round}: {round: Round}) {
  const api = useApi()
  const settings = useSettings()
  const action = useAction()
  const [confirm, setConfirm] = useState(false)
  if (!settings.data || settings.data.current_cycle !== round.cycle || settings.data.published_rounds.includes(round.number))
    return null
  return <div className="grading-actions">
    <span>{round.grading_in_progress ? 'MCQ grading is incomplete. Retry to finish.' :
      'Correct MCQs earn 1 mark each. Written answers need manual review.'}</span>
    <button className="btn" onClick={() => setConfirm(true)}>{round.grading_in_progress ? 'Retry grading' : 'Grade MCQs'}</button>
    {confirm && <Confirm title={'Grade MCQs for ' + roundName(round.number) + '?'}
      description="This checks assigned MCQs across the whole round, including attempts outside your filters. Written marks and manual totals stay unchanged. Apply cutoffs again for any changed scores."
      confirmLabel="Grade round" pending={action.pending} error={action.error}
      onClose={() => {action.clear(); setConfirm(false)}}
      onConfirm={async () => {
        if (await action.run(() => api.gradeMcqs(round.number), 'MCQ grading complete')) setConfirm(false)
      }}/>}
  </div>
}

export function initials(name?: string) {
  return name?.trim().split(/\s+/).slice(0, 2).map(s => s[0]).join('') || '?'
}
