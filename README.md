# StockReserve

**A Django REST API focused on inventory consistency, concurrent reservations, and reliable expiration.**

StockReserve is a backend portfolio project exploring how to reserve limited inventory without overselling when requests arrive concurrently, clients retry operations, or background workers process expired reservations.

The application uses **Python, Django, Django REST Framework, PostgreSQL, Celery, and Redis**. Business rules are kept in a service layer, with HTTP endpoints and periodic tasks delegating to the same reservation transitions.

## The Problem

A naive "read available quantity, then update stock" approach can oversell inventory when multiple clients attempt to reserve the last available units simultaneously.

Reservations also have a lifecycle: pending stock must be protected from competing requests, confirmed reservations consume physical inventory, and cancelled or expired reservations must restore availability **without inventing physical stock**.

StockReserve models these transitions explicitly and coordinates database writes to preserve inventory consistency.

## What's Implemented

| Area | Current implementation |
| --- | --- |
| Inventory | Product and stock models, database constraints, stock adjustments, and availability summaries |
| Reservation creation | Atomic reservation with a unique idempotency key |
| Reservation transitions | Confirmation, cancellation, and expiration in a shared service layer |
| Concurrency | PostgreSQL row locks, deterministic lock ordering, and conditional updates using Django `F()` expressions |
| Background expiration | Celery Beat dispatcher every five minutes, Redis broker, and individual expiration tasks |
| REST API | Create, retrieve, confirm, and cancel reservations |
| Authorization | DRF `IsAdminUser` on the current reservation endpoints |
| Testing | Model, service, HTTP, database integration, concurrency, and Celery task tests; opt-in live Redis/worker integration tests |
| Continuous integration | GitHub Actions workflow with PostgreSQL 16 and Python 3.12 for pull requests targeting `stock/service` |

**Project status:** under active development. The reservation endpoints, JWT authentication and refresh-token logout, and initial CI pipeline are implemented. OpenAPI/Swagger documentation, CD, and a production deployment are **not yet implemented**.

## Architecture at a Glance

```text
HTTP client
     |
     v
Django REST Framework (views and serializers)
     |
     v
Inventory service layer
     |
     v
PostgreSQL (products, stock, reservations)
     ^
     |
Expiration service <--- Celery worker <--- Redis broker
                            ^
                            |
                        Celery Beat
                   (periodic dispatcher)
```

DRF views handle request validation, access control, and HTTP responses. Services own inventory changes and state transitions. Celery tasks call the same services instead of implementing separate inventory-update rules.

## Reservation Lifecycle

```text
                       +--> CONFIRMED  (consume physical + reserved stock)
                       |
PENDING ---------------+--> CANCELLED  (release reserved stock only)
                       |
                       +--> EXPIRED    (release reserved stock only)
```

- **`quantity`:** physical inventory balance.
- **`reserved_quantity`:** units committed to pending reservations.
- **`available = quantity - reserved_quantity`:** units available for new reservations.
- Confirmation decreases both physical and reserved quantities.
- Cancellation and expiration decrease reserved quantity without changing physical inventory.
- A reservation past its deadline cannot be confirmed or cancelled simply because the periodic worker has not processed it yet: the service evaluates expiration during the transition.

Database constraints include `reserved_quantity <= quantity`. State transitions apply conditional updates before committing inventory changes.

## Engineering Decisions

### Transaction safety and concurrency

- Reservation creation uses a conditional stock update with `F()` expressions to reject insufficient availability.
- Transitions use `transaction.atomic()`, lock rows in a consistent **reservation → stock** order with `select_for_update()`, and perform conditional writes.
- The expiration clock is sampled **after** both row locks have been acquired.
- A failed stock update rolls back the state transition and stock changes together.
- When a pending reservation is already due, the service can persist its `EXPIRED` state and release its reserved units before returning a conflict to the HTTP client. The views do not introduce an outer transaction that would undo that change.

### Idempotency

Reservation creation requires the `Idempotency-Key` HTTP header:

- New key and valid payload: **`201 Created`**.
- Same key and same product/quantity: **`200 OK`**, returning the existing reservation without reserving stock again.
- Same key with different product/quantity: **`409 Conflict`**.
- A replay returns the **current persisted reservation**, not a snapshot of its original HTTP response.

Confirmation and cancellation are also idempotent **by final state**:

- Confirming an already `CONFIRMED` reservation returns `200` without another stock movement.
- Cancelling an already `CANCELLED` reservation returns `200` without releasing stock twice.
- Attempting an incompatible transition returns `409` with the current reservation status.

### Background expiration and failure recovery

Celery Beat schedules a dispatcher every **300 seconds**. It scans due `PENDING` reservations in bounded batches and publishes individual expiration tasks to Redis.

Repeated task delivery is safe with respect to inventory movement because the service checks the persisted state. The task implementation includes limited retries for selected transient database errors and task-level logging.

This architecture tolerates duplicate deliveries. It does **not** guarantee exactly-once delivery or an atomic transaction across PostgreSQL and Redis; recovery relies on periodic re-scanning when services become available again.

More detail: [reservation transitions](docs/RES-003.md) and [automatic expiration](docs/RES-004.md).

## REST API

Reservation endpoints use DRF's `IsAdminUser` permission class and require an authenticated staff/admin user. JWT authentication uses Simple JWT; logout requires an authenticated user but does not require staff status.

| Method | Route | Purpose | Main success response |
| --- | --- | --- | --- |
| `POST` | `/api/reservations/` | Create a reservation with an idempotency key | `201` (new) or `200` (replay) |
| `GET` | `/api/reservations/{id}/` | Retrieve a reservation | `200` |
| `POST` | `/api/reservations/{id}/confirm/` | Confirm a pending reservation | `200` |
| `POST` | `/api/reservations/{id}/cancel/` | Cancel a pending reservation | `200` |
| `POST` | `/api/auth/token/` | Obtain an access and refresh token pair | `200` |
| `POST` | `/api/auth/token/refresh/` | Obtain a new access token from a refresh token | `200` |
| `POST` | `/api/auth/logout/` | Revoke the authenticated user's refresh token | `204` |

Logout requires a valid access token in the `Authorization: Bearer` header and a refresh token in the JSON `refresh` field. Repeating logout with the same still-valid refresh token returns `204`; revoking a refresh token does not invalidate access tokens that were already issued.

### Create a reservation

```http
POST /api/reservations/
Content-Type: application/json
Idempotency-Key: order-example-001

{
  "product_id": 1,
  "quantity": 2
}
```

Example response shape (illustrative values):

```json
{
  "id": 1,
  "product_id": 1,
  "quantity": 2,
  "status": "PENDING",
  "expires_at": "2026-11-26T18:00:00Z"
}
```

Expiration is determined by the server. Creation may respond with `400` for invalid input/header, `404` when product stock does not exist, or `409` for an idempotency conflict or insufficient available stock.

### Confirm or cancel a reservation

```http
POST /api/reservations/1/confirm/
```

```http
POST /api/reservations/1/cancel/
```

A successful operation returns `200 OK` and the reservation representation shown above, with its updated status.

| Situation | Response | Result |
| --- | --- | --- |
| Confirm a valid `PENDING` reservation | `200` | `CONFIRMED`; decrease physical and reserved stock |
| Confirm `CONFIRMED` again | `200` | No further stock changes |
| Cancel a valid `PENDING` reservation | `200` | `CANCELLED`; release reserved stock |
| Cancel `CANCELLED` again | `200` | No further stock changes |
| Request an incompatible transition | `409` | Returns `current_status` |
| Confirm/cancel an expired `PENDING` reservation | `409` | Persists `EXPIRED` and releases reserved stock |
| Reservation does not exist | `404` | No transition |
| Internal stock inconsistency | `500` | Generic error response; transition rolled back |

An example conflict response:

```json
{
  "detail": "Reservation cannot be confirmed.",
  "current_status": "CANCELLED"
}
```

Stock-management endpoints and external controls for expiration are not currently exposed over HTTP.

## Running Locally

**Requirements:** Docker and Docker Compose. The included Compose setup is intended for local development and tests, not as a production deployment.

1. Copy `.env.example` to `.env` and replace placeholder values, especially `DJANGO_SECRET_KEY` and `DB_PASSWORD`. Never commit `.env` or real credentials.
2. Build/start the application and run migrations:

```bash
docker compose up --build -d
docker compose exec django python manage.py migrate
```

3. Create a staff/admin account for the current protected endpoints:

```bash
docker compose exec django python manage.py createsuperuser
```

The Django development server is mapped to `http://127.0.0.1:8000`; the admin interface is available at `/admin/`.

Create a sample product and stock row if needed:

```bash
docker compose exec django python manage.py shell -c "from inventory.models import Product, Stock; p, _ = Product.objects.get_or_create(sku='DEMO-001', defaults={'name': 'Demo product', 'price': '19.90'}); Stock.objects.get_or_create(product=p, defaults={'quantity': 20}); print('product_id:', p.id)"
```

Use the returned product ID in the creation request. `get_or_create` does not overwrite the existing stock if the example already exists.

## Testing and CI

### Local tests

The default pytest configuration excludes tests marked `celery_redis`:

```bash
docker compose exec django python -m pytest -q
```

The repository also provides an opt-in Compose test profile for **live** Redis/Celery integration tests, using a separate test database and worker process:

```bash
docker compose --profile test run --rm tests
```

Tests include HTTP view tests with mocked services and end-to-end HTTP-to-service/database tests with PostgreSQL for repeated confirmation/cancellation, conflicts, expiration, rollback, and concurrent requests. Dedicated service tests further verify locking and concurrency behavior.

### GitHub Actions

Workflow: [`.github/workflows/ci.yml`](.github/workflows/ci.yml)

The **StockReserve CI** workflow currently runs for **pull requests targeting `stock/service`**. It:

1. Starts a PostgreSQL 16 service with a health check.
2. Installs Python 3.12 and development dependencies.
3. Runs `python manage.py check`.
4. Runs the default pytest suite with real PostgreSQL.

The first successful run, associated with [PR #3 — Reservation confirmation and cancellation API](https://github.com/erikvianadev/stockReserve/pull/3), reported:

```text
334 passed, 3 deselected in 11.84s
```

[View the successful CI run](https://github.com/erikvianadev/stockReserve/actions/runs/45883949891) (November 26, 2026).

The three deselected tests require a live Redis/Celery worker and are **not covered by the default CI job**. CI currently does **not** run on every direct push to `stock/service`, and a continuous-deployment workflow has not been added.

## Project Layout

```text
.github/workflows/
  ci.yml                PR validation with PostgreSQL
config/                 Django settings, URLs, and Celery setup
inventory/
  models.py             Product, Stock, Reservation
  services.py           Stock operations and reservation business rules
  serializers.py        DRF input/output contracts
  views.py              Create, retrieve, confirm, and cancel HTTP endpoints
  tasks.py              Expiration dispatcher and worker task
  tests/                Models, services, HTTP, concurrency, Celery tests
docs/
  RES-003.md            Transition decisions and invariants
  RES-004.md            Expiration task and delivery semantics
compose.yml             Local PostgreSQL, Redis, Django, worker, and Beat
requirements*.txt       Runtime and test dependencies
```

## Next Steps

- Define and implement a complete API authentication and authorization contract.
- Add OpenAPI/Swagger documentation for available endpoints and error responses.
- Improve CI with a `push` trigger and optional live Celery/Redis integration job.
- Add appropriate server-side logging for internal stock inconsistencies.
- Harden the container setup for deployment, then plan secure hosting and CD.
- Keep the README and technical docs synchronized with each completed milestone.

The goal is a focused, testable, and defensible backend system, not adding technologies without a clear purpose.
