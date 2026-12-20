import type { Metadata } from "next";

import { DashboardFrame } from "@/components/dashboard/DashboardFrame";
import { DashboardNotice } from "@/components/dashboard/DashboardNotice";
import { ImpactTable } from "@/components/dashboard/ImpactTable";
import { apiBaseUrl, loadDashboard } from "@/lib/api";
import { apiAudience, auth0 } from "@/lib/auth0";

export const metadata: Metadata = {
  title: "Impact",
};

const login = {
  href: "/auth/login?returnTo=/dashboard",
  label: "Log in",
};

export default async function DashboardPage() {
  const session = await auth0.getSession();
  if (!session) {
    return (
      <DashboardFrame summary="Sign in to see open impact for your account.">
        <DashboardNotice action={login}>
          Log in to load your account and the changes that reach it.
        </DashboardNotice>
      </DashboardFrame>
    );
  }

  const subject = session.user.sub ?? "signed in";
  if (!apiAudience()) {
    return (
      <DashboardFrame
        summary="This session cannot call the API until AUTH0_AUDIENCE is set."
        signedIn
        subject={subject}
      >
        <DashboardNotice>
          Set AUTH0_AUDIENCE to the Auth0 API identifier. FastAPI must use that same value
          as DRIFTWATCH_AUTH0_AUDIENCE, and a Login Action must put
          https://driftwatch.dev/account_id on the access token.
        </DashboardNotice>
      </DashboardFrame>
    );
  }

  let token: string;
  try {
    const access = await auth0.getAccessToken();
    token = access.token;
  } catch {
    return (
      <DashboardFrame summary="The API rejected this session." signedIn subject={subject}>
        <DashboardNotice action={login}>
          Log in again. The access token needs the account claim
          https://driftwatch.dev/account_id.
        </DashboardNotice>
      </DashboardFrame>
    );
  }

  const result = await loadDashboard(token);
  if (result.kind === "unauthorized") {
    return (
      <DashboardFrame summary="The API rejected this session." signedIn subject={subject}>
        <DashboardNotice action={login}>
          Log in again. The access token needs the account claim
          https://driftwatch.dev/account_id.
        </DashboardNotice>
      </DashboardFrame>
    );
  }
  if (result.kind === "unreachable") {
    return (
      <DashboardFrame
        summary={`The API at ${apiBaseUrl()} did not respond.`}
        signedIn
        subject={subject}
      >
        <DashboardNotice>Start the FastAPI app, then reload this page.</DashboardNotice>
      </DashboardFrame>
    );
  }
  if (result.kind === "invalid") {
    return (
      <DashboardFrame
        summary="The API returned a payload this page does not understand."
        signedIn
        subject={subject}
      >
        <DashboardNotice>
          GET /v1/me or GET /v1/dashboard/impact did not match the dashboard contract.
        </DashboardNotice>
      </DashboardFrame>
    );
  }
  if (result.kind === "error") {
    return (
      <DashboardFrame
        summary={`The API returned ${result.status}.`}
        signedIn
        subject={subject}
      >
        <DashboardNotice>Reload this page after the API is ready.</DashboardNotice>
      </DashboardFrame>
    );
  }

  const count = result.impact.length;
  const summary =
    count === 0
      ? "No open impact for this account."
      : `${count} open ${count === 1 ? "change" : "changes"}, soonest deadline first.`;

  return (
    <DashboardFrame
      summary={summary}
      signedIn
      subject={result.me.subject}
      accountId={result.me.account_id}
      scopes={result.me.scopes}
    >
      {count === 0 ? (
        <DashboardNotice>
          No open impact for this account.{" "}
          <span className="mt-2 block font-mono text-sm">{result.me.account_id}</span>
        </DashboardNotice>
      ) : (
        <ImpactTable rows={result.impact} />
      )}
    </DashboardFrame>
  );
}
