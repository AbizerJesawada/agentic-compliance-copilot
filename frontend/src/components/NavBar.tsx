"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  ChevronDown,
  LayoutDashboard,
  LogOut,
  Menu,
  ShieldCheck,
  X,
} from "lucide-react";
import { logout, restoreSession } from "@/lib/api";
import { useSessionUser } from "@/lib/use-session";
import { HealthStatus } from "@/components/HealthStatus";
import { cx } from "@/components/ui";

type NavItem = { href: string; label: string; description?: string };

const primary: NavItem[] = [
  { href: "/", label: "Chat" },
  { href: "/dashboard", label: "Dashboard" },
  { href: "/documents", label: "Documents" },
  { href: "/obligations", label: "Obligations" },
  { href: "/agent", label: "Evidence agent" },
  { href: "/assurance", label: "Assurance workspace" },
];

const groups: { label: string; items: NavItem[] }[] = [
  {
    label: "Analyse",
    items: [
      { href: "/compare", label: "Compare documents" },
      { href: "/change-impact", label: "Change impact" },
      { href: "/gap-analysis", label: "Gap analysis" },
      { href: "/investigations", label: "Evidence investigations" },
    ],
  },
  {
    label: "Operate",
    items: [
      { href: "/controls", label: "Controls" },
      { href: "/control-monitoring", label: "Control monitoring" },
      { href: "/evaluation", label: "Evaluation" },
      { href: "/audit", label: "Audit trail" },
      { href: "/upload", label: "Upload documents" },
    ],
  },
];

function isActive(pathname: string, href: string) {
  return href === "/" ? pathname === "/" : pathname.startsWith(href);
}

export function NavBar() {
  const router = useRouter();
  const pathname = usePathname();
  const user = useSessionUser();
  const [logoutError, setLogoutError] = useState("");
  useEffect(() => {
    if (pathname === "/auditor-room/access") return;
    const controller = new AbortController();
    restoreSession(controller.signal).catch(() => { /* Retry on next navigation/reload. */ });
    return () => controller.abort();
  }, [pathname]);
  const [moreOpen, setMoreOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const moreRef = useRef<HTMLDivElement>(null);

  function closeMenus() {
    setMoreOpen(false);
    setMobileOpen(false);
  }

  useEffect(() => {
    if (!moreOpen) return;
    function onPointer(event: MouseEvent) {
      if (!moreRef.current?.contains(event.target as Node)) setMoreOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setMoreOpen(false);
    }
    document.addEventListener("mousedown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [moreOpen]);

  async function handleLogout() {
    setLogoutError("");
    try {
      await logout();
      closeMenus();
      router.push("/login");
    } catch {
      setLogoutError("Sign-out could not be confirmed. Retry before leaving this device.");
    }
  }

  const linkClass = (href: string) =>
    cx(
      "rounded-lg px-3 py-1.5 text-sm transition",
      isActive(pathname, href)
        ? "bg-zinc-800 font-medium text-zinc-100"
        : "text-zinc-400 hover:bg-zinc-800/70 hover:text-zinc-100",
    );

  const anyGroupActive = groups.some((group) =>
    group.items.some((item) => isActive(pathname, item.href)),
  );

  if (pathname === "/auditor-room/access") return null;

  return (
    <nav className="sticky top-0 z-40 border-b border-zinc-800 bg-zinc-950/95 backdrop-blur">
      {logoutError && <p role="alert" className="p-2 text-sm text-rose-300">{logoutError} <button onClick={() => void handleLogout()} className="underline">Retry sign out</button></p>}
      <div className="mx-auto flex min-h-14 max-w-[1600px] items-center gap-3 px-3 sm:px-6">
        <Link href="/" className="flex shrink-0 items-center gap-2" onClick={closeMenus}>
          <span className="grid size-8 place-items-center rounded-lg bg-teal-400 text-zinc-950">
            <ShieldCheck size={18} />
          </span>
          <span className="hidden text-sm font-semibold sm:inline">
            Compliance Copilot
          </span>
        </Link>

        <div className="hidden min-w-0 flex-1 items-center gap-1 lg:flex">
          {primary.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className={linkClass(item.href)}
              onClick={closeMenus}
            >
              {item.label}
            </Link>
          ))}

          <div className="relative" ref={moreRef}>
            <button
              type="button"
              onClick={() => setMoreOpen((open) => !open)}
              aria-expanded={moreOpen}
              aria-haspopup="true"
              className={cx(
                "flex items-center gap-1 rounded-lg px-3 py-1.5 text-sm transition",
                anyGroupActive
                  ? "bg-zinc-800 font-medium text-zinc-100"
                  : "text-zinc-400 hover:bg-zinc-800/70 hover:text-zinc-100",
              )}
            >
              More
              <ChevronDown
                size={14}
                className={cx("transition", moreOpen && "rotate-180")}
              />
            </button>

            {moreOpen && (
              <div className="absolute left-0 top-full mt-2 w-72 rounded-xl border border-zinc-800 bg-zinc-900 p-2 shadow-xl">
                {groups.map((group) => (
                  <div key={group.label} className="py-1">
                    <p className="px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-zinc-500">
                      {group.label}
                    </p>
                    {group.items.map((item) => (
                      <Link
                        key={item.href}
                        href={item.href}
                        onClick={closeMenus}
                        className={cx(
                          "block rounded-md px-2 py-1.5 text-sm",
                          isActive(pathname, item.href)
                            ? "bg-zinc-800 text-zinc-100"
                            : "text-zinc-300 hover:bg-zinc-800",
                        )}
                      >
                        {item.label}
                      </Link>
                    ))}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="ml-auto hidden items-center gap-2 md:flex">
          <div className="hidden min-[1440px]:flex">
            <HealthStatus />
          </div>
          {user ? (
            <>
              <Link
                href="/dashboard"
                className="flex items-center gap-2 rounded-lg border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300 transition hover:bg-zinc-800"
              >
                <LayoutDashboard size={14} />
                <span className="max-w-24 truncate">{user.username}</span>
                <span className="rounded bg-teal-950 px-1.5 py-0.5 text-[10px] uppercase text-teal-300">
                  {user.role}
                </span>
              </Link>
              <button
                type="button"
                onClick={handleLogout}
                className="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs text-zinc-400 transition hover:bg-zinc-800 hover:text-rose-300"
              >
                <LogOut size={14} /> Sign out
              </button>
            </>
          ) : (
            <Link
              href="/login"
              className="rounded-lg border border-zinc-700 px-3 py-1.5 text-sm text-zinc-300 transition hover:bg-zinc-800"
            >
              Sign in
            </Link>
          )}
        </div>

        <button
          type="button"
          onClick={() => setMobileOpen((open) => !open)}
          aria-expanded={mobileOpen}
          aria-label={mobileOpen ? "Close navigation" : "Open navigation"}
          className="ml-auto rounded-lg border border-zinc-700 p-2 text-zinc-300 lg:hidden"
        >
          {mobileOpen ? <X size={18} /> : <Menu size={18} />}
        </button>
      </div>

      {mobileOpen && (
        <div className="max-h-[75vh] overflow-y-auto border-t border-zinc-800 px-3 py-3 lg:hidden">
          <div className="flex flex-wrap gap-1">
            {primary.map((item) => (
              <Link
                key={item.href}
                href={item.href}
                className={linkClass(item.href)}
                onClick={closeMenus}
              >
                {item.label}
              </Link>
            ))}
          </div>
          {groups.map((group) => (
            <div key={group.label} className="mt-3">
              <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-zinc-500">
                {group.label}
              </p>
              <div className="mt-1 flex flex-wrap gap-1">
                {group.items.map((item) => (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={linkClass(item.href)}
                    onClick={closeMenus}
                  >
                    {item.label}
                  </Link>
                ))}
              </div>
            </div>
          ))}
          <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-zinc-800 pt-3">
            <HealthStatus />
            {user ? (
              <button
                type="button"
                onClick={handleLogout}
                className="rounded-lg border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300"
              >
                Sign out {user.username}
              </button>
            ) : (
              <Link
                href="/login"
                className="rounded-lg border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300"
              >
                Sign in
              </Link>
            )}
          </div>
        </div>
      )}
    </nav>
  );
}
