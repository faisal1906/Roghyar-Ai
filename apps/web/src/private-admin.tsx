import { useEffect, useRef, useState, type FormEvent } from 'react';
import './private-admin.css';

type Section = 'appointments' | 'doctors' | 'schedules' | 'proposals' | 'audit';
type RecordRow = Record<string, unknown>;
type FacilityPage = { facility: string; role: string; records: RecordRow[] };
const sections: ReadonlyArray<{ key: Section; label: string }> = [
  { key: 'appointments', label: 'Appointments' }, { key: 'doctors', label: 'Doctors' },
  { key: 'schedules', label: 'Schedules' }, { key: 'proposals', label: 'Requests' }, { key: 'audit', label: 'Audit' },
];
const columnLabels: Record<Section, Record<string, string>> = {
  appointments: { id: 'Appointment', doctor_id: 'Doctor', slot_start: 'Start', slot_end: 'End', status: 'Status' },
  doctors: { id: 'Doctor', full_name: 'Name', specialty: 'Specialty', published: 'Published', verified: 'Verified' },
  schedules: { doctor_id: 'Doctor', revision: 'Revision', expires_at: 'Review expiry' },
  proposals: { recorded_at: 'Submitted', action: 'Request', target: 'Doctor', status: 'Review status', doctor_revision: 'Candidate revision' },
  audit: { recorded_at: 'Time', actor: 'Actor', action: 'Action', target: 'Target' },
};
const requestActions = [
  ['doctor_proposal', 'New doctor profile'], ['doctor_correction', 'Doctor profile correction'],
  ['doctor_withdrawal', 'Doctor withdrawal'], ['schedule_proposal', 'New schedule'],
  ['schedule_correction', 'Schedule correction'], ['schedule_withdrawal', 'Schedule withdrawal'],
] as const;
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function errorMessage(status: number) {
  if (status === 401) return 'Staff sign-in is required.';
  if (status === 403) return 'Your staff role cannot open this section.';
  if (status === 404) return 'The record was not found for your facility.';
  if (status === 409) return 'This change conflicts with the current record state. Refresh and review before trying again.';
  if (status === 422) return 'Check the highlighted fields and try again.';
  return 'Administration data is temporarily unavailable.';
}

function valueLabel(key: string, value: unknown) {
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (typeof value !== 'string' && typeof value !== 'number') return 'Unavailable';
  if (typeof value === 'string' && ['slot_start', 'slot_end', 'expires_at', 'recorded_at'].includes(key)) {
    const instant = new Date(value);
    if (Number.isFinite(instant.valueOf())) {
      return new Intl.DateTimeFormat('en-PK', {
        dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Karachi',
      }).format(instant);
    }
  }
  return String(value).replaceAll('_', ' ');
}

function parsePage(input: unknown): FacilityPage {
  if (!input || typeof input !== 'object') throw new Error();
  const { facility, role, records } = input as Partial<FacilityPage>;
  if (typeof facility !== 'string' || typeof role !== 'string' || !Array.isArray(records)
      || records.length > 50 || records.some((row) => !row || typeof row !== 'object' || Array.isArray(row))) {
    throw new Error();
  }
  return { facility, role, records };
}

/** Reuses one idempotency key until the server gives a definitive answer, so a lost response cannot duplicate a change. */
function useReplayKeys() {
  const keys = useRef(new Map<string, string>());
  return {
    take(scope: string) {
      let key = keys.current.get(scope);
      if (!key) { key = crypto.randomUUID().replaceAll('-', ''); keys.current.set(scope, key); }
      return key;
    },
    settle(scope: string) { keys.current.delete(scope); },
    clear() { keys.current.clear(); },
  };
}

export function PrivateAdmin() {
  const [token, setToken] = useState<string>();
  const [section, setSection] = useState<Section>('appointments');
  const [page, setPage] = useState<FacilityPage>();
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [action, setAction] = useState<string>('doctor_correction');
  const heading = useRef<HTMLHeadingElement>(null);
  const replay = useReplayKeys();

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    setLoading(true);
    setPage(undefined);
    void (async () => {
      try {
        const response = await fetch('/admin/' + section, {
          cache: 'no-store', credentials: 'omit', signal: controller.signal,
          headers: { Authorization: 'Bearer ' + token },
        });
        if (controller.signal.aborted) return;
        if (!response.ok) {
          if (response.status === 401) setToken(undefined);
          setMessage(errorMessage(response.status));
          return;
        }
        const result = parsePage(await response.json());
        if (!controller.signal.aborted) setPage(result);
      } catch {
        if (!controller.signal.aborted) setMessage(errorMessage(503));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    return () => controller.abort();
  }, [token, section, refresh]);

  async function mutate(scope: string, path: string, method: 'POST' | 'PATCH', body: unknown, success: (result: RecordRow) => string) {
    if (!token || busy) return;
    setBusy(true);
    setMessage('');
    try {
      const response = await fetch(path, {
        method, cache: 'no-store', credentials: 'omit', body: JSON.stringify(body),
        headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json', 'Idempotency-Key': replay.take(scope) },
      });
      replay.settle(scope);
      if (!response.ok) {
        if (response.status === 401) setToken(undefined);
        setMessage(errorMessage(response.status));
        return;
      }
      const result: unknown = await response.json();
      if (!result || typeof result !== 'object') throw new Error();
      setMessage(success(result as RecordRow));
      setRefresh((value) => value + 1);
    } catch {
      // The key is kept: retrying the same change replays the original result instead of duplicating it.
      setMessage('The change could not be confirmed. Retry to check the original result.');
    } finally {
      setBusy(false);
    }
  }

  function submitRequest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const target = String(data.get('target') ?? '').trim();
    const evidence = String(data.get('evidence') ?? '').trim().toLowerCase();
    const revision = String(data.get('revision') ?? '').trim();
    const scheduleText = String(data.get('schedule') ?? '').trim();
    const needsSchedule = action === 'schedule_proposal' || action === 'schedule_correction';
    const needsRevision = !action.endsWith('_proposal');
    let schedule: unknown;
    try {
      schedule = needsSchedule ? JSON.parse(scheduleText) : undefined;
    } catch {
      setMessage('Schedule must be valid JSON.');
      return;
    }
    if (!uuidPattern.test(target) || !/^[0-9a-f]{64}$/.test(evidence)
        || (needsRevision && !/^[1-9][0-9]{0,8}$/.test(revision))) {
      setMessage(errorMessage(422));
      return;
    }
    const body = {
      target: target.toLowerCase(), action, evidence,
      ...(needsRevision ? { expected_revision: Number(revision) } : {}),
      ...(needsSchedule ? { schedule } : {}),
    };
    const kind = action.startsWith('doctor_') ? 'doctors' : 'schedules';
    void mutate('request:' + JSON.stringify(body), `/admin/${kind}/proposals`, 'POST', body,
      () => 'Request submitted for independent review. It does not verify, publish or change any listing.');
  }

  function applyDecision(event: FormEvent<HTMLFormElement>, appointment: string) {
    event.preventDefault();
    const decision = String(new FormData(event.currentTarget).get('decision') ?? '').trim().toLowerCase();
    if (!uuidPattern.test(decision)) {
      setMessage(errorMessage(422));
      return;
    }
    void mutate(`decision:${appointment}:${decision}`, `/admin/appointments/${encodeURIComponent(appointment)}`, 'PATCH',
      { decision }, (result) => `Signed clinic decision recorded. Appointment status: ${valueLabel('status', result.status)}. `
        + 'Patient messages are not sent from this dashboard.');
  }

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const proof = new FormData(form).get('proof');
    form.reset();
    setLoading(true);
    setMessage('');
    try {
      const response = await fetch('/admin/session', {
        method: 'POST', cache: 'no-store', credentials: 'omit',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ proof }),
      });
      if (!response.ok) {
        setMessage(errorMessage(response.status));
        return;
      }
      const result: unknown = await response.json();
      const secret = (result as { token?: unknown } | null)?.token;
      if (typeof secret !== 'string' || !/^staff1\.[A-Za-z0-9_-]{43}$/.test(secret)) throw new Error();
      setToken(secret);
      heading.current?.focus();
    } catch {
      setMessage(errorMessage(503));
    } finally {
      setLoading(false);
    }
  }

  async function signOut() {
    const secret = token;
    setToken(undefined);
    setPage(undefined);
    setLoading(false);
    replay.clear();
    heading.current?.focus();
    setMessage('');
    try {
      const response = await fetch('/admin/session', {
        method: 'DELETE', cache: 'no-store', credentials: 'omit',
        headers: { Authorization: 'Bearer ' + secret },
      });
      if (!response.ok) setMessage('Local sign-out completed. Server revocation could not be confirmed.');
    } catch {
      setMessage('Local sign-out completed. Server revocation could not be confirmed.');
    }
  }

  const canDecide = page?.role === 'hospital_admin' || page?.role === 'appointment_manager';
  const canRequest = page && ['hospital_admin', 'provider_editor', 'schedule_manager'].includes(page.role);

  return (
    <main className="private-admin">
      <header><h1 ref={heading} tabIndex={-1}>Hospital administration</h1>
        {token && <button type="button" onClick={() => void signOut()}>Sign out</button>}
      </header>
      <p role="status">{loading ? 'Loading…' : busy ? 'Saving…' : message}</p>
      {!token ? (
        <form onSubmit={(event) => void signIn(event)}>
          <label htmlFor="staff-proof">Staff identity proof</label>
          <input id="staff-proof" name="proof" type="password" maxLength={4096} required autoComplete="off" />
          <button type="submit" disabled={loading}>Sign in</button>
        </form>
      ) : (
        <>
          <nav aria-label="Administration sections">
            {sections.map(({ key, label }) => (
              <button key={key} type="button" aria-pressed={section === key}
                onClick={() => { if (section !== key) { setPage(undefined); setMessage(''); setSection(key); } }}>{label}</button>
            ))}
          </nav>
          {page && (
            <section aria-label={sections.find(({ key }) => key === section)?.label}>
              <p>Facility {page.facility} · {page.role.replaceAll('_', ' ')}</p>
              {section === 'proposals' && canRequest && (
                <form className="admin-request" onSubmit={submitRequest} aria-label="Submit a request for independent review">
                  <label htmlFor="request-action">Request type</label>
                  <select id="request-action" name="action" value={action} onChange={(event) => setAction(event.target.value)}>
                    {requestActions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                  <label htmlFor="request-target">Doctor ID</label>
                  <input id="request-target" name="target" required autoComplete="off" />
                  <label htmlFor="request-evidence">Evidence SHA-256</label>
                  <input id="request-evidence" name="evidence" required autoComplete="off" />
                  {!action.endsWith('_proposal') && (<>
                    <label htmlFor="request-revision">Current published revision</label>
                    <input id="request-revision" name="revision" inputMode="numeric" required autoComplete="off" />
                  </>)}
                  {(action === 'schedule_proposal' || action === 'schedule_correction') && (<>
                    <label htmlFor="request-schedule">Schedule (Asia/Karachi JSON)</label>
                    <textarea id="request-schedule" name="schedule" required rows={6} />
                  </>)}
                  <p className="admin-note">Requests are reviewed independently. Staff cannot verify registrations or publish listings.</p>
                  <button type="submit" disabled={busy}>Submit for review</button>
                </form>
              )}
              {page.records.length === 0 ? <p>No records to show.</p> : (
                <ul>
                  {page.records.map((row, index) => (
                    <li key={index}>
                      <dl>{Object.entries(columnLabels[section]).map(([key, label]) => (
                        <div key={key}><dt>{label}</dt><dd>{valueLabel(key, row[key])}</dd></div>
                      ))}</dl>
                      {section === 'appointments' && canDecide && typeof row.id === 'string'
                        && (row.status === 'pending' || row.status === 'confirmed') && (
                        <form className="admin-decision" onSubmit={(event) => applyDecision(event, row.id as string)}>
                          <label htmlFor={`decision-${index}`}>Signed clinic decision ID</label>
                          <input id={`decision-${index}`} name="decision" required autoComplete="off" />
                          <button type="submit" disabled={busy}>Apply decision</button>
                        </form>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
        </>
      )}
    </main>
  );
}
