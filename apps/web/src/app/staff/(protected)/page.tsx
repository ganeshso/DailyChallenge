"use client";

export default function StaffHomePage() {
  return (
    <section aria-labelledby="staff-home-title">
      <p className="text-sm font-semibold tracking-wide text-primary uppercase">
        Staff workspace
      </p>
      <h1
        className="mt-2 text-3xl font-bold tracking-tight"
        id="staff-home-title"
      >
        Welcome to Daily Challenge
      </h1>
      <p className="mt-3 max-w-2xl leading-7 text-foreground/70">
        Your staff sign-in is ready. Learning management and staff
        administration are planned for DC-92; question management and challenge
        scheduling for DC-93; dashboard summaries and reports for DC-94.
      </p>
      <div className="mt-8 grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {[
          ["DC-92", "Learning management and staff administration"],
          ["DC-93", "Question bank and challenge scheduling"],
          ["DC-94", "Dashboard summaries and performance reports"],
        ].map(([story, label]) => (
          <article
            className="rounded-2xl border bg-card p-5 shadow-sm"
            key={story}
          >
            <p className="text-xs font-bold tracking-wide text-primary uppercase">
              Coming in {story}
            </p>
            <h2 className="mt-2 font-semibold">{label}</h2>
          </article>
        ))}
      </div>
    </section>
  );
}
