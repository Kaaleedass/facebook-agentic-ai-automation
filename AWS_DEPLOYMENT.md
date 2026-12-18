# AWS handoff

This bundle contains the application source and Docker Compose configuration. It does not contain API keys, `.env`, local databases, logs, virtual environments, or local backup archives. The team must configure runtime secrets on the EC2 host.

## Prepare the server

1. Copy and extract `facebook_langgraph_guardrails_aws.zip` on an EC2 instance with Docker Engine and the Docker Compose plugin installed.
2. In the extracted `facebook_langgraph_guardrails` directory, copy `.env.example` to `.env` and replace all placeholders. Keep `.env` on the server only.
3. Use letters and numbers for `PGPASSWORD`; Compose inserts it into the PostgreSQL connection URL.
4. Set a long random `FLASK_SECRET_KEY`, a strong `ADMIN_PASSWORD`, and the required `OPENAI_API_KEY`. The research agent uses this same key for live web search with `gpt-5-search-api`; check that the model is available to the OpenAI project. Facebook posting also needs `FACEBOOK_PAGE_ID` and `FACEBOOK_PAGE_ACCESS_TOKEN`.
5. Set `EMAIL_APPROVAL_BASE_URL` to the public HTTPS address that the reviewer can open. Configure SMTP for email approvals. The approval recipient is currently set in `app.py` as `krish.paavai@gmail.com`; change that constant to the team's reviewer before deployment if needed.

## Build and start

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f app
```

The dashboard listens on port 5000. For a short, restricted smoke test, allow TCP 5000 only from the team's IP address and open `http://<EC2-public-address>:5000`. For public use, put an HTTPS reverse proxy in front of the app, set `COOKIE_SECURE=true`, and avoid exposing the app or database ports broadly. The Compose file does not publish the PostgreSQL port.

The app container must keep running for Auto mode schedules to fire. PostgreSQL data persists in the `pgdata` Docker volume. Automatic Facebook publishing remains disabled by default with `AUTO_PUBLISH_ENABLED=false`.

## Stop or inspect

```bash
docker compose logs --tail 100 app
docker compose down
```

`docker compose down` keeps the named database volume. Do not add `--volumes` unless the team intends to delete its database data.
