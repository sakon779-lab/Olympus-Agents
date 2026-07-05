# SCRUM-DEMO-1: Checkout API — Create Order with Payment Charge

## Summary
Implement `POST /api/v1/checkout` that creates an order and charges the customer
via the external payment gateway (`POST /external/payment/charge`).

## Requirements
1. Request body: `{'user_id': <int>, 'product_id': <string>, 'amount': <decimal>}` — all fields required.
2. On success: create a row in `orders`, charge via the external gateway, return **HTTP 201** with `{'order_status': 'COMPLETED', 'order_id': <int>}`.
3. If `amount` is missing, zero, or negative → return **HTTP 400** with `{'detail': 'amount must be greater than 0'}`.
4. If `user_id` does not exist → return **HTTP 404** with `{'detail': 'user not found'}`.
5. If the user status is not `ACTIVE` (e.g., `SUSPENDED`) → return **HTTP 403** with `{'detail': 'user is not active'}`.
6. If the payment gateway declines the charge → return **HTTP 402** with `{'detail': 'payment declined'}` and do NOT create an order row.
7. If the payment gateway returns 5xx or times out → return **HTTP 502** with `{'detail': 'payment gateway unavailable'}` and do NOT create an order row (transaction rollback).
8. Duplicate request with identical `user_id` + `product_id` + `amount` within 60s → return **HTTP 409** with `{'detail': 'Duplicate transaction detected'}` (idempotency guard).

## Acceptance Criteria
- AC1: Valid checkout returns 201 and exactly ONE order row is created.
- AC2: Extremely large amount (99999999.99) is ACCEPTED with 201 (no upper limit in this release).
- AC3: Malicious input (SQL injection / XSS in `product_id`) is rejected with 400 and is never reflected in the response body.
- AC4: All error responses use the flat `{'detail': '...'}` schema.
