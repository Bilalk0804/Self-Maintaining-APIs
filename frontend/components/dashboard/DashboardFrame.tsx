import { Button } from "@/components/ui/button";

type DashboardFrameProps = {
  summary: string;
  signedIn?: boolean;
  subject?: string;
  accountId?: string;
  scopes?: string[];
  children: React.ReactNode;
};

export function DashboardFrame({
  summary,
  signedIn = false,
  subject,
  accountId,
  scopes = [],
  children,
}: DashboardFrameProps) {
  return (
    <>
      <header className="flex flex-wrap items-end justify-between gap-x-8 gap-y-4 border-b border-border px-7 py-5">
        <div>
          <p className="font-heading text-[1.7rem] leading-none font-semibold tracking-tight">
            Radius
          </p>
          <h1 className="mt-1.5 text-[0.95rem] font-medium text-muted-foreground">Impact</h1>
        </div>
        <div className="flex flex-wrap items-end justify-end gap-4">
          <p className="max-w-xl text-right text-sm" aria-live="polite">
            {summary}
          </p>
          {signedIn ? (
            <p className="font-mono text-xs text-muted-foreground">
              {subject}
              {accountId ? <span className="mt-1 block">{accountId}</span> : null}
              {scopes.length > 0 ? (
                <span className="mt-1 block">scopes {scopes.join(", ")}</span>
              ) : null}
            </p>
          ) : null}
          {signedIn ? (
            <Button asChild variant="outline" className="h-11 px-4">
              <a href="/auth/logout">Log out</a>
            </Button>
          ) : null}
        </div>
      </header>
      <main className="px-7 py-6">{children}</main>
    </>
  );
}
