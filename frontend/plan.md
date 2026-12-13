# Post-signin React app

The signed-in product UI lives here. Auth0 keeps the login, signup, and password
pages. This app starts after Auth0 sends the user back.

The try page (`src/Driftwatch/Http/tryout`) and the review desk
(`src/Driftwatch/Http/review`) stay as they are. The temporary Python login page
(`src/Driftwatch/Http/WebLogin.py`, `http://localhost:5000`) is not this UI.

## Stack

- Next.js App Router under `frontend/`
- Server Components by default. Add `"use client"` only for the sign-in button,
  forms, and other interactive pieces.
- Tailwind and shadcn/ui (`frontend/components/ui`)
- `@auth0/nextjs-auth0` so the client secret stays on the server
- FastAPI remains the API and the database owner. This app does not add Prisma.

## Auth

Reuse the Driftwatch regular web application on tenant `driftwatch`.

When this app is created, register its callback and logout URLs on that Auth0
application. Local defaults:

- App: `http://localhost:3000`
- Callback: `http://localhost:3000/auth/callback`
- Logout: `http://localhost:3000`

Before this app calls the scan API, create an Auth0 API and put its identifier
in `DRIFTWATCH_AUTH0_AUDIENCE`. The access token must include the account claim
`https://driftwatch.dev/account_id`. The React app never sends an account id.

## First page

`/dashboard` is the first signed-in page.

- Signed out: show Log in, which redirects to Auth0.
- Signed in: show the user from `GET /v1/me` and the impact list from
  `GET /v1/dashboard/impact`.
- Each impact row shows provider, title, severity, deadline, repos affected,
  open findings, and best confidence.
- Empty list and `401` are visible states. A `401` sends the user back to Log in.

## Later pages

1. Submit a scan with `POST /v1/scans` (`repository_id`, `provider`, `commit_sha`).
2. Billing with `POST /v1/billing/checkout` and
   `POST /v1/billing/orders/{id}/capture`.

## Done when

- `frontend/` runs with `npm` or `pnpm` on port 3000.
- Log in returns to `/dashboard` with a real `/v1/me` payload.
- `/dashboard` renders `/v1/dashboard/impact` for that account.
- The try page and review desk still run unchanged.
