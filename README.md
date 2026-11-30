# Tabdeal Inventory Management
# Inventory Service

A Django / DRF service that keeps the **current stock** of every product and a **complete, immutable history** of every change.

The problem is intentionally wallet-like, so it is solved with the same abstraction a wallet uses: a **balance** (current state) plus an **append-only ledger** (history), changed through **one single service function**.

---

## Table of contents

1. [Features](#features)
2. [Tech stack](#tech-stack)
3. [Quick start](#quick-start)
4. [API reference](#api-reference)
5. [Architecture](#architecture)
6. [Data model](#data-model)
7. [Design decisions](#design-decisions)
8. [How bad design is prevented](#how-bad-design-is-prevented)
9. [Testing strategy](#testing-strategy)
10. [Assumptions and intentional simplifications](#assumptions-and-intentional-simplifications)
11. [Possible next steps](#possible-next-steps)
12. [Project structure](#project-structure)

---

## Features

- JWT authentication (username and password).
- Product CRUD (no hard delete, products are deactivated instead).
- Current stock per product.
- Stock increase and decrease, each recorded as a ledger entry.
- Paginated, filterable stock history per product, newest first.
- Stock can never become negative, enforced in three independent layers.
- Concurrent requests cannot oversell (row-level locking).
- One unified error format with machine-readable codes.
- Interactive OpenAPI documentation (Swagger UI).

## Tech stack

Python 3.12, Django, Django REST Framework, PostgreSQL, SimpleJWT, drf-spectacular, django-filter, Docker Compose.

## Quick start

```bash
docker compose up --build -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
```

| URL | Purpose |
|---|---|
| `/api/docs/` | Swagger UI (use **Authorize** with `Bearer <access token>`) |
| `/api/schema/` | OpenAPI schema |

Run the tests (a PostgreSQL database is required, see [Testing strategy](#testing-strategy)):

```bash
docker compose exec web python manage.py test products inventory -v 2
```

Validate the OpenAPI schema:

```bash
docker compose exec web python manage.py spectacular --file schema.yml --validate
```

---

## API reference

All endpoints except login require the header `Authorization: Bearer <access token>`.

### Authentication

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/auth/login/` | Exchange `username` and `password` for an `access` and a `refresh` token |

### Products

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/products/` | List products (`?search=`, `?ordering=`, `?page=`, `?page_size=`) |
| `POST` | `/api/products/` | Create a product (also creates its inventory with quantity 0) |
| `GET` | `/api/products/{id}/` | Retrieve a product |
| `PUT` / `PATCH` | `/api/products/{id}/` | Update a product (use `is_active=false` to deactivate) |

`DELETE` is intentionally not allowed (returns `405`). See [Design decisions](#design-decisions).

### Inventory

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/products/{product_id}/inventory/` | Current stock |
| `POST` | `/api/products/{product_id}/inventory/transactions/` | Record a stock change |
| `GET` | `/api/products/{product_id}/inventory/transactions/` | History, newest first (`?transaction_type=IN` or `OUT`, paginated) |

#### Record a stock change

`transaction_type` is `IN` (increase) or `OUT` (decrease). `quantity` is always a positive integer between 1 and 1,000,000,000. `reason` is optional (max 255 characters).

```http
POST /api/products/5/inventory/transactions/
Authorization: Bearer <access>
Content-Type: application/json

{"transaction_type": "IN", "quantity": 10, "reason": "purchase"}
```

```json
{
  "id": 1,
  "transaction_type": "IN",
  "quantity": 10,
  "balance_before": 0,
  "balance_after": 10,
  "reason": "purchase",
  "created_by": 1,
  "created_at": "2026-11-30T08:00:00Z"
}
```

`created_by` always comes from the access token. It cannot be supplied in the request body. Unknown fields in the body are ignored.

#### Current stock

```json
{"product_id": 5, "quantity": 10, "updated_at": "2026-11-30T08:00:00Z"}
```

### Error format

Every error response has the same shape:

```json
{
  "error": {
    "code": "insufficient_stock",
    "message": "Insufficient stock.",
    "details": {"available": 10, "requested": 15}
  }
}
```

- `code` is stable and meant for programs. Clients should branch on it.
- `message` is meant for humans and may change.
- `details` is optional structured context (for validation errors it holds the per-field messages).

| HTTP | `code` | When |
|---|---|---|
| 400 | `validation_error` | Invalid or missing fields, wrong types, quantity out of range, unknown `transaction_type` |
| 400 | `parse_error` | Malformed JSON |
| 401 | `not_authenticated` | Missing or invalid token |
| 404 | `not_found` / `product_not_found` | Unknown product |
| 405 | `method_not_allowed` | For example `DELETE` on a product |
| 409 | `insufficient_stock` | A decrease larger than the current stock (`details` has `available` and `requested`) |
| 409 | `product_inactive` | Stock changes on a deactivated product |

---

## Architecture

```
HTTP request
   |
   v
View            authentication, permissions, URL parameters, response codes
   |
   v
Serializer      shape and type validation, friendly 400 messages
   |
   v
Service         business rules, row lock, atomic transaction  (change_stock)
   |
   v
Models + DB     CheckConstraints and PROTECT as the last line of defense
```

Each layer has a single responsibility, and the layer below backs up the one above.

| Layer | Responsibility |
|---|---|
| Serializer | Describes valid input and produces clear errors for API clients |
| Service | Guarantees the business rules, no matter who calls it (HTTP, shell, tests, future jobs) |
| Database | Guarantees data integrity even if application code has a bug |

---

## Data model

```
Product 1 ---- 1 Inventory 1 ---- * InventoryTransaction
                 (quantity)          (append-only ledger)
```

### `Inventory`: current state

| Field | Notes |
|---|---|
| `product` | One-to-one, `PROTECT` |
| `quantity` | Non-negative integer, `CHECK (quantity >= 0)` |
| `updated_at` | Auto-updated |

### `InventoryTransaction`: history

| Field | Notes |
|---|---|
| `inventory` | Foreign key, `PROTECT` |
| `transaction_type` | `IN` or `OUT` |
| `quantity` | Always positive, direction comes from the type |
| `balance_before`, `balance_after` | Snapshot of the balance around the change |
| `reason` | Optional free text |
| `created_by` | The authenticated user, `PROTECT` |
| `created_at` | Auto-set |

Database constraints on the ledger:

- `quantity > 0`
- `IN`: `balance_after = balance_before + quantity`
- `OUT`: `balance_before = balance_after + quantity`

Ordering is by `id` descending (not by timestamp). An index on `(inventory, -id)` keeps the history query fast.

### Invariants

At any moment:

1. `Inventory.quantity` equals the `balance_after` of the latest transaction (or 0 if there is none).
2. The sum of all `IN` minus the sum of all `OUT` equals `Inventory.quantity`.
3. The balance chain is continuous: the `balance_after` of one entry equals the `balance_before` of the next.

---

## Design decisions

### 1. Balance plus ledger

Two models, two jobs. `Inventory` answers "how much do we have now" in constant time and gives us a single row to lock. `InventoryTransaction` answers "how did we get here". Keeping only the balance loses history; keeping only the ledger forces a sum on every read and makes locking awkward.

### 2. One entry point: `change_stock`

Every stock change goes through `inventory.services.change_stock`. Inside one `transaction.atomic()` block it:

1. validates the quantity,
2. locks the `Inventory` row with `select_for_update`,
3. checks that the product exists and is active,
4. computes the new balance and rejects a decrease larger than the stock,
5. updates `Inventory` and creates the `InventoryTransaction`.

Either both writes happen or neither does. There is no code path that changes the stock without recording it.

### 3. Concurrency: pessimistic row locking

Two simultaneous decreases would otherwise both read the same balance and both succeed (overselling). `select_for_update` serializes changes per product. Different products never block each other. `select_for_update(of=("self",))` ensures only the inventory row is locked, not the joined product row.

### 4. Three layers of defense against negative stock

1. Serializer: rejects invalid quantities with a clear `400`.
2. Service: checks the balance under the lock and raises `InsufficientStock`.
3. Database: `CHECK (quantity >= 0)` makes a negative balance impossible even if code is wrong.

### 5. The service validates its own input

The serializer already validates `quantity`, and `change_stock` validates it again on purpose. The service is the only place that changes stock and is not only called from HTTP. Without this check, a decrease with a negative quantity would silently increase the stock.

### 6. One endpoint for increase and decrease

Increase and decrease are two **types** of one resource (a transaction), not two resources. `POST .../transactions/` records one, `GET .../transactions/` lists them. This avoids duplicated views, schemas and URLs.

### 7. URLs are scoped by product

`Inventory` is one-to-one with `Product` and consumers only know the product id, so inventory is modeled as a sub-resource of the product. The product id comes from the URL, the user comes from the token, and only the change itself comes from the body. The history of one product can never leak entries of another.

### 8. Unified errors

Business-rule errors derive from `DomainError`, which derives from DRF's `APIException`, so services raise them without knowing anything about HTTP. A single exception handler (`common.exceptions.api_exception_handler`) converts every error into the same JSON shape. Programming errors (for example an attempt to modify the ledger) are deliberately **not** domain errors: they stay as `500` so that they are visible and never hidden behind a friendly response.

### 9. Products are deactivated, not deleted

A product with history must not disappear. `DELETE` is not exposed, `PROTECT` on the foreign keys is a second safeguard, and a deactivated product refuses stock changes.

### 10. `create_product` is a service, `update` is not

Creating a product must create its inventory in the same transaction, so there is a business rule and it lives in `create_product`. Updating a product has no rule beyond field validation, so a service there would be an abstraction that protects nothing.

### 11. SKU normalization in a custom field

`SKUField` trims and uppercases **before** validators run. Uniqueness is therefore case-insensitive, and a malformed body (for example a JSON list) gives a `400` instead of a `500`.

---

## How bad design is prevented

The task asks how repeating a bad design was avoided. In short:

- **One mutation path.** Increase and decrease are thin variants of one function. A future operation (adjustment, transfer, reservation) reuses it and inherits locking, validation and history for free.
- **Wallet-shaped abstraction.** Nothing in `Inventory` or `InventoryTransaction` is specific to goods. The same pair of models and the same service shape solve a wallet, a points balance or a quota.
- **Immutable history.** Ledger entries cannot be updated or deleted through the ORM, and the arithmetic of every entry is enforced by the database.
- **Rules live where they are guaranteed.** Shape in the serializer, business rules in the service, integrity in the database.
- **No hidden state changes.** There are no signals; the creation of an inventory with its product is explicit and atomic.
- **Predictable API.** One error shape with stable codes, consistent status codes, pagination everywhere, and full OpenAPI documentation.

---

## Testing strategy

Tests are organized by layer so that each rule is verified where it is enforced, and the critical ones in more than one layer.

| Layer | File | What it proves |
|---|---|---|
| Models | `inventory/tests/test_models.py` | Database constraints work on their own: no negative stock, one inventory per product, ledger arithmetic must be consistent, no zero quantity |
| Service | `inventory/tests/test_services.py` | Increase and decrease, decrease down to exactly zero, negative stock prevented with nothing written, balance chain continuity, failed operations leave no trace, invalid quantities (0, negative, float, string, `None`, `bool`, above the maximum), unknown or inactive product, ledger is append-only |
| API | `inventory/tests/test_api.py` | Authentication, status codes, unified error shape, validation failures change nothing, `created_by` comes from the token, history order, filter, pagination and product scoping |
| API | `products/tests/test_api.py` | Product creation also creates the inventory, SKU normalization and case-insensitive uniqueness, invalid payloads, `DELETE` not allowed |
| Concurrency | `inventory/tests/test_concurrency.py` | Ten parallel decreases against a stock of five: exactly five succeed, five are rejected, final stock is 0, and the ledger chain is intact |

The four minimum scenarios from the task map to:

- **Increase and decrease:** `test_increase_and_decrease`, `test_decrease_to_exactly_zero_is_allowed`
- **No negative stock:** `test_cannot_go_negative_and_nothing_is_written`, `test_db_rejects_negative_quantity`, `test_no_oversell_under_concurrency`
- **History correctness:** `test_history_is_a_consistent_chain`, `test_failed_operation_leaves_no_trace_in_history`
- **Invalid input:** `test_invalid_quantities_are_rejected_without_side_effects`, `test_invalid_payloads_return_400_and_change_nothing`

Boundary cases covered: zero, negative, float, string, `None`, `True`, maximum plus one, decrease to exactly zero, decrease from empty stock.

The concurrency test needs real row locks, so it runs only on PostgreSQL and is skipped on other databases.

---

## Assumptions and intentional simplifications

- **Quantities are integers.** Fractional units (kilograms, liters) are not supported. A single operation is limited to 1,000,000,000 units.
- **No idempotency keys.** They are not required by the task. A retried request is applied twice. Adding one means a nullable `idempotency_key` with a unique constraint per inventory, checked inside `change_stock` right after the lock.
- **No `reference` field** (order id and similar). Only a free-text `reason`.
- **One stock per product.** No warehouses or locations.
- **Ledger immutability is enforced at the ORM level** (`save` and `delete` raise). Bulk queryset operations and raw SQL are not blocked. In production a database trigger rejecting `UPDATE` and `DELETE` on the ledger table would close that gap.
- **SKU race.** Two simultaneous creations with the same new SKU are both validated successfully; the database unique constraint rejects one of them. That case currently surfaces as a server error and could be mapped to `409`.
- **Any authenticated user** may read and change stock. There are no roles.
- **Products cannot be deleted**, only deactivated.
- **SKU cannot be restricted to a format** beyond trimming, uppercasing and a 64 character limit.

## Possible next steps

- Idempotency keys for safe client retries.
- Database trigger for a fully append-only ledger.
- Role-based permissions (who may decrease stock).
- Multiple warehouses (`Inventory` per product and location).
- Stock reservations and transfers built on `change_stock`.
- Map unique-constraint races to `409`.
- Rate limiting and structured audit logs.

---

## Project structure

```
common/                   shared code, not a Django app (no models)
  exceptions.py           DomainError and the unified exception handler
  pagination.py           default pagination
  serializers.py          error response schema for the API docs
products/
  models.py  serializers.py  services.py  views.py  urls.py
  tests/
inventory/
  models.py               Inventory and InventoryTransaction
  services.py             change_stock, the only place stock changes
  exceptions.py           InvalidQuantity, ProductNotFound, ProductInactive, InsufficientStock
  serializers.py  views.py  urls.py
  tests/
    helpers.py            small test-only wrappers around change_stock
    test_models.py  test_services.py  test_api.py  test_concurrency.py
```