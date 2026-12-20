import Link from "next/link";

import { Button } from "@/components/ui/button";

const loginHref = "/auth/login?returnTo=/dashboard";
const sourceHref = "https://github.com/Bilalk0804/Self-Maintaining-APIs";

const breaks = [
  {
    name: "Hard break",
    tone: "text-breaking",
    text: "An endpoint is removed, or a required parameter is added. You hear about it from a 4xx.",
  },
  {
    name: "Silent change",
    tone: "text-behavioral",
    text: "A default, an enum value, or a rounding change. The changelog skips it. The spec diff does not.",
  },
  {
    name: "Deadline",
    tone: "text-deadline",
    text: "A preview model shuts down on a published date. The notice never reaches the owner of the call.",
  },
] as const;

const linkClass =
  "inline-flex h-11 items-center text-sm underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring";

export function HomeLanding() {
  return (
    <>
      <header className="relative flex h-16 items-center justify-between px-5 sm:px-8">
        <a href="#patch" className={linkClass}>
          The patch
        </a>
        <Link
          href="/"
          className="absolute left-1/2 -translate-x-1/2 font-heading text-[1.65rem] leading-none font-normal tracking-tight focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring"
        >
          Radius
        </Link>
        <a href={loginHref} className={`${linkClass} ml-auto`}>
          Log in
        </a>
      </header>

      <main>
        <section className="px-5 pt-16 pb-8 text-center sm:px-8 sm:pt-28">
          <h1 className="mx-auto max-w-[14em] font-heading text-[2.65rem] leading-[1.08] font-normal tracking-tight sm:text-[4.75rem]">
            Does your code care, and what exactly do you change?
          </h1>
          <p className="mx-auto mt-8 max-w-[34rem] text-lg leading-relaxed">
            Dependabot for API changes.
          </p>
          <div className="mt-8">
            <Button asChild className="h-12 rounded-full px-6 text-base">
              <Link href="/dashboard">Open the desk</Link>
            </Button>
          </div>
        </section>

        <p className="px-5 text-center font-heading text-[2rem] leading-tight font-normal text-muted-foreground sm:text-5xl">
          63 changes. 1 finding. 1 line.
        </p>
        <p className="mx-auto mt-4 max-w-[34rem] px-5 text-center leading-relaxed">
          One month of Stripe, against a fixture repo with five real call sites and five decoys.
          90.7% of the spec diff was noise. Zero false positives.
        </p>

        <section id="patch" className="scroll-mt-8 px-5 py-20 sm:px-8 sm:py-28">
          <h2 className="text-center font-heading text-4xl leading-[1.1] font-normal tracking-tight sm:text-5xl">
            One renamed parameter.
          </h2>
          <figure className="mx-auto mt-10 max-w-3xl">
            <figcaption className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 font-mono text-sm">
              <span>app/Checkout.py</span>
              <span>param_renamed · 0.931</span>
            </figcaption>
            <pre className="mt-4 overflow-x-auto text-left font-mono text-sm leading-7">
              <code>
                <span className="block">{"session = client.checkout.sessions.create("}</span>
                <span className="block">{'    mode="payment",'}</span>
                <span className="block text-breaking">
                  {'-   payment_method_types=["card", "link"],'}
                </span>
                <span className="block">
                  {'+   allowed_payment_method_types=["card", "link"],'}
                </span>
                <span className="block">
                  {'    line_items=[{"price": price_id, "quantity": 1}],'}
                </span>
              </code>
            </pre>
          </figure>
        </section>

        <section aria-labelledby="breaks-title" className="px-5 pb-8 sm:px-8">
          <h2
            id="breaks-title"
            className="mx-auto max-w-[16em] text-center font-heading text-4xl leading-[1.1] font-normal tracking-tight sm:text-5xl"
          >
            The changes a version bump does not catch.
          </h2>
          <ul className="mx-auto mt-12 grid max-w-5xl gap-10 sm:grid-cols-3 sm:gap-8">
            {breaks.map((item) => (
              <li key={item.name}>
                <p className={`font-heading text-2xl font-normal ${item.tone}`}>{item.name}</p>
                <p className="mt-3 max-w-[28rem] leading-relaxed">{item.text}</p>
              </li>
            ))}
          </ul>
        </section>

        <section className="px-5 py-20 text-center sm:px-8 sm:py-28">
          <p className="mx-auto max-w-[14em] font-heading text-4xl leading-[1.1] font-normal tracking-tight sm:text-5xl">
            The model writes the note. It is never asked the question.
          </p>
          <div className="mt-8">
            <Button asChild className="h-12 rounded-full px-6 text-base">
              <Link href="/dashboard">Open the desk</Link>
            </Button>
          </div>
        </section>
      </main>

      <footer className="px-5 py-8 sm:px-8">
        <div className="mx-auto flex w-full max-w-5xl flex-wrap items-baseline justify-between gap-x-8 gap-y-3 text-sm">
          <p>Radius · pre-1.0</p>
          <a href={sourceHref} className={linkClass}>
            Source on GitHub
          </a>
        </div>
      </footer>
    </>
  );
}
