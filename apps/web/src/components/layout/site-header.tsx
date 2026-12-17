export function SiteHeader() {
  return (
    <header className="flex items-center justify-between">
      <a
        aria-label="Daily Challenge home"
        className="flex items-center gap-3 rounded-md font-semibold tracking-tight focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-primary"
        href="#home"
      >
        <span
          aria-hidden="true"
          className="grid size-10 place-items-center rounded-2xl bg-primary text-lg text-white"
        >
          +
        </span>
        <span>Daily Challenge</span>
      </a>
      <span className="rounded-full border bg-card px-3 py-1.5 text-sm font-medium text-foreground">
        Classes 3–5
      </span>
    </header>
  );
}
