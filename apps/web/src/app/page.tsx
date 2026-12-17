export default function Home() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 px-6 py-16">
      <section className="w-full max-w-2xl rounded-3xl border border-slate-200 bg-white p-8 shadow-sm sm:p-12">
        <p className="text-sm font-semibold tracking-[0.16em] text-emerald-700 uppercase">
          Daily Challenge
        </p>
        <h1 className="mt-4 text-4xl font-semibold tracking-tight text-slate-950 sm:text-5xl">
          Daily Challenge
        </h1>
        <p className="mt-5 max-w-xl text-lg leading-8 text-slate-600">
          Daily maths challenges that make learning engaging.
        </p>
      </section>
    </main>
  );
}
