*** 📘 PLAYWRIGHT SPEC EXAMPLE (structure to follow) ***
```ts
import { test, expect } from '../../resources/playwright/fixtures';

// SCRUM-26 rows: TC-001 stateless validation · TC-002 seeds + external stub + DB post-assertion
test.describe('SCRUM-26 — reserve a parking spot', () => {
  test('TC-001 rejects an empty plate', async ({ api }) => {
    const res = await api.post('/reservations', { data: { plate: '', lot_id: 1 } });
    expect(res.status()).toBe(400);
    expect(await res.json()).toEqual({ detail: 'plate is required' });
  });

  test('TC-002 reserves a spot and charges the deposit', async ({ api, db, mock, dynamicId }) => {
    await db.exec(`INSERT INTO lots (id, name, capacity) VALUES (${dynamicId}, 'Lot ${dynamicId}', 1)`);
    try {
      await mock.arm('POST', '/charge', 200, { status: 'SUCCESS', txn_id: 'mock_txn_888' });

      const res = await api.post('/reservations', { data: { plate: 'ABC-123', lot_id: dynamicId } });
      expect(res.status()).toBe(201);
      const body = await res.json();
      expect(body).toMatchObject({ status: 'CONFIRMED', txn_id: 'mock_txn_888' });

      expect(await db.value(`SELECT count(*) FROM reservations WHERE lot_id = ${dynamicId}`)).toBe(1);
      expect(await mock.received('POST', '/charge')).toHaveLength(1);
    } finally {
      await db.exec(`DELETE FROM reservations WHERE lot_id = ${dynamicId}; DELETE FROM lots WHERE id = ${dynamicId};`);
    }
  });
});
```
