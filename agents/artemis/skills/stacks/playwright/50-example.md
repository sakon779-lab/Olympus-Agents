*** 📘 PLAYWRIGHT SPEC EXAMPLE (structure to follow) ***
```ts
import { test, expect } from '@playwright/test';

test.describe('SCRUM-26 — reserve a parking spot', () => {
  let lotId: number;

  test.beforeEach(async ({ request }) => {
    const res = await request.post('/lots', { data: { name: `Lot ${Date.now() % 100000}`, capacity: 1 } });
    expect(res.status()).toBe(201);
    lotId = (await res.json()).id;
  });

  test.afterEach(async ({ request }) => {
    await request.delete(`/lots/${lotId}`);
  });

  test('TC-001 reserves a free spot', async ({ request }) => {
    const res = await request.post(`/lots/${lotId}/reservations`, { data: { plate: 'ABC-123' } });
    expect(res.status()).toBe(201);
    expect((await res.json()).status).toBe('CONFIRMED');
  });

  test('TC-002 shows the lot as full on the page', async ({ page, request }) => {
    await request.post(`/lots/${lotId}/reservations`, { data: { plate: 'ABC-123' } });
    await page.goto(`/web/lots/${lotId}`);
    await expect(page.getByTestId('availability')).toHaveText('0/1');
  });
});
```
