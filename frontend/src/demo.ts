import { ApiError, type Api, type CatalogItem, type Domain, type EnrollmentSettings, type Question, type Round, type RoundConfig, type RoundResult } from './types'

import type { Admin, Decision, Filters, Review, Student, Summary } from './types'

const cycle = 2027
const key = 'ieeecs.admin.demo.v1'
const sampleNames = new Map([
  ['STU-104', 'Aarav Mehta'],
  ['STU-108', 'Ananya Iyer'],
  ['STU-112', 'Rohan Kapoor'],
  ['STU-117', 'Meera Nair'],
  ['STU-121', 'Kabir Shah'],
  ['STU-125', 'Diya Rao'],
])
const sampleApplications = [
  { application_id: 'APP-125', user_id: 'STU-125', subdomain_code: 'WEB' },
  { application_id: 'APP-126', user_id: 'STU-104', subdomain_code: 'CC' },
]
type CycleData = {
  rounds: Round[]
  questions: Question[]
  results: RoundResult[]
  roundConfigs?: RoundConfig[]
}
type State = CycleData & {
  admins?: Admin[]
  profiles?: Record<string, Student | null>
  decisions?: Record<string, Decision>
  resets?: string[]
  domains: Domain[]
  settings: EnrollmentSettings
  otherCycles?: Record<number, CycleData>
}

function defaultSettings(): EnrollmentSettings {
  return {
    current_cycle: cycle, quiz_grace_seconds: 15, enrollment_open: true,
    domain_selection_enabled: true, published_rounds: [], last_modified_at: null,
  }
}

function domain(code: string, name: string, desc: string, children: Record<string, string>): Domain {
  return {
    code,
    name,
    desc,
    subdomains: Object.entries(children).map(([id, label]) => ({
      code: id,
      name: label,
      domain_code: code,
      desc: '',
    })),
  }
}

function seed(): State {
  const domains = [
    domain('TECH', 'Technical', 'Build applications, solve problems and explore AI.', {
      WEB: 'Web Development',
      APP: 'App Development',
      CC: 'Competitive Coding',
      AIML: 'AI & ML',
    }),
    domain('DESIGN', 'Design', 'Shape the chapter’s digital and visual identity.', {
      UIUX: 'UI/UX Design',
      VIDEO: 'Video Editing',
    }),
    domain('MGMT', 'Management', 'Organize events and connect with our community.', {
      EVENTS: 'Events',
      PNM: 'Publicity and Marketing',
    }),
  ]
  const rounds: Round[] = [
    { number: 1, cycle, status: 'closed' },
    { number: 2, cycle, status: 'active' },
    { number: 3, cycle, status: 'draft' },
  ]
  const questions: Question[] = []
  function add(
    code: string,
    prompt: string,
    choices: string[],
    correct: string,
    task: string,
    interview: string,
  ) {
    const common = { cycle, subdomain_code: code }
    questions.push({
      ...common,
      id: code + '-1',
      round_number: 1,
      type: 'mcq',
      question: prompt,
      options: Object.fromEntries(choices.map((choice, i) => ['ABCD'[i], choice])),
      correct,
      timed: true,
      time_seconds: 30,
    })
    for (const [index, question] of [task, interview].entries()) {
      const round = index + 2
      questions.push({
        ...common,
        id: code + '-' + round,
        round_number: round,
        type: 'subjective',
        question,
        options: null,
        correct: null,
        timed: false,
        time_seconds: null,
      })
    }
  }
  add(
    'WEB',
    'Which HTTP status indicates a missing resource?',
    ['200', '302', '404', '500'],
    'C',
    'Build a responsive event registration page and share your repository.',
    'How would you prevent duplicate form submissions?',
  )
  add(
    'APP',
    'Which language is commonly used with Flutter?',
    ['Swift', 'Dart', 'Java', 'Kotlin'],
    'B',
    'Prototype a campus event calendar with offline access.',
    'How would you sync local edits after a network outage?',
  )
  add(
    'CC',
    'Which data structure follows first in, first out?',
    ['Stack', 'Queue', 'Heap', 'Tree'],
    'B',
    'Find the longest substring without repeating characters and explain your approach.',
    'When is a linear scan preferable to sorting?',
  )
  add(
    'AIML',
    'Which task predicts a continuous value?',
    ['Clustering', 'Classification', 'Regression', 'Tokenization'],
    'C',
    'Compare two approaches to predicting event turnout.',
    'How would you detect data leakage in a training pipeline?',
  )
  add(
    'UIUX',
    'What does a wireframe primarily describe?',
    ['Page structure', 'Final copy', 'Brand palette', 'Typography'],
    'A',
    'Design a mobile event check-in flow and share a prototype.',
    'How would you test whether students understand your navigation?',
  )
  add(
    'VIDEO',
    'What does FPS measure in a video?',
    ['Audio bitrate', 'Resolution', 'File size', 'Frame rate'],
    'D',
    'Edit a 30-second teaser for a student hackathon.',
    'How would you adapt a horizontal trailer for a vertical feed?',
  )
  add(
    'EVENTS',
    'Which document lists the timed sequence of an event?',
    ['Invoice', 'Run of show', 'Survey', 'Budget'],
    'B',
    'Plan the schedule and volunteer roles for a one-day workshop.',
    'A speaker cancels at short notice. How would you adapt the agenda?',
  )
  add(
    'PNM',
    'Which metric counts unique accounts that saw a post?',
    ['Reach', 'Impressions', 'Likes', 'Shares'],
    'A',
    'Write a three-post campaign for the chapter’s recruitment week.',
    'How would you connect a campaign to completed registrations?',
  )
  function sampleResult(id: number, subdomain: string, score: number, cutoff: number | null): RoundResult {
    const user = `STU-${id}`
    return {
      cycle, round_number: 1, application_id: `APP-${id}`, user_id: user,
      applicant_name: sampleNames.get(user) ?? null, subdomain_code: subdomain, score, cutoff,
      status: cutoff === null ? 'pending' : score >= cutoff ? 'qualified' : 'disqualified',
    }
  }
  const results = [
    sampleResult(104, 'WEB', 86, 80),
    sampleResult(108, 'CC', 79, 70),
    sampleResult(112, 'WEB', 72, null),
    sampleResult(117, 'CC', 61, 70),
    sampleResult(121, 'AIML', 54, null),
  ]
  return {
    domains, rounds, questions, results,
    settings: defaultSettings(),
  }
}

// Read a fresh snapshot for each call so mutations never alter cached query data.
function read(): State {
  const saved = localStorage.getItem(key)
  if (!saved) return seed()
  const state = JSON.parse(saved) as State
  // Older demo snapshots predate results and settings.
  state.results ??= []
  for (const result of state.results) {
    // Enrich older browser data without replacing the user's scores or guessing past cutoffs.
    result.applicant_name = state.profiles?.[result.user_id ?? '']?.name ??
      result.applicant_name ?? sampleNames.get(result.user_id ?? '') ?? null
    result.cutoff ??= null
  }
  state.settings = { ...defaultSettings(), ...state.settings }
  return state
}

function write(state: State) {
  localStorage.setItem(key, JSON.stringify(state))
}

function required<T>(item: T | undefined, label: string): T {
  if (!item) throw new ApiError(404, label + ' not found.')
  return item
}

function saveItem<T extends CatalogItem>(items: T[], value: T, editing: boolean) {
  const { code, name, desc } = value
  if (!name.trim() || !code.trim() || /[#/]/.test(code))
    throw new ApiError(422, 'Enter a valid name and code.')
  const existing = items.find((item) => item.code === code)
  if (editing) {
    Object.assign(required(existing, 'Item'), { name, desc })
  } else {
    if (existing) throw new ApiError(409, 'This code is already in use.')
    items.push(value)
  }
}

function findDomain(state: State, code: string) {
  return required(
    state.domains.find((domain) => domain.code === code),
    'Domain',
  )
}

function findRound(state: State, number: number) {
  return required(
    state.rounds.find((round) => round.number === number),
    'Round',
  )
}

function requireUnpublished(state: State, number: number) {
  if (state.settings.published_rounds.includes(number))
    throw new ApiError(409, 'Unpublish the round in Settings before changing scores, applying cutoffs or reopening it.')
}

function validatePublication(state: State, number: number) {
  if (findRound(state, number).status !== 'closed')
    throw new ApiError(409, 'Only closed rounds can be published.')
  const scores = state.results.filter((result) => result.round_number === number)
  if (!scores.length)
    throw new ApiError(409, 'Record scores and apply cutoffs before publishing this round.')
  if (scores.some((result) => result.status === 'pending'))
    throw new ApiError(409, 'Apply the cutoff for every subdomain with pending scores before publishing.')
}

function students(state: State): Student[] {
  const records = new Map<string, Student>()
  for (let n = 1; n <= 1248; n++) {
    const id = 'STU-' + n
    records.set(id, { id, name: sampleNames.get(id) ?? 'Sample student ' + n,
      email: 'student' + n + '@example.com', reg_no: '25BCE' + String(n).padStart(4, '0'),
      mobile_no: null })
  }
  for (const [id, profile] of Object.entries(state.profiles ?? {})) {
    if (profile) records.set(id, profile)
    else records.delete(id)
  }
  return [...records.values()]
}

function demoApps(state: State): Summary[] {
  if (state.settings.current_cycle !== cycle) return []
  const profiles = new Map(students(state).map(s => [s.id, s]))
  const apps = new Map<string, Summary>()
  for (const record of [...sampleApplications, ...state.results]) {
    const { application_id: id, user_id, subdomain_code } = record
    if (!user_id || !subdomain_code) continue
    apps.set(id, { id, cycle, user_id, user: profiles.get(user_id) ?? null,
      domain_code: 'TECH', subdomain_code, status: state.decisions?.[id] ?? 'in_progress' })
  }
  return [...apps.values()].sort((a,b) => a.id.localeCompare(b.id))
}

function selectedContacts(filters: Filters) {
  const state = read()
  const qualified = new Set(state.results.filter(r =>
    r.round_number === Number(filters.round) && r.status === 'qualified').map(r => r.application_id))
  const contacts = new Map<string, { id: string; fields: string[] }>()
  const missing = new Set<string>()
  for (const app of demoApps(state)) {
    if (filters.selection === 'accepted' ? app.status !== 'accepted' : !qualified.has(app.id)) continue
    if (!search(filters, app.user, app)) continue
    const { user, domain_code, subdomain_code } = app
    if (!user) { missing.add(app.user_id); continue }
    const domain = state.domains.find(d => d.code === domain_code)
    const sub = domain?.subdomains.find(s => s.code === subdomain_code)
    contacts.set(JSON.stringify([domain_code, subdomain_code, user.id]), {
      id: user.id, fields: [user.name, user.reg_no, user.email, user.mobile_no ?? '',
        domain?.name ?? domain_code, sub?.name ?? subdomain_code],
    })
  }
  const rows = [...contacts.values()].sort((a, b) =>
    a.fields[5].localeCompare(b.fields[5]) || a.fields[0].localeCompare(b.fields[0]))
  return { rows, missing_profiles: missing.size }
}

function search(filters: Filters, user: Student | null, app?: Summary) {
  return (!filters.domain || filters.domain === app?.domain_code) &&
    (!filters.subdomain || filters.subdomain === app?.subdomain_code) &&
    (!filters.status || filters.status === app?.status) &&
    [user?.name, user?.email, user?.reg_no, user?.mobile_no, user?.id, app?.id,
      app?.status, app?.domain_code, app?.subdomain_code].some(v =>
        v?.toLowerCase().includes((filters.q ?? '').toLowerCase()))
}

function paginate<T>(rows: T[], filters: Filters) {
  const page = Number(filters.page || 1), size = Number(filters.page_size || 25)
  return { items: rows.slice((page - 1) * size, page * size), total: rows.length,
    page, page_size: size, total_pages: Math.ceil(rows.length / size) }
}

function demoReview(state: State, app: Summary, number: number): Review {
  const round = findRound(state, number)
  const published = state.settings.published_rounds.includes(number)
  const result = state.results.find(r => r.application_id === app.id && r.round_number === number) ?? null
  const submitted = (number === 1 && !state.resets?.includes(app.id)) ||
    (number === 2 && ['APP-104', 'APP-108'].includes(app.id))
  const id = app.subdomain_code + '-' + number
  const question = state.questions.find(q => q.round_number === number && q.id === id) ?? null
  const response = number === 1 ? (app.id === 'APP-126' ? 'A' : app.subdomain_code === 'CC' ? 'B' : 'C') :
    app.subdomain_code === 'CC' ? 'I used a sliding window and stored each character’s last index.' :
      'I built the form with mobile breakpoints, inline validation and a confirmation screen.'
  return { ...app, result, published, round_number: number, round_status: round.status,
    mcq_grade: submitted && question?.type === 'mcq'
      ? { earned: Number(response === question.correct), possible: 1, written_questions: 0 } : null,
    can_score: round.status !== 'draft' && !published,
    attempt: submitted ? { started_at: '2027-01-12T09:00:00Z', expires_at: null, question_ids: [id] } : null,
    responses: submitted ? [{ id, question, response }] : [] }
}

function gradeDemoRound(state: State, number: number) {
  requireUnpublished(state, number)
  if (findRound(state, number).status !== 'closed') throw new ApiError(409, 'Close the round first.')
  for (const app of demoApps(state)) {
    const { mcq_grade: grade, result } = demoReview(state, app, number)
    if (!grade || grade.written_questions || (result && result.mcq_score == null)) continue
    if (result?.mcq_score === grade.earned) continue
    const marks = { score: grade.earned, mcq_score: grade.earned, status: 'pending' as const, cutoff: null }
    if (result) Object.assign(result, marks)
    else state.results.push({
      ...marks, cycle: app.cycle, round_number: number, application_id: app.id,
      applicant_name: app.user?.name ?? null, user_id: app.user_id, subdomain_code: app.subdomain_code,
    })
  }
}

const demoAdmins: Admin[] = [
  {id: 'demo', name: 'Demo Admin', email: 'admin@example.com', role: 'god'},
  ...Array.from({length: 11}, (_, i) => ({
    id: 'reviewer-' + (i + 1), name: 'Reviewer ' + (i + 1), email: 'reviewer' + (i + 1) + '@example.com',
    role: 'admin' as const, last_modified_at: '2027-01-01T00:00:00Z',
  })),
]

export const demoApi: Api = {
  async logout() {},
  async students(filters) {
    return paginate(students(read()).filter(s => search(filters, s)), filters)
  },
  async candidates(filters) {
    const state = read()
    const apps = demoApps(state).filter(a => search(filters, a.user, a))
    const ids = [...new Set(apps.map(a => a.user_id))]
    return paginate(ids.map(user_id => {
      const applications = apps.filter(a => a.user_id === user_id)
      return { user_id, cycle, applications, user: applications[0].user }
    }), filters)
  },
  async previewContacts(filters) {
    const {rows, missing_profiles} = selectedContacts(filters)
    return {students: new Set(rows.map(row => row.id)).size, rows: rows.length, missing_profiles}
  },
  async exportContacts(filters) {
    const {rows} = selectedContacts(filters)
    const cell = (value: string, index: number) => {
      const phone = index === 3 && /^\+91\d{10}$/.test(value)
      const prefix = !phone && /^(?:\s*[=+@-]|[\t\r\n])/.test(value) ? "'" : ''
      return '"' + prefix + value.replaceAll('"', '""') + '"'
    }
    const lines = rows.map(row => row.fields.map(cell).join(','))
    return new Blob(['\uFEFFName,Registration No.,Email,Mobile,Domain,Subdomain\r\n', lines.join('\r\n')], {type: 'text/csv'})
  },
  async candidate(id) {
    const state = read()
    return { user_id: id, cycle: state.settings.current_cycle,
      user: required(students(state).find(s => s.id === id), 'Student'),
      applications: demoApps(state).filter(a => a.user_id === id) }
  },
  async saveStudent(input, id) {
    const state = read()
    const profiles = students(state)
    const current = id ? required(profiles.find(s => s.id === id), 'Student') : null
    const user = { mobile_no: null, ...current, ...input, id: id ?? crypto.randomUUID() } as Student
    if (!user.name || !user.email || !user.reg_no)
      throw new ApiError(422, 'Complete all required fields.')
    if (profiles.some(s => s.id !== id && (s.email.toLowerCase() === user.email.toLowerCase() || s.reg_no === user.reg_no)))
      throw new ApiError(409, 'That email or registration number is already in use.')
    state.profiles ??= {}
    state.profiles[user.id] = user
    for (const r of state.results) if (r.user_id === id) r.applicant_name = user.name
    write(state)
    return user
  },
  async deleteStudent(id) {
    const state = read()
    if (sampleNames.has(id)) throw new ApiError(409, 'This student has applications on file.')
    state.profiles ??= {}
    state.profiles[id] = null
    write(state)
  },
  async importStudents() {
    return { created: 0, skipped: 0, errors: 0, results: [] }
  },
  async applications(filters) {
    return paginate(demoApps(read()).filter(a => search(filters, a.user, a)), filters)
  },
  async application(id) {
    const state = read()
    const app = required(demoApps(state).find(a => a.id === id), 'Application')
    return { ...app, rounds: state.rounds.map(({number, status}) => {
      const {attempt, result} = demoReview(state, app, number)
      return {number, status, attempt, result}
    }) }
  },
  async decide(id, status, expected) {
    const state = read()
    const app = required(demoApps(state).find(a => a.id === id), 'Application')
    if (app.status !== expected) throw new ApiError(409, 'The decision changed. Review the latest status.')
    state.decisions ??= {}
    state.decisions[id] = status
    write(state)
  },
  async submissions(round, filters) {
    const state = read()
    return paginate(demoApps(state).filter(a => search(filters, a.user, a))
      .map(a => demoReview(state, a, round))
      .filter(a => a.responses.length && (!filters.scored || String(!!a.result) === filters.scored)), filters)
  },
  async review(id, round) {
    const state = read()
    return demoReview(state, required(demoApps(state).find(a => a.id === id), 'Application'), round)
  },
  async resetQuiz(id) {
    const state = read()
    const row = demoReview(state, required(demoApps(state).find(a => a.id === id), 'Application'), 1)
    if (row.published || row.round_status !== 'active' || (row.result && (row.result.mcq_score == null || row.result.written_score != null)) || !row.attempt)
      throw new ApiError(409, 'This attempt cannot be reset.')
    state.results = state.results.filter(r => !(r.application_id === id && r.round_number === 1))
    state.resets = [...(state.resets ?? []), id]
    write(state)
  },
  async login() {
    return demoAdmins[0]
  },
  async admins() {
    return read().admins ?? demoAdmins
  },
  async addAdmin({ name, email }) {
    const state = read()
    state.admins ??= [...demoAdmins]
    if (state.admins.some(a => a.email.toLowerCase() === email.toLowerCase()))
      throw new ApiError(409, 'This account already has admin access.')
    const now = new Date().toISOString()
    const admin: Admin = { id: 'demo-' + crypto.randomUUID(), name, email, role: 'admin', created_at: now, last_modified_at: now }
    state.admins.push(admin)
    write(state)
    return admin
  },
  async changeRole(target, role) {
    const state = read()
    state.admins ??= demoAdmins.map(record => ({...record}))
    const admin = required(state.admins.find(a => a.id === target.id), 'Admin')
    if (admin.id === 'demo' || target.last_modified_at !== admin.last_modified_at)
      throw new ApiError(409, 'Cannot change this role. Refresh and try again.')
    admin.role = role
    admin.last_modified_at = new Date().toISOString()
    write(state)
  },
  async firstScore(review, score) {
    const latest = await demoApi.review(review.id, review.round_number)
    if (latest.result || !latest.responses.length) throw new ApiError(409, 'This submission cannot be scored.')
    await demoApi.saveResult(review.round_number, review.id, review.user_id, score)
  },
  async config() {
    const { current_cycle, enrollment_open, domain_selection_enabled } = read().settings
    return { current_cycle, flags: { enrollment_open, domain_selection_enabled } }
  },
  async counts() {
    const state = read()
    return { students: students(state).length, admins: (state.admins ?? demoAdmins).length }
  },
  async domains() {
    return read().domains
  },
  async rounds() {
    return read().rounds
  },
  async roundConfigs(round) {
    const state = read()
    findRound(state, round)
    return (state.roundConfigs ?? []).filter(c => c.round_number === round)
  },
  async saveRoundConfig(round, code, mcq, subjective, version) {
    const state = read()
    if (findRound(state, round).status !== 'draft') throw new ApiError(409, 'Only draft rounds allow this action.')
    if (!state.domains.some(d => d.subdomains.some(s => s.code === code))) throw new ApiError(404, 'Subdomain not found.')
    if (![mcq, subjective].every(n => Number.isInteger(n) && n >= 0)) throw new ApiError(422, 'Use non-negative whole numbers.')
    state.roundConfigs ??= []
    const existing = state.roundConfigs.find(c => c.round_number === round && c.subdomain_code === code)
    if (existing ? existing.last_modified_at !== version : version !== undefined) throw new ApiError(409, 'Configuration changed. Refresh and try again.')
    const now = new Date().toISOString()
    const record = {cycle: state.settings.current_cycle, round_number: round, subdomain_code: code, mcq_count: mcq, subjective_count: subjective, created_at: existing?.created_at ?? now, last_modified_at: now}
    if (existing) Object.assign(existing, record)
    else state.roundConfigs.push(record)
    write(state)
  },
  async deleteRoundConfig(round, code, version) {
    const state = read()
    if (findRound(state, round).status !== 'draft') throw new ApiError(409, 'Only draft rounds allow this action.')
    if (!(state.roundConfigs ?? []).some(c => c.round_number === round && c.subdomain_code === code && c.last_modified_at === version)) throw new ApiError(409, 'Configuration changed. Refresh and try again.')
    state.roundConfigs = (state.roundConfigs ?? []).filter(c => c.round_number !== round || c.subdomain_code !== code)
    write(state)
  },
  async questions(round, subdomain) {
    const { domains, questions } = read()
    const codes = new Set(domains.flatMap((domain) => domain.subdomains.map((sub) => sub.code)))
    return questions.filter(
      (q) =>
        (round === undefined || q.round_number === round) &&
        (subdomain ? q.subdomain_code === subdomain : codes.has(q.subdomain_code)),
    )
  },

  async saveDomain(value, editing) {
    const state = read()
    saveItem(state.domains, { ...value, subdomains: [] }, editing)
    write(state)
  },
  async deleteDomain(code) {
    const state = read()
    const item = findDomain(state, code)
    if (item.subdomains.length) throw new ApiError(409, 'Remove the subdomains first.')
    state.domains = state.domains.filter((domain) => domain !== item)
    write(state)
  },
  async saveSubdomain(parent, value, editing) {
    const state = read()
    if (!editing && state.domains.some(domain => domain.subdomains.some(sub => sub.code === value.code)))
      throw new ApiError(409, 'That subdomain code is already in use. Choose a unique code across all domains.')
    saveItem(findDomain(state, parent).subdomains, { ...value, domain_code: parent }, editing)
    write(state)
  },
  async deleteSubdomain(parent, code) {
    const state = read()
    const domain = findDomain(state, parent)
    const item = required(
      domain.subdomains.find((sub) => sub.code === code),
      'Subdomain',
    )
    const linked = [state, ...Object.values(state.otherCycles ?? {})].some(data =>
      data.questions.some(q => q.subdomain_code === code) || data.results.some(r => r.subdomain_code === code))
    if (linked || sampleApplications.some(a => a.subdomain_code === code))
      throw new ApiError(409, 'This subdomain has applications or questions on file and cannot be deleted.')
    domain.subdomains = domain.subdomains.filter((sub) => sub !== item)
    write(state)
  },

  async createRound(number) {
    const state = read()
    if (!Number.isInteger(number) || number < 1 || number > 99)
      throw new ApiError(422, 'Use a whole number from 1 to 99.')
    if (state.rounds.some((round) => round.number === number))
      throw new ApiError(409, 'Round already exists.')
    state.rounds.push({ number, cycle: state.settings.current_cycle, status: 'draft' })
    state.rounds.sort((a, b) => a.number - b.number)
    write(state)
  },
  async updateRound(number, status) {
    const state = read()
    const round = findRound(state, number)
    if (status === round.status) return
    requireUnpublished(state, number)
    if (status !== (round.status === 'active' ? 'closed' : 'active'))
      throw new ApiError(409, 'Invalid status change.')
    if (status === 'active' && state.rounds.some((item) => item.status === 'active')) {
      throw new ApiError(409, 'Close the active round before starting another one.')
    }
    round.status = status
    if (status === 'closed') gradeDemoRound(state, number)
    write(state)
  },
  async gradeMcqs(number) {
    const state = read()
    gradeDemoRound(state, number)
    write(state)
  },
  async deleteRound(number) {
    const state = read()
    const round = findRound(state, number)
    if (round.status !== 'draft') throw new ApiError(409, 'Only drafts can be deleted.')
    if (state.questions.some((q) => q.round_number === number))
      throw new ApiError(409, 'Remove the questions first.')
    if ((state.roundConfigs ?? []).some(c => c.round_number === number)) throw new ApiError(409, 'Remove the round configurations first.')
    state.rounds = state.rounds.filter((item) => item !== round)
    write(state)
  },

  async saveQuestion({ round, subdomain, ...fields }, id) {
    const state = read()
    findRound(state, round)
    const subs = state.domains.flatMap((item) => item.subdomains)
    required(
      subs.find((item) => item.code === subdomain),
      'Subdomain',
    )
    const { question, timed, time_seconds, type, options, correct } = fields
    if (!question.trim()) throw new ApiError(422, 'Enter the question text.')
    if (
      timed ? !Number.isInteger(time_seconds) || !time_seconds || time_seconds < 1 : time_seconds !== null
    ) {
      throw new ApiError(422, 'Enter a positive whole number of seconds or turn the timer off.')
    }
    if (type === 'mcq') {
      if (!options || Object.keys(options).length < 2 || !correct || !Object.hasOwn(options, correct)) {
        throw new ApiError(422, 'Add at least two options and select the correct answer.')
      }
    } else if (options || correct) throw new ApiError(422, 'Subjective questions have no answer options.')
    if (id) {
      const existing = state.questions.find(
        (q) => q.id === id && q.round_number === round && q.subdomain_code === subdomain,
      )
      Object.assign(required(existing, 'Question'), fields)
    } else {
      state.questions.push({
        ...fields,
        id: crypto.randomUUID(),
        cycle: state.settings.current_cycle,
        round_number: round,
        subdomain_code: subdomain,
      })
    }
    write(state)
  },
  async deleteQuestion({ id, round_number, subdomain_code }) {
    const state = read()
    if (findRound(state, round_number).status !== 'draft')
      throw new ApiError(409, 'Only draft rounds allow deletion.')
    const question = state.questions.find(
      (q) => q.id === id && q.round_number === round_number && q.subdomain_code === subdomain_code,
    )
    required(question, 'Question')
    state.questions = state.questions.filter((q) => q !== question)
    write(state)
  },

  async results(round) {
    const state = read()
    findRound(state, round)
    return state.results.filter((r) => r.round_number === round).sort((a, b) => b.score - a.score)
  },
  async userResults(round, userId) {
    const state = read()
    findRound(state, round)
    if (!state.results.some((r) => r.user_id === userId) &&
        !(state.settings.current_cycle === cycle && sampleApplications.some((a) => a.user_id === userId)))
      throw new ApiError(404, 'User not found.')
    return state.results.filter((r) => r.round_number === round && r.user_id === userId).sort((a, b) => b.score - a.score)
  },
  async saveResult(round, applicationId, userId, score) {
    const state = read()
    if (findRound(state, round).status === 'draft') throw new ApiError(409, 'Activate the round first.')
    requireUnpublished(state, round)
    if (!Number.isFinite(score) || score < 0 || score > 9999.9)
      throw new ApiError(422, 'Enter a score from 0 to 9999.9.')
    const result = state.results.find((r) => r.round_number === round && r.application_id === applicationId)
    const application = result ?? state.results.find((r) => r.application_id === applicationId) ??
      (state.settings.current_cycle === cycle && sampleApplications.find((a) => a.application_id === applicationId))
    if (!application || application.user_id !== userId) throw new ApiError(404, 'Application not found.')
    if (result) {
      if (result.score === score) return
      result.score = score
      result.mcq_score = null
      result.written_score = null
      result.status = 'pending'
      result.cutoff = null
    } else {
      state.results.push({ cycle: state.settings.current_cycle, round_number: round, application_id: applicationId, user_id: userId,
        applicant_name: students(state).find(s => s.id === userId)?.name ?? null, subdomain_code: application.subdomain_code,
        score, status: 'pending', cutoff: null })
    }
    write(state)
  },
  async applyCutoff(round, subdomain, cutoff) {
    const state = read()
    if (findRound(state, round).status !== 'closed') throw new ApiError(409, 'Close the round first.')
    requireUnpublished(state, round)
    if (!state.domains.some((d) => d.subdomains.some((s) => s.code === subdomain)))
      throw new ApiError(404, 'Subdomain not found.')
    if (!Number.isFinite(cutoff) || cutoff < 0 || cutoff > 9999.9)
      throw new ApiError(422, 'Enter a cutoff from 0 to 9999.9.')
    let qualified = 0
    let disqualified = 0
    for (const result of state.results) {
      if (result.round_number !== round || result.subdomain_code !== subdomain) continue
      result.cutoff = cutoff
      if (result.score >= cutoff) { result.status = 'qualified'; qualified++ }
      else { result.status = 'disqualified'; disqualified++ }
    }
    write(state)
    return { round_number: round, subdomain, cutoff, qualified, disqualified, skipped: 0 }
  },
  async settings() {
    return read().settings
  },
  async saveSettings(settings, version) {
    const state = read()
    if (version !== undefined && version !== state.settings.last_modified_at)
      throw new ApiError(409, 'Another admin updated the settings. Review the latest values before saving again.')
    const next = { ...state.settings, ...settings, last_modified_at: new Date().toISOString() }
    if (!Number.isInteger(next.current_cycle) || next.current_cycle < 1000 || next.current_cycle > 9999)
      throw new ApiError(422, 'Enter a four-digit enrollment year.')
    if (!Number.isInteger(next.quiz_grace_seconds) || next.quiz_grace_seconds < 0 || next.quiz_grace_seconds > 2147483647)
      throw new ApiError(422, 'Enter a valid number of seconds.')
    if (next.current_cycle !== state.settings.current_cycle) {
      if (settings.published_rounds?.length)
        throw new ApiError(409, 'Save the new cycle before publishing results.')
      const { rounds, questions, results, roundConfigs } = state
      state.otherCycles ??= {}
      state.otherCycles[state.settings.current_cycle] = { rounds, questions, results, roundConfigs }
      Object.assign(state, state.otherCycles[next.current_cycle] ?? { rounds: [], questions: [], results: [], roundConfigs: [] })
      delete state.otherCycles[next.current_cycle]
      next.published_rounds = []
    } else if (settings.published_rounds) {
      next.published_rounds = [...new Set(settings.published_rounds)].sort((a, b) => a - b)
      for (const number of next.published_rounds) validatePublication(state, number)
    }
    state.settings = next
    write(state)
    return next
  },
}
