# Deployment

**Current state: nothing is deployed.** Cloud deployment needs an account, a domain and a budget, which only you can provide. Everything below has a local equivalent, and [the status page](STATUS.md) says what was actually run.

## What runs

| Container | Purpose | Memory limit |
|---|---|---|
| web | Nginx: serves the app, ends TLS, forwards `/api` | 64 MB |
| api | FastAPI, including live updates | 1 GB |
| worker | AI turns, documents, refunds, ticket sync, clean-up | 1.2 GB |
| migrate | Creates tables and roles, then exits | – |
| postgres, redis, storage | Data | 768, 192 and 512 MB |
| simulator | Stands in for CRM, orders and tickets | 192 MB |
| prometheus, grafana | Optional monitoring | 256 and 384 MB |

API and worker containers run without root rights, with a read-only file system and no Linux capabilities. Only the migration step receives the database owner's password.

## On one server

This is enough for a pilot. It has no failover: while the server is down, the service is down.

1. Create an Ubuntu 24.04 server with 4 vCPU and 8 GB, using [cloud-init.yaml](../deploy/cloud/cloud-init.yaml) as its start-up configuration. Point your domain to it.
2. Copy this project to `/opt/support`.
3. Copy `.env.example` to `.env`. Set `APP_ENVIRONMENT=production`, a new value for every password, key and secret, and `APP_ALLOWED_ORIGINS=["https://your-domain"]`. The application refuses to start with development secrets.
4. Set the same access key and secret in `deploy/s3.json`, or point the `APP_S3_*` settings to a managed bucket.
5. Set `APP_LLM_PROVIDER=claude` and `ANTHROPIC_API_KEY`. The default model, Claude Opus 5.6, requires 30-day data retention at Anthropic.
6. Put `fullchain.pem` and `privkey.pem` in `deploy/certs`, for example from certbot.
7. Start it:

   ```bash
   docker compose -f compose.yaml -f compose.production.yaml --profile app up -d --build --wait
   bash deploy/smoke.sh https://your-domain
   ```

## Growing beyond one server

Do these in order, when measurements call for them:

1. **Managed PostgreSQL** with pgvector 0.8 or later, and a managed bucket. This gives failover and point-in-time recovery. Set `APP_DB_HOST` and `APP_DB_SSL=true`.
2. **More workers.** They coordinate through the job table, so you only start more.
3. **More API containers** behind a load balancer whose idle timeout is above 5 minutes, for live updates.

## Replacing the simulator

The adapters in `backend/app/adapters/enterprise.py` define what the platform needs from a CRM, an order system and a ticket system. A real integration implements those methods and must pass `tests/test_adapters.py`. The most important rule: `create_refund` must accept an idempotency key, or offer a way to look up a refund by one. Without that, a lost response could lead to a second payment.

## Email

Emails are simulated. In development they can be read at `/api/v1/dev/outbox`. In production **no email is sent**, so invitations and customer sign-up do not work until a provider is connected in `backend/app/modules/identity/outbox.py`.
