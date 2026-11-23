# StockReserve

**A Django REST API project focused on inventory consistency, concurrent reservations, and reliable expiration.**

StockReserve is a backend portfolio project that explores how to reserve limited inventory without overselling when requests arrive concurrently, clients retry operations, or background workers process expired reservations.

The application uses Django, Django REST Framework, PostgreSQL, Celery, and Redis. Its business rules live in a service layer; the REST interface is being implemented incrementally.

## The Problem

A simple "read available quantity, then update stock" approach can produce incorrect results if multiple clients try to reserve the last units at the same time.

Reservations also have a lifecycle: pending stock must be protected from other reservations, confirmed orders consume physical stock, and cancelled or expired reservations must restore availability **without** inventing physical inventory.

StockReserve models these transitions explicitly and uses database-level coordination to keep stock balances consistent.

## What Is Implemented

| Area | Current implementation |
| --- | --- |
| Inventory | Product and stock models, validation constraints, stock adjustments, and available-stock summaries |
| Reservation creation | Atomic stock reservation and a unique idempotency key |
| Reservation transitions | Service-layer confirmation, cancellation, and expiration |
| Concurrency | PostgreSQL row locks for transitions and conditional updates with Django `F()` expressions |
| Expiration | Celery Beat dispatcher (every five minutes), Redis broker, and individual expiration tasks |
| REST API | Create reservation and retrieve reservation by ID |
| Testing | Model, service, HTTP, transaction/concurrency, task, and opt-in Redis/worker integration tests |

**Project status:** in development. Confirmation/cancellation currently exist as **services**, not public REST endpoints. Authentication/authorization is currently limited to Django/DRF's existing admin-only view permissions; a complete API security contract, OpenAPI documentation, CI/CD, and deployment remain future work.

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

REST views handle request validation and HTTP responses. Services own the reservation and stock transitions. Celery tasks delegate business changes to the same services rather than implementing a second stock-update path.

## Reservation Lifecycle

```text
                       +--> CONFIRMED  (consume physical + reserved stock)
                       |
PENDING ---------------+--> CANCELLED  (release reserved stock only)
                       |
                       +--> EXPIRED    (release reserved stock only)
```

- **`quantity`:** physical stock balance.
- **`reserved_quantity`:** units committed to pending reservations.
- **`available = quantity - reserved_quantity`:** units currently available to reserve.
- Confirmation reduces both physical and reserved balances.
- Cancellation and expiration reduce the reserved balance without changing physical stock.
- A due reservation cannot be confirmed just because the periodic worker has not processed it yet: the service checks expiration during the transition.

The model enforces constraints such as `reserved_quantity <= quantity`. All balance-changing transitions are checked before they are committed.

## Engineering Decisions

### Concurrency and database consistency

- Reservation creation uses a conditional stock update with `F()` expressions to reject requests when not enough units remain.
- State transitions use `transaction.atomic()`, acquire locks in a consistent **reservation → stock** order, and perform conditional writes.
- The expiration deadline is checked after the relevant locks are acquired.
- If a stock update fails during a transition, the database changes are rolled back together.
- Expiration may be persisted before the service communicates a business conflict; callers must consider transaction boundaries when wrapping services in an outer transaction.

### Idempotency

Creating a reservation requires an `Idempotency-Key` header at the HTTP layer.

- New key and valid payload: create a reservation, returning **`201 Created`**.
- Same key and same payload: return the existing reservation with **`200 OK`**, without reserving stock again.
- Same key and different product or quantity: return **`409 Conflict`**.
- The response on a replay represents the **current persisted reservation**, not a stored snapshot of the original HTTP response.

Confirmation, cancellation, and expiration are also designed to avoid repeated stock movements when the same final state is requested again.

### Background expiration and failure recovery

Celery Beat dispatches a scan for due `PENDING` reservations every **300 seconds**. The coordinator reads IDs in bounded batches and publishes individual expiration tasks.

The service is the source of truth: repeated task delivery must not release the same reserved units twice. The implementation includes bounded retries for selected transient database errors and task-level logging.

This design tolerates duplicate delivery. It does **not** claim exactly-once message delivery or an atomic transaction across PostgreSQL and Redis.

For detailed decisions and limitations, see [reservation transitions](docs/RES-003.md) and [automatic expiration](docs/RES-004.md).

## Current REST API

Both endpoints currently use DRF's `IsAdminUser` permission class.

| Method | Route | Purpose |
| --- | --- | --- |
| `POST` | `/api/reservations/` | Create an idempotent reservation |
| `GET` | `/api/reservations/{id}/` | Retrieve a reservation |

Example creation request:

```http
POST /api/reservations/
Content-Type: application/json
Idempotency-Key: order-example-001

{
  "product_id": 1,
  "quantity": 2
}
```

Example response fields:

```json
{
  "id": 1,
  "product_id": 1,
  "quantity": 2,
  "status": "PENDING",
  "expires_at": "2026-11-23T18:00:00Z"
}
```

The values above are illustrative; expiration is calculated by the server.

Creation may return `201` (created), `200` (same-key replay), `400` (invalid input/header), `404` (stock missing), or `409` (idempotency conflict or insufficient stock). The retrieval endpoint returns `200` or `404` for an authorized admin user.

**Not yet exposed via HTTP:** confirm reservation, cancel reservation, stock management, and automated-expiration controls. Those capabilities exist in models/services/tasks where applicable.

## Running Locally

**Requirements:** Docker and Docker Compose. The included Compose configuration is intended for local development.

1. Copy `.env.example` to `.env` and replace placeholder secrets, including `DJANGO_SECRET_KEY` and `DB_PASSWORD`.
2. Start the containers and apply migrations:

```bash
docker compose up --build -d
docker compose exec django python manage.py migrate
```

3. For local admin access, create an admin account:

```bash
docker compose exec django python manage.py createsuperuser
```

The Django development server is mapped to `http://127.0.0.1:8000`. Admin access is at `/admin/`. The API requires an authenticated staff user; the current project does not implement JWT authentication.

To try reservation creation, first create a product and its stock record, for example using the Django shell:

```bash
docker compose exec django python manage.py shell -c "from inventory.models import Product, Stock; p, _ = Product.objects.get_or_create(sku='DEMO-001', defaults={'name': 'Demo product', 'price': '19.90'}); Stock.objects.get_or_create(product=p, defaults={'quantity': 20}); print('product_id:', p.id)"
```

Use the returned product ID in the creation request. If the example already exists, `get_or_create` leaves its existing stock unchanged.

### Testing

The regular pytest suite excludes the marked live Celery/Redis integration tests:

```bash
docker compose exec django pytest -q
```

The repository also contains an opt-in Compose test profile for the marked integration tests, which launch a dedicated Celery worker and use PostgreSQL and Redis:

```bash
docker compose --profile test run --rm tests
```

These commands are documented from the repository configuration; this README update did not execute them.

## Project Layout

```text
config/                 Django settings, URLs, and Celery setup
inventory/
  models.py             Product, Stock, Reservation
  services.py           Stock operations and reservation business rules
  serializers.py        DRF input/output contracts
  views.py              Current reservation HTTP endpoints
  tasks.py              Periodic dispatcher and expiration worker task
  tests/                Models, services, API, concurrency, Celery integration
docs/
  RES-003.md            Confirmation/cancellation/expiration decisions
  RES-004.md            Periodic expiration and delivery semantics
compose.yml             Local PostgreSQL, Redis, Django, worker, and Beat
requirements*.txt       Runtime and test dependencies
```

## Next Steps

- Add HTTP endpoints for confirming and cancelling reservations, with response contracts and API tests.
- Complete authentication and authorization requirements for the API.
- Generate OpenAPI/Swagger documentation.
- Improve delivery readiness with CI, security hardening, and a documented deployment workflow.

The goal is to complete a focused and defensible backend system rather than add technologies without a clear purpose.
