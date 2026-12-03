import type { ReactNode } from "react";

export function cx(...values: Array<string | false | null | undefined>) {
  return values.filter(Boolean).join(" ");
}

export const inputClass =
  "w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 " +
  "outline-none transition placeholder:text-zinc-600 focus:border-teal-500 " +
  "focus:ring-2 focus:ring-teal-500/20 disabled:opacity-50";

export const buttonPrimary =
  "inline-flex items-center justify-center gap-2 rounded-lg bg-teal-400 px-4 py-2 " +
  "text-sm font-semibold text-zinc-950 transition hover:bg-teal-300 " +
  "disabled:cursor-not-allowed disabled:opacity-50";

export const buttonGhost =
  "inline-flex items-center justify-center gap-2 rounded-lg border border-zinc-700 " +
  "px-3 py-2 text-sm text-zinc-300 transition hover:bg-zinc-800 hover:text-zinc-100 " +
  "disabled:cursor-not-allowed disabled:opacity-50";

export const muted = "text-sm text-zinc-400";

export function Page({
  children,
  width = "wide",
}: {
  children: ReactNode;
  width?: "wide" | "reading";
}) {
  return (
    <main
      className={cx(
        "mx-auto w-full space-y-6 p-4 sm:p-8",
        width === "wide" ? "max-w-7xl" : "max-w-3xl",
      )}
    >
      {children}
    </main>
  );
}

export function PageHeader({
  title,
  description,
  actions,
  eyebrow,
}: {
  title: string;
  description?: string;
  actions?: ReactNode;
  eyebrow?: string;
}) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        {eyebrow && (
          <p className="mb-1 text-xs font-semibold uppercase tracking-[0.18em] text-teal-400">
            {eyebrow}
          </p>
        )}
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">
          {title}
        </h1>
        {description && (
          <p className="mt-2 max-w-2xl text-sm text-zinc-400">{description}</p>
        )}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

export function Card({
  children,
  title,
  description,
  actions,
  className,
  as: Tag = "section",
}: {
  children?: ReactNode;
  title?: string;
  description?: string;
  actions?: ReactNode;
  className?: string;
  as?: "section" | "article" | "div";
}) {
  return (
    <Tag
      className={cx(
        "min-w-0 rounded-xl border border-zinc-800 bg-zinc-900/60 p-5 shadow-sm",
        className,
      )}
    >
      {(title || actions) && (
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            {title && <h2 className="text-base font-semibold">{title}</h2>}
            {description && (
              <p className="mt-1 text-sm text-zinc-400">{description}</p>
            )}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </div>
      )}
      {children}
    </Tag>
  );
}

const tones = {
  neutral: "border-zinc-700 bg-zinc-800/60 text-zinc-300",
  teal: "border-teal-800 bg-teal-950/60 text-teal-300",
  amber: "border-amber-800 bg-amber-950/50 text-amber-300",
  rose: "border-rose-800 bg-rose-950/50 text-rose-300",
  violet: "border-violet-800 bg-violet-950/50 text-violet-300",
} as const;

export type Tone = keyof typeof tones;

export function Badge({
  children,
  tone = "neutral",
  className,
}: {
  children: ReactNode;
  tone?: Tone;
  className?: string;
}) {
  return (
    <span
      className={cx(
        "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium",
        tones[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

export function Stat({
  label,
  value,
  hint,
  tone = "neutral",
}: {
  label: string;
  value: string | number;
  hint?: string;
  tone?: Tone;
}) {
  const accent =
    tone === "rose"
      ? "text-rose-300"
      : tone === "amber"
        ? "text-amber-300"
        : tone === "teal"
          ? "text-teal-300"
          : "text-zinc-100";
  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
      <p className="text-xs font-medium uppercase tracking-wide text-zinc-500">
        {label}
      </p>
      <p className={cx("mt-1 text-2xl font-semibold tabular-nums", accent)}>
        {value}
      </p>
      {hint && <p className="mt-1 text-xs text-zinc-500">{hint}</p>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <p className="rounded-lg border border-dashed border-zinc-800 px-4 py-6 text-center text-sm text-zinc-500">
      {children}
    </p>
  );
}

export function ErrorBanner({ children }: { children: ReactNode }) {
  return (
    <p
      role="alert"
      className="rounded-lg border border-rose-800 bg-rose-950/40 px-4 py-3 text-sm text-rose-200"
    >
      {children}
    </p>
  );
}

export function Field({
  label,
  hint,
  children,
  className,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <label className={cx("block space-y-1.5 text-sm", className)}>
      <span className="font-medium text-zinc-300">{label}</span>
      {children}
      {hint && <span className="block text-xs text-zinc-500">{hint}</span>}
    </label>
  );
}
