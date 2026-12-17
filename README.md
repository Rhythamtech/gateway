# FastAPI LLM Gateway

A small LLM gateway with JWT authentication and a database-backed provider
registry.

## Running

Copy `.env.example` to `.env` and configure the secrets. Set `APP_ENV`
explicitly for every deployment.

For local development, leave `APP_ENV=development` in `.env`. The API
initializes and migrates the repository's `app.db` SQLite file at startup.

```bash
uv run uvicorn backend.main:app --reload
```

For production, set `APP_ENV=production` and `DATABASE_URL` to a PostgreSQL
connection URL with the hosted server's required SSL options, then migrate
before starting the API. Existing hosted deployments must set
`APP_ENV=production` before upgrading.

```bash
uv run alembic upgrade head
uv run uvicorn backend.main:app
```

## Provider management

Provider management endpoints require an authenticated **Superuser**. The first
user registered through `POST /auth/register` is automatically a Superuser.

| Method   | Endpoint                          | Description                                        |
| -------- | --------------------------------- | -------------------------------------------------- |
| `GET`    | `/provider`                       | List configured providers                          |
| `GET`    | `/provider/{provider_id}`         | Fetch a single provider                            |
| `POST`   | `/provider/create`                | Create a provider                                  |
| `PATCH`  | `/provider/update/{provider_id}`  | Update provider configuration                      |
| `DELETE` | `/provider/delete/{provider_id}`  | Delete a provider and its models                   |
| `POST`   | `/provider/disable/{provider_id}` | Disable a provider without deleting it             |
| `GET`    | `/provider/models/{provider_id}`  | List stored models for a provider                  |
| `POST`   | `/provider/models/{provider_id}`  | Fetch and persist models from `{base_url}/v1/models` |

API keys and custom headers are encrypted at rest and are never returned by any
endpoint. Public model IDs are generated as `{aliases}/{upstream_model_name}`
and keep the upstream identifier unchanged. Changing a provider alias
regenerates every affected model ID in the same transaction.

### Provider accounts

The provider picker includes **Codex Login** and **Antigravity Login**.
Superusers manage accounts on the provider detail page: open the provider
sign-in page, complete sign-in in the browser, and paste the final callback
address into the sign-in dialog to finish connecting (Codex redirects to
`http://localhost:1455/auth/callback`; Antigravity to
`http://localhost:8080/callback`, so copy the address from the browser even
though the page itself will not load). The page shows provider-reported quota
windows alongside seven days of gateway-recorded attempts and served requests.
Model sync imports the connected accounts' live model catalog, and gateway
clients continue using their existing gateway API keys. Text and function
tool calls are supported in streaming and non-streaming modes. Codex OAuth
defaults can be overridden with the `CODEX_OAUTH_*` environment settings.
For Antigravity sign-in, set `ANTIGRAVITY_OAUTH_CLIENT_ID` and
`ANTIGRAVITY_OAUTH_CLIENT_SECRET` in the backend environment.

### ChatGPT and Google identity linking

**Sign in with ChatGPT** and **Sign in with Google** link provider identities
on the provider detail page. Each identity provider can hold multiple linked
accounts. Model access and subscription quotas require a separate integration.

Register a web OAuth client for each provider. For ChatGPT, use the client and
token authentication method supplied by OpenAI. For Google, configure a Google
OAuth web application. Set the corresponding `*_IDENTITY_CLIENT_ID`,
`*_IDENTITY_CLIENT_SECRET` when required, and `*_IDENTITY_REDIRECT_URI` in the
backend environment. Set `IDENTITY_DASHBOARD_ORIGIN` to the dashboard origin.
For Compose, register these exact callback paths on the deployed origin:

- `/api/provider/identity/callback/chatgpt_identity`
- `/api/provider/identity/callback/google_identity`

For a directly exposed API, omit the `/api` prefix and use the API origin.
Suppress callback URLs and query strings in any additional proxy or platform
request logs. In production, run `alembic upgrade head` to enforce one identity
provider per issuer before using the options.

## Configuration

See `.env.example`. Providers can be created through the API. Legacy
`PROVIDERS` configuration is imported on startup when the registry is empty.

Set `PROVIDER_ENCRYPTION_KEY` in production. If it is omitted, a key is derived
from `JWT_SECRET_KEY`, which is intended for local development only and makes
stored credentials depend on the JWT secret.

## Usage credits

Inference requires funded user/provider credits and a superuser-configured
provider-model rate. One rate determines both deductions. Existing deployments
must configure rates and add credits before inference can resume after upgrade.
See [the credit API and operating guide](docs/credits.md) for setup, endpoint
bodies, reservations, and recovery.

## Tests

```bash
uv run pytest
```

The PostgreSQL integration tests require a disposable PostgreSQL database and
permission to create and drop test schemas:

```bash
TEST_POSTGRES_URL='postgresql://user:password@localhost:5432/gateway_test' uv run pytest tests/test_postgresql_integration.py
```

## Docker deployment

Docker Engine with Compose v2 is required. The API runs as an unprivileged user,
with a managed PostgreSQL database. The static dashboard and API
share one origin through nginx. The image uses the committed uv and npm locks.

1. Create a configuration file and set stable, independent secrets:

   ```bash
   cp .env.example .env
   # Generate a JWT secret:
   openssl rand -hex 32
   # Generate a Fernet key for PROVIDER_ENCRYPTION_KEY:
   openssl rand -base64 32 | tr '+/' '-_'
   ```

   Put the generated values in `JWT_SECRET_KEY` and
   `PROVIDER_ENCRYPTION_KEY` in `.env`. Keep both safe and retain the same
   encryption key across restarts and restores. Set `DATABASE_URL` to the
   provider's PostgreSQL connection URL including required SSL options. Compose
   sets `APP_ENV=production` for the API and its migration command. Keep the
   database and API in the same region to reduce network latency.

2. Start the services:

   ```bash
   docker compose build
   docker compose run --rm --no-deps api alembic upgrade head
   docker compose up -d
   docker compose ps
   ```

   Visit <http://localhost:8080>. SDK clients can use `http://localhost:8080/v1` as their base URL. Set
   `GATEWAY_PORT` or `GATEWAY_BIND_ADDRESS` in `.env` to change the published
   port or bind address. The default binds only to localhost; for production,
   put a TLS-terminating reverse proxy in front of it. Run one API instance;
   reconciliation and retention jobs run inside the API process.

3. Register the first user before exposing the service publicly: that user is
   automatically a superuser. Disable further signups in Settings if they are
   not needed.

Configure and verify managed PostgreSQL backups and retain the encryption keys
separately. Migrations are an explicit deployment step and must complete before
starting updated application instances. Pool limits apply per API process; keep
the total below the provider's connection limit. `/health` is liveness and
`/ready` checks database connectivity. If PostgreSQL is unavailable, authenticated
requests and inference cannot proceed safely. Update images deliberately and
review application configuration and access controls before public deployment.

### Cloudflare Tunnel

Start the Docker stack and complete the first-user setup before publishing it.
In the Cloudflare-managed tunnel, set the published hostname
`beta.v1proxy.lol` to the HTTP service URL `http://web:8080`. Gateway sign-in
and API keys handle authentication for the dashboard and SDK clients.

Save the tunnel token in `secrets/cloudflared_token`. This file is ignored by
Git and excluded from the Docker build context. Compose mounts it read-only
for the connector. Restrict host access to the file and verify the container
user (UID/GID 65532 in the pinned image) can read it. For example, on a
rootful Linux deployment, the file can be owned by `root:65532` with mode
`0440`. File permissions for Docker Desktop depend on its host file sharing.

```bash
docker compose -f docker-compose.yml -f docker-compose-cf.yml up -d cloudflared
docker compose -f docker-compose.yml -f docker-compose-cf.yml logs cloudflared
```

Open <https://beta.v1proxy.lol/>. The SDK base URL is
`https://beta.v1proxy.lol/v1`. After rotating the token in Cloudflare, replace
the file and recreate the connector with
`docker compose -f docker-compose.yml -f docker-compose-cf.yml up -d --no-deps --force-recreate cloudflared`.
If the token was exposed, select **Also disconnect existing replicas** when
[rotating it in Cloudflare](https://developers.cloudflare.com/tunnel/reference/tunnel-tokens/).
