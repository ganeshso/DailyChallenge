export function LoadingIndicator({ label }: { label: string }) {
  return (
    <div
      aria-busy="true"
      aria-live="polite"
      className="rounded-2xl border bg-card px-6 py-5 shadow-sm"
      role="status"
    >
      <p className="font-semibold">{label}</p>
      <p className="mt-1 text-sm text-foreground/65">
        Please wait while this view loads.
      </p>
    </div>
  );
}

export function ErrorState({
  title,
  message,
  onRetry,
}: {
  title: string;
  message: string;
  onRetry?: () => void;
}) {
  return (
    <section
      aria-labelledby="async-error-title"
      className="rounded-2xl border border-red-300 bg-red-50 p-5 text-red-950"
      role="alert"
    >
      <h2 className="font-bold" id="async-error-title">
        {title}
      </h2>
      <p className="mt-2 text-sm leading-6">{message}</p>
      {onRetry ? (
        <button
          className="mt-4 rounded-lg border border-red-400 px-3 py-2 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-800"
          onClick={onRetry}
          type="button"
        >
          Try again
        </button>
      ) : null}
    </section>
  );
}

export function EmptyState({
  title,
  message,
}: {
  title: string;
  message: string;
}) {
  return (
    <section
      aria-labelledby="async-empty-title"
      className="rounded-2xl border border-dashed bg-card p-6"
      role="status"
    >
      <h2 className="font-bold" id="async-empty-title">
        {title}
      </h2>
      <p className="mt-2 text-sm leading-6 text-foreground/65">{message}</p>
    </section>
  );
}
