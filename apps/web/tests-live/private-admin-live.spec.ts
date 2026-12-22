import { expect, test } from '@playwright/test';

const api = process.env.LIVE_ADMIN_API ?? '';
const origin = process.env.LIVE_ADMIN_ORIGIN ?? '';
const required = ['LIVE_ADMIN_API', 'LIVE_ADMIN_ORIGIN', 'LIVE_ADMIN_PROOF', 'LIVE_ADMIN_APPOINTMENT',
  'LIVE_ADMIN_DECISION', 'LIVE_ADMIN_DOCTOR', 'LIVE_ADMIN_REVISION'];

test('BK06 live dashboard applies a signed decision and submits a review request', async ({ page }) => {
  for (const name of required) expect(process.env[name], name).toBeTruthy();
  // Loopback stand-in for the TLS-terminating proxy in front of the private API. Responses are the real server's.
  await page.route('**/admin/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const response = await route.fetch({
      url: api + url.pathname + url.search,
      headers: { ...request.headers(), origin, 'x-forwarded-proto': 'https' },
    });
    await route.fulfill({ response });
  });
  await page.goto('/private-admin-dev.html');
  await page.getByLabel('Staff identity proof').fill(process.env.LIVE_ADMIN_PROOF!);
  await page.getByRole('button', { name: 'Sign in' }).click();
  const appointment = page.getByRole('listitem').filter({ hasText: process.env.LIVE_ADMIN_APPOINTMENT! });
  await expect(appointment).toContainText('pending');
  await appointment.getByLabel('Signed clinic decision ID').fill(process.env.LIVE_ADMIN_DECISION!);
  await appointment.getByRole('button', { name: 'Apply decision' }).click();
  await expect(page.getByRole('status')).toContainText('Appointment status: confirmed');
  await expect(page.getByRole('listitem').filter({ hasText: process.env.LIVE_ADMIN_APPOINTMENT! })).toContainText('confirmed');
  await page.getByRole('button', { name: 'Audit' }).click();
  await expect(page.getByText('clinic confirmed')).toBeVisible();
  await page.getByRole('button', { name: 'Requests' }).click();
  await page.getByLabel('Request type').selectOption('doctor_correction');
  await page.getByLabel('Doctor ID').fill(process.env.LIVE_ADMIN_DOCTOR!);
  await page.getByLabel('Evidence SHA-256').fill('d'.repeat(64));
  await page.getByLabel('Current published revision').fill(process.env.LIVE_ADMIN_REVISION!);
  await page.getByRole('button', { name: 'Submit for review' }).click();
  await expect(page.getByRole('status')).toHaveText(
    'Request submitted for independent review. It does not verify, publish or change any listing.');
  await expect(page.getByText('submitted for review')).toBeVisible();
  await page.getByRole('button', { name: 'Sign out' }).click();
  await expect(page.getByLabel('Staff identity proof')).toBeVisible();
  await expect(page.getByRole('status')).toHaveText('');
});
