import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';

const harness = 'http://127.0.0.1:4174/private-admin-dev.html';
const staffToken = 'staff1.' + 'a'.repeat(43);

test('BK06 private dashboard presents scoped records and clears the in-memory session', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.route('**/admin/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/admin/session' && request.method() === 'POST') {
      expect(request.postDataJSON()).toEqual({ proof: 'SYNTHETIC STAFF PROOF' });
      return route.fulfill({ json: { token: staffToken, token_type: 'Bearer' } });
    }
    expect(request.headers().authorization).toBe('Bearer ' + staffToken);
    if (request.method() === 'DELETE') return route.fulfill({ json: { status: 'revoked' } });
    if (path === '/admin/audit') return route.fulfill({ status: 403, json: {} });
    return route.fulfill({ json: { facility: 'synthetic-facility', role: 'appointment_manager',
      records: path === '/admin/appointments' ? [{ id: 'synthetic-appointment', status: 'pending' }] : [] } });
  });
  await page.goto(harness);
  await page.getByLabel('Staff identity proof').fill('SYNTHETIC STAFF PROOF');
  await page.getByRole('button', { name: 'Sign in' }).press('Enter');
  await expect(page.getByText('synthetic-appointment')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Hospital administration' })).toBeFocused();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  expect((await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze()).violations).toEqual([]);
  expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
  await page.getByRole('button', { name: 'Audit' }).click();
  await expect(page.getByRole('status')).toHaveText('Your staff role cannot open this section.');
  await page.getByRole('button', { name: 'Doctors' }).click();
  await expect(page.getByText('No records to show.')).toBeVisible();
  await page.getByRole('button', { name: 'Sign out' }).click();
  await expect(page.getByLabel('Staff identity proof')).toBeVisible();
});

test('BK06 public build does not mount the administration dashboard', async ({ page }) => {
  await page.goto('/private-admin-dev.html');
  await expect(page.getByRole('heading', { name: 'Hospital administration' })).toHaveCount(0);
  expect((await page.request.get('http://127.0.0.1:8000/admin/doctors')).status()).toBe(404);
});

test('BK06 dashboard mutations reuse one idempotency key and never claim verification', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 900 });
  const appointment = '11111111-1111-4111-8111-111111111111';
  const decision = '22222222-2222-4222-8222-222222222222';
  const doctor = '33333333-3333-4333-8333-333333333333';
  const patchKeys: string[] = [];
  let proposalBody: unknown;
  let status = 'pending';
  await page.route('**/admin/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/admin/session' && request.method() === 'POST') {
      return route.fulfill({ json: { token: staffToken, token_type: 'Bearer' } });
    }
    expect(request.headers().authorization).toBe('Bearer ' + staffToken);
    if (request.method() === 'PATCH') {
      expect(path).toBe('/admin/appointments/' + appointment);
      expect(request.postDataJSON()).toEqual({ decision });
      patchKeys.push(request.headers()['idempotency-key']);
      if (patchKeys.length === 1) return route.abort('connectionreset');
      status = 'confirmed';
      return route.fulfill({ json: { appointment_id: appointment, status, provider_ack_status: 'accepted',
        notification_status: 'unavailable' } });
    }
    if (request.method() === 'POST' && path === '/admin/doctors/proposals') {
      proposalBody = request.postDataJSON();
      expect(request.headers()['idempotency-key']).toMatch(/^[0-9a-f]{32}$/);
      return route.fulfill({ status: 202, json: { id: 'synthetic-request', status: 'submitted_for_review' } });
    }
    if (request.method() === 'POST') return route.fulfill({ status: 409, json: {} });
    const records = path === '/admin/appointments' ? [{ id: appointment, status }]
      : path === '/admin/proposals' ? [{ id: 'synthetic-request', action: 'doctor_correction', status: 'submitted_for_review' }] : [];
    return route.fulfill({ json: { facility: 'synthetic-facility', role: 'hospital_admin', records } });
  });
  await page.goto(harness);
  await page.getByLabel('Staff identity proof').fill('SYNTHETIC STAFF PROOF');
  await page.getByRole('button', { name: 'Sign in' }).click();
  await page.getByLabel('Signed clinic decision ID').fill('not-a-decision');
  await page.getByRole('button', { name: 'Apply decision' }).click();
  await expect(page.getByRole('status')).toHaveText('Check the highlighted fields and try again.');
  expect(patchKeys).toEqual([]);
  await page.getByLabel('Signed clinic decision ID').fill(decision);
  await page.getByRole('button', { name: 'Apply decision' }).click();
  await expect(page.getByRole('status')).toHaveText('The change could not be confirmed. Retry to check the original result.');
  await page.getByRole('button', { name: 'Apply decision' }).click();
  await expect(page.getByRole('status')).toContainText('Appointment status: confirmed');
  await expect(page.getByRole('status')).toContainText('Patient messages are not sent from this dashboard.');
  expect(patchKeys).toHaveLength(2);
  expect(patchKeys[0]).toMatch(/^[0-9a-f]{32}$/);
  expect(patchKeys[1]).toBe(patchKeys[0]);

  await page.getByRole('button', { name: 'Requests' }).click();
  await expect(page.getByText('submitted for review')).toBeVisible();
  await page.getByLabel('Request type').selectOption('doctor_correction');
  await page.getByLabel('Doctor ID').fill(doctor);
  await page.getByLabel('Evidence SHA-256').fill('a'.repeat(64));
  await page.getByLabel('Current published revision').fill('3');
  await page.getByRole('button', { name: 'Submit for review' }).click();
  await expect(page.getByRole('status')).toHaveText(
    'Request submitted for independent review. It does not verify, publish or change any listing.');
  expect(proposalBody).toEqual({ target: doctor, action: 'doctor_correction', evidence: 'a'.repeat(64), expected_revision: 3 });
  await page.getByLabel('Request type').selectOption('schedule_correction');
  await page.getByLabel('Doctor ID').fill(doctor);
  await page.getByLabel('Evidence SHA-256').fill('b'.repeat(64));
  await page.getByLabel('Current published revision').fill('3');
  await page.getByLabel('Schedule (Asia/Karachi JSON)').fill('{"timezone":"Asia/Karachi"}');
  await page.getByRole('button', { name: 'Submit for review' }).click();
  await expect(page.getByRole('status')).toHaveText(
    'This change conflicts with the current record state. Refresh and review before trying again.');
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  expect((await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze()).violations).toEqual([]);
  expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
});
