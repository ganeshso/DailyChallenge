import { SiteHeader } from "@/components/layout/site-header";

export default function Home() {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-6xl flex-col px-5 py-6 sm:px-8 sm:py-10">
      <SiteHeader />

      <section
        aria-labelledby="welcome-title"
        className="grid flex-1 items-center gap-12 py-16 md:grid-cols-2 md:py-24"
        id="home"
      >
        <div className="max-w-xl">
          <p className="mb-5 inline-flex items-center gap-2 rounded-full bg-secondary px-4 py-2 text-sm font-semibold text-foreground">
            <span
              aria-hidden="true"
              className="size-2 rounded-full bg-primary"
            />
            A little maths, every day
          </p>
          <h1
            className="text-4xl leading-tight font-bold tracking-tight text-foreground sm:text-5xl lg:text-6xl"
            id="welcome-title"
          >
            Make room for a little maths magic.
          </h1>
          <p className="mt-6 max-w-lg text-lg leading-8 text-foreground/75">
            Daily maths challenges for students in Classes 3–5. Build confidence
            one fun problem at a time.
          </p>
          <p className="mt-8 text-sm font-medium text-foreground/60">
            A friendly place to practise, learn, and grow.
          </p>
        </div>

        <section
          aria-labelledby="challenge-preview-title"
          className="relative mx-auto grid aspect-square w-full max-w-sm place-items-center rounded-[2rem] bg-secondary p-6 sm:p-10"
        >
          <div
            aria-hidden="true"
            className="absolute top-8 right-8 size-8 rotate-12 rounded-lg bg-accent sm:top-10 sm:right-10"
          />
          <div
            aria-hidden="true"
            className="absolute bottom-10 left-8 size-5 rounded-full bg-primary/30 sm:bottom-12 sm:left-10"
          />
          <div className="w-full rounded-3xl border bg-card p-7 shadow-sm sm:p-9">
            <h2
              className="text-sm font-semibold tracking-wide text-primary uppercase"
              id="challenge-preview-title"
            >
              Example daily challenge
            </h2>
            <p className="mt-6 text-center text-2xl font-bold tracking-tight text-foreground sm:text-3xl">
              What is 12 plus 8?
            </p>
            <ul
              aria-label="Answer choices"
              className="mt-8 flex list-none justify-center gap-3 p-0"
            >
              {[18, 20, 22].map((answer) => (
                <li
                  className="grid size-12 place-items-center rounded-xl bg-muted text-sm font-semibold text-foreground/70"
                  key={answer}
                >
                  {answer}
                </li>
              ))}
            </ul>
          </div>
        </section>
      </section>

      <footer className="border-t pt-5 text-sm text-foreground/60">
        Small steps add up. Let&apos;s make maths a daily habit.
      </footer>
    </main>
  );
}
