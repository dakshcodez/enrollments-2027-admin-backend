import { demoApi } from './demo'
import { apiBase } from './runtime'
import type { AccountCounts, Candidate, Detail, ExportPreview, Filters, ImportResult, Page, Review, Student, Submission, Summary } from './types'
import { ApiError, type Admin, type Api, type Config, type CutoffResult, type Domain, type EnrollmentSettings, type Question, type Round, type RoundConfig, type RoundResult } from './types'

export { ApiError, type Api } from './types'

const messages: Record<string, string> = {
  permission_denied: 'Your role does not allow this action. Refresh to see your current access.',
  admin_role_changed: 'This role changed while you were editing. Review the current role and try again.',
  admin_domain_not_allowed: 'This email domain is not allowed for portal sign-in.',
  admin_already_exists: 'This account already has admin access.',
  admin_account_disabled: 'This Firebase account is disabled.',
  admin_identity_mismatch: 'Check the account email and UID in Firebase before adding this admin.',
  admin_firebase_unavailable: 'Could not set up the Firebase account. Check Firebase permissions and retry.',
  cannot_change_own_role: 'Ask another super admin to change your role.',
  score_already_recorded: 'This submission has already been scored. Only a super admin can change it.',
  no_submitted_answers: 'This application has no submitted answers to score.',
  mcq_score_fixed: 'MCQ marks are calculated automatically.',
  session_ended: 'This session has ended. Sign in again.',
  user_has_applications: 'This student has applications on file and cannot be deleted.',
  user_already_exists: 'That email or registration number is already in use.',
  application_changed: 'Another admin changed this decision. Review the latest status and try again.',
  ambiguous_application_id: 'Multiple students share this application ID. Resolve the duplicate before reviewing.',
  not_listed: 'This Google account does not have admin access.',
  invalid_token: 'Your session expired. Sign in again.',
  email_domain_not_allowed: 'Sign in with an approved university account.',
  email_not_verified: 'Verify your email address before signing in.',
  google_sign_in_required: 'Use Google to sign in.',
  auth_unavailable: 'Sign-in is unavailable. Try again later.',
  database_unavailable: 'The database is unavailable. Try again in a moment.',
  domain_has_subdomains: 'Remove the subdomains first.',
  subdomain_already_exists: 'That subdomain code is already in use. Choose a unique code across all domains.',
  subdomain_in_use: 'This subdomain has applications or questions on file and cannot be deleted.',
  another_round_active: 'Close the active round before starting another one.',
  invalid_status_transition: 'This status change is unavailable. Refresh the rounds list.',
  round_has_configurations: 'Remove the round configurations first.',
  round_config_changed: 'The configuration or round changed. Refresh and review before saving.',
  round_config_exists: 'A configuration already exists. Refresh and review it.',
  round_has_questions: 'Remove the questions from this round first.',
  round_not_draft: 'Only draft rounds allow this action.',
  flags_changed: 'Another admin updated the settings. Review the latest values before saving again.',
  round_not_closed: 'The round must be active for scoring and closed for cutoffs or publication.',
  grading_in_progress: 'Finish MCQ grading in Candidates → Evaluation before continuing.',
  cutoff_in_progress: 'Finish the current cutoff before grading MCQs.',
  mixed_attempt_required: 'The assigned questions changed. Refresh the review before scoring.',
  round_has_no_results: 'Record scores and apply cutoffs before publishing this round.',
  round_has_pending_results: 'Apply the cutoff for every subdomain with pending scores before publishing.',
  round_published: 'Unpublish the round in Settings before changing scores, applying cutoffs or reopening it.',
  round_changed: 'The round changed. Review its current status and results before trying again.',
  round_not_found: 'This round is unavailable in the current cycle. Refresh the list.',
}

function detailMessage(detail: unknown, status: number): string {
  if (typeof detail === 'string' && detail) {
    return messages[detail] ?? detail[0].toUpperCase() + detail.slice(1).replaceAll('_', ' ')
  }
  if (Array.isArray(detail) && typeof detail[0]?.msg === 'string') {
    const field = detail[0].loc?.at(-1)
    return field ? `${field}: ${detail[0].msg}` : detail[0].msg
  }
  return `The server could not complete this request (HTTP ${status}).`
}

function questionParams(round?: number, subdomain?: string) {
  const params = new URLSearchParams()
  if (round !== undefined) params.set('round', String(round))
  if (subdomain) params.set('subdomain', subdomain)
  return params.size ? `?${params}` : ''
}

const segment = encodeURIComponent

type FlagsResponse = Omit<EnrollmentSettings, 'published_rounds'> & {
  published_rounds: string
}

function parseFlags(flags: FlagsResponse): EnrollmentSettings {
  const parts = typeof flags.published_rounds === 'string' && flags.published_rounds.trim()
    ? flags.published_rounds.split(',').map((part) => part.trim()) : []
  if (!Number.isInteger(flags.current_cycle) || flags.current_cycle < 1000 || flags.current_cycle > 9999 ||
      !Number.isInteger(flags.quiz_grace_seconds) || flags.quiz_grace_seconds < 0 ||
      (flags.last_modified_at != null && typeof flags.last_modified_at !== 'string') ||
      typeof flags.enrollment_open !== 'boolean' || typeof flags.domain_selection_enabled !== 'boolean' ||
      typeof flags.published_rounds !== 'string' || parts.some((part) => !/^[0-9]{1,2}$/.test(part) || Number(part) < 1)) {
    throw new ApiError(502, 'The settings response does not match the backend format. Check the current settings before saving again.')
  }
  return {
    current_cycle: flags.current_cycle,
    quiz_grace_seconds: flags.quiz_grace_seconds,
    enrollment_open: flags.enrollment_open,
    domain_selection_enabled: flags.domain_selection_enabled,
    published_rounds: [...new Set(parts.map(Number))].sort((a, b) => a - b),
    last_modified_at: flags.last_modified_at ?? null,
  }
}

export function createApi(getToken: (() => Promise<string>) | null): Api {
  if (!getToken) return demoApi
  const session = new AbortController()

  async function send(path: string, method = 'GET', body?: unknown, version?: string | null): Promise<Response> {
    const headers = new Headers()
    const isFormData = body instanceof FormData
    if (!isFormData) headers.set('Content-Type', 'application/json')
    if (version !== undefined) headers.set('If-Match', version ?? 'initial')
    if (getToken && path !== '/config') headers.set('Authorization', `Bearer ${await getToken()}`)

    let response: Response
    try {
      response = await fetch(apiBase + path, {
        method,
        headers,
        body: isFormData ? body : JSON.stringify(body),
        cache: 'no-store',
        signal: path === '/admin/logout' ? AbortSignal.timeout(8000)
          : AbortSignal.any([session.signal, AbortSignal.timeout(20000)]),
      })
    } catch {
      throw new ApiError(0, 'Could not reach the enrollment server. Check your connection and try again.')
    }
    if (!response.ok) {
      const data = await response.json().catch(() => null)
      if (data?.detail === 'permission_denied') window.dispatchEvent(new Event('refresh-access'))
      throw new ApiError(response.status, detailMessage(data?.detail, response.status), data?.detail)
    }
    return response
  }

  async function request<T>(path: string, method = 'GET', body?: unknown, version?: string | null): Promise<T> {
    const response = await send(path, method, body, version)
    if (response.status === 204) return undefined as T
    const data = await response.json().catch(() => null)
    if (data === null) throw new ApiError(502, 'Unexpected server response. Check the API address.')
    return data
  }

  async function write(path: string, method: 'POST' | 'PUT' | 'DELETE', body?: unknown) {
    await request(path, method, body)
  }

  const list = <T>(path: string, filters: Filters) =>
    request<Page<T>>('/admin/' + path + '?' + new URLSearchParams(filters))
  const application = (id: string) => '/admin/applications/' + segment(id)
  return {
    logout() {
      session.abort()
      return write('/admin/logout', 'POST')
    },
    candidates: filters => list<Candidate>('candidates', filters),
    previewContacts: filters => request<ExportPreview>('/admin/candidates/export?' + new URLSearchParams({ ...filters, preview: 'true' })),
    async exportContacts(filters) {
      const response = await send('/admin/candidates/export?' + new URLSearchParams(filters))
      if (!response.headers.get('Content-Type')?.startsWith('text/csv'))
        throw new ApiError(502, 'Expected a CSV file from the server.')
      return response.blob()
    },
    admins: () => request<Admin[]>('/admin/admins'),
    addAdmin: input => request<Admin>('/admin/admins', 'POST', input),
    changeRole: (target, role) => write('/admin/admins/' + segment(target.id) + '/role', 'PUT', {
      role, last_modified_at: target.last_modified_at,
    }),
    candidate: id => request<Candidate>('/admin/candidates/' + segment(id)),
    students: filters => list<Student>('users', filters),
    saveStudent: (value, id) => id
      ? request<Student>('/admin/user/' + segment(id), 'PUT', value)
      : request<Student>('/admin/user', 'POST', value),
    deleteStudent: id => write('/admin/user/' + segment(id), 'DELETE'),
    importStudents: async (file) => {
      const form = new FormData()
      form.set('file', file)
      return request<ImportResult>('/admin/users/batch-import', 'POST', form)
    },
    applications: filters => list<Summary>('applications', filters),
    application: id => request<Detail>(application(id)),
    decide: (id, status, expected_status) => write(application(id), 'PUT', { status, expected_status }),
    submissions: (round, filters) => list<Submission>('applications/responses/round/' + round, filters),
    review: (id, round) => request<Review>(application(id) + '/responses/round/' + round),
    resetQuiz: id => write(application(id) + '/responses/round/1', 'DELETE'),
    async login(isRestore) {
      const data = await request<{ status: string; user?: Admin }>(
        isRestore ? '/admin/me' : '/admin/login',
        isRestore ? 'GET' : 'POST',
      )
      // The sign-in endpoint can report a denied login in a successful HTTP response.
      if (data.status !== 'registered' || !data.user) throw new ApiError(403, messages.not_listed)
      return { ...data.user, role: data.user.role === 'god' ? 'god' : 'admin' }
    },
    config: () => request<Config>('/config'),
    counts: () => request<AccountCounts>('/admin/counts'),
    domains: () => request<Domain[]>('/admin/domains'),
    rounds: () => request<Round[]>('/admin/rounds'),
    roundConfigs: round => request<RoundConfig[]>(`/admin/round/${round}/configurations`),
    saveRoundConfig: (round, code, mcq, subjective, version) => write(`/admin/round/${round}/configurations/${segment(code)}`, version ? 'PUT' : 'POST', { mcq_count: mcq, subjective_count: subjective, last_modified_at: version ?? null }),
    deleteRoundConfig: (round, code, version) => write(`/admin/round/${round}/configurations/${segment(code)}`, 'DELETE', { last_modified_at: version }),
    questions: (round, subdomain) =>
      request<Question[]>('/admin/questions' + questionParams(round, subdomain)),

    saveDomain({ code, name, desc }, editing) {
      return editing
        ? write(`/admin/domain/${segment(code)}`, 'PUT', { name, desc })
        : write('/admin/domain', 'POST', { code, name, desc })
    },
    deleteDomain: (code) => write(`/admin/domain/${segment(code)}`, 'DELETE'),
    saveSubdomain(parent, { code, name, desc }, editing) {
      return write(`/admin/domain/${segment(parent)}/subdomain/${segment(code)}`, editing ? 'PUT' : 'POST', {
        name,
        desc,
      })
    },
    deleteSubdomain: (parent, code) =>
      write(`/admin/domain/${segment(parent)}/subdomain/${segment(code)}`, 'DELETE'),

    createRound: (number) => write(`/admin/round/${number}`, 'POST'),
    updateRound: (number, status) => write(`/admin/round/${number}`, 'PUT', { status }),
    gradeMcqs: number => write(`/admin/round/${number}`, 'PUT', { status: 'closed', grade_mcqs: true }),
    deleteRound: (number) => write(`/admin/round/${number}`, 'DELETE'),

    saveQuestion(value, id) {
      if (!id) return write('/admin/question', 'POST', value)
      // The composite key belongs in the URL on replace and delete.
      const { round, subdomain, ...fields } = value
      return write(`/admin/question/${segment(id)}${questionParams(round, subdomain)}`, 'PUT', fields)
    },
    deleteQuestion: ({ id, round_number, subdomain_code }) =>
      write(`/admin/question/${segment(id)}${questionParams(round_number, subdomain_code)}`, 'DELETE'),

    results: (round) => request<RoundResult[]>(`/admin/results/round/${round}`),
    userResults: (round, userId) =>
      request<RoundResult[]>(`/admin/results/round/${round}/user/${segment(userId)}`),
    saveResult: (round, applicationId, userId, score, kind) =>
      write(`/admin/results/round/${round}/application/${segment(applicationId)}`, 'POST', {
        user_id: userId,
        ...(kind === 'written' ? { written_score: score } : { score }),
      }),
    firstScore: (review, score) =>
      write(application(review.id) + '/responses/round/' + review.round_number + '/score', 'POST', {
        user_id: review.user_id,
        ...(review.mcq_grade?.written_questions ? { written_score: score } : { score }),
      }),
    applyCutoff: (round, subdomain, cutoff) =>
      request<CutoffResult>(`/admin/results/round/${round}/apply-cutoff`, 'POST', { subdomain, cutoff }),
    async settings() {
      return parseFlags(await request<FlagsResponse>('/admin/flags'))
    },
    async saveSettings(settings, version) {
      return parseFlags(await request<FlagsResponse>('/admin/flags', 'PUT', settings, version))
    },
  }
}
