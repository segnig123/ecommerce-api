# AddisMart API

REST API for the AddisMart online store. Frontend: [ecommerce-frontend](https://github.com/segnig123/ecommerce-frontend).

**Live API:** [ecommerce-api-demo-mgj3.onrender.com](https://ecommerce-api-demo-mgj3.onrender.com) ([Swagger](https://ecommerce-api-demo-mgj3.onrender.com/api/docs/))

![Swagger overview](screenshots/swagger-overview.png)
![Products API](screenshots/products-api.png)

## Stack
Python 3.14, Django 6.1, Django REST Framework, PostgreSQL 18, Redis, Celery, SimpleJWT, Stripe Checkout, Cloudinary, drf-spectacular, Docker, GitHub Actions, Render.

## Quick start with Docker
```bash
git clone https://github.com/segnig123/ecommerce-api.git
cd ecommerce-api
cp .env.docker.example .env.docker      # then edit it
docker compose up --build
docker compose exec web python manage.py createsuperuser
```
This starts the web app (migrating and collecting static files first), PostgreSQL, Redis, a Celery worker and Celery beat, all locally. API: http://localhost:8000.

## Quick start without Docker
You need Python 3.14, PostgreSQL and Redis running.
```bash
python -m venv .venv
source .venv/bin/activate               # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                    # then edit it
createdb ecommerce_db                   # and a matching user, see DB_USER
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```
Never commit `.env` or `.env.docker`; only the `.example` files are tracked.

## Environment variables
| Variable | Purpose |
|---|---|
| `SECRET_KEY` | required |
| `DEBUG` | `False` in production (default) |
| `ALLOWED_HOSTS` | comma separated; Render's hostname is added automatically |
| `CORS_ALLOWED_ORIGINS` | frontend origins, e.g. `https://shop.example.com` (no trailing slash) |
| `CSRF_TRUSTED_ORIGINS` | only needed for extra origins that post to Django forms |
| `DATABASE_URL` | or `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` |
| `CLOUDINARY_URL` | **required**, `cloudinary://KEY:SECRET@CLOUD` |
| `REDIS_CACHE_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | required |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Stripe credentials |
| `STRIPE_SUCCESS_URL`, `STRIPE_CANCEL_URL` | frontend return pages (default to localhost) |
| `FRONTEND_URL` | base of password reset links |
| `PASSWORD_RESET_TIMEOUT` | seconds, default 3600 |
| `EMAIL_*`, `DEFAULT_FROM_EMAIL`, `ORDER_EMAIL_DELIVERY` | see Email |
| `CLEANUP_SECRET` | see Cleanup job |
| `SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_HSTS_SECONDS` | production security (apply when `DEBUG=False`) |

## Cloudinary
Product images are uploaded from Django admin to Cloudinary. Copy the `CLOUDINARY_URL` from the Cloudinary dashboard.

## Email
* With `EMAIL_HOST` set, mail goes over SMTP (`EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS` or `EMAIL_USE_SSL`, `EMAIL_TIMEOUT`). `DEFAULT_FROM_EMAIL` must be a sender your provider accepts.
* Without it, mail prints to the console when `DEBUG=True` and is discarded otherwise.
* **Render free web services block SMTP ports 25, 465 and 587.** Use a provider that also offers port 2525, or a paid instance.
* Failures are logged and never break a request.

**Order confirmations**
* `ORDER_EMAIL_DELIVERY=celery` (default) queues a task with retries. **It is only delivered while a Celery worker is running.** Without one, messages wait in Redis.
* `ORDER_EMAIL_DELIVERY=direct` sends from a background thread in the web process. No worker is needed, but there are no retries.

**Password reset** mail is always sent from the web process, so it needs no worker.

## Authentication
JWT: access tokens last 5 minutes, refresh tokens 1 day. Refresh tokens rotate and old ones are blacklisted. Send `Authorization: Bearer <access>`.

* **Logout:** `POST /api/accounts/logout/` with `{"refresh": "..."}` blacklists that token. An issued access token stays valid until it expires (at most 5 minutes).
* **Password reset:** request, then validate, then confirm. Links are single use and time limited, the reply never reveals whether an address exists, requests are limited to 5 per hour per client, and a successful reset revokes all refresh tokens.

Run `python manage.py flushexpiredtokens` now and then to prune old token rows.

## API
Interactive docs: `/api/docs/` (Swagger), `/api/redoc/`, schema at `/api/schema/`. Health check: `/health/`.

| Method and path | Access | Purpose |
|---|---|---|
| `POST /api/accounts/register/` | public | create account |
| `POST /api/accounts/token/`, `token/refresh/` | public | log in, refresh |
| `POST /api/accounts/logout/` | user | log out |
| `GET /api/accounts/profile/` | user | profile |
| `POST /api/accounts/change-password/` | user | `old_password`, `new_password` |
| `POST /api/accounts/password-reset/` | public | `email` |
| `POST /api/accounts/password-reset/validate/` | public | `uid`, `token` |
| `POST /api/accounts/password-reset/confirm/` | public | `uid`, `token`, `new_password` |
| `GET /api/accounts/users/` | staff | list users |
| `GET /api/products/`, `/api/categories/` (and `<id>/`) | public | browse (`search`, `ordering`, filters, `page`, `page_size`) |
| `POST/PATCH/DELETE` on the same | staff | manage |
| `GET /api/cart/` | user | view cart |
| `POST /api/cart/items/`, `PATCH/DELETE /api/cart/items/<id>/`, `DELETE /api/cart/clear/` | user | change cart |
| `POST /api/orders/checkout/` | user | order from cart |
| `GET /api/orders/`, `/api/orders/<id>/` | user | own orders |
| `POST /api/orders/<id>/cancel/` | user | cancel an unpaid order |
| `PATCH /api/orders/<id>/status/` | staff | change status |
| `POST /api/payments/` | user | start or resume Stripe Checkout (`order`) |
| `POST /api/payments/<id>/refund/` | staff | full refund |
| `POST /api/payments/webhook/` | Stripe | events |

## Products
Customers only see active products in active categories, in lists, search, details, cart additions and checkout. Staff see everything. The product list is cached in Redis for 5 minutes and invalidated after any product or category save or delete, checkout, cancellation or refund. Raw `QuerySet.update()` calls elsewhere must call `products.cache.invalidate_product_cache()`.

## Orders and payments
1. Checkout creates a `pending` order, reserves stock and replaces any earlier unpaid order.
2. `POST /api/payments/` returns a Stripe Checkout URL. Calling it again resumes the open session; an expired session cancels the order and restocks it.
3. The webhook confirms the order. If a webhook is missed, the API asks Stripe for the session state on payment, checkout, cancel and cleanup.
4. Paid items are removed from the cart.

Customers can cancel only unpaid orders. Shipping is free.

### Webhook
Point Stripe at `/api/payments/webhook/` and subscribe to `checkout.session.completed`, `checkout.session.expired`, `payment_intent.payment_failed`, `refund.created`, `refund.updated` and `refund.failed`. Locally: `stripe listen --forward-to localhost:8000/api/payments/webhook/`.

### Refunds
Staff can call the refund endpoint, or select payments in Django admin and choose *Refund in full*. Each attempt is recorded (`Refund`), and the database allows only one non-failed refund per payment. Unshipped orders are cancelled and restocked; shipped or delivered orders keep their status and stock. Partial refunds are not supported. If Stripe does not answer, the refund stays `pending`; calling it again reuses the same idempotency key.

## Cleanup job
Unpaid orders older than an hour are cancelled and restocked. Without a paid worker, `.github/workflows/release-orders.yml` calls `POST /api/orders/release-abandoned/` hourly with the `X-Cleanup-Secret` header. Set the GitHub secrets `API_BASE_URL` and `CLEANUP_SECRET`, and the same `CLEANUP_SECRET` on the server. An empty secret disables the endpoint.

## Tests and CI
```bash
python manage.py test
python manage.py check
python manage.py makemigrations --check --dry-run
```
Tests need PostgreSQL (the user needs `CREATEDB`) and Redis. They use mocked Stripe responses. They clear the configured Redis cache, so never point them at production Redis. GitHub Actions runs all three on pushes and pull requests to `main`.

## Deployment (Render)
* Build command: `bash build.sh` (installs, collects static files, migrates).
* Start command: `gunicorn config.wsgi:application`
* Set `DEBUG=False`, `SECRET_KEY`, `DATABASE_URL`, the Redis, Stripe, Cloudinary and email variables, `CORS_ALLOWED_ORIGINS`, `FRONTEND_URL`, `STRIPE_SUCCESS_URL` and `STRIPE_CANCEL_URL` (production frontend, not localhost).
* No Celery worker is required: use `ORDER_EMAIL_DELIVERY=direct`.

## 👨‍💻 Author

**Segni**

Backend Developer | Python & Django REST Framework

GitHub: [@segnig123](https://github.com/segnig123)