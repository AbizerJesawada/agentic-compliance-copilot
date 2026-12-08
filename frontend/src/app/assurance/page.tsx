"use client";
import { useState } from "react";
import LiveEvidenceTab from "@/components/assurance/LiveEvidenceTab";
import ExceptionsTab from "@/components/assurance/ExceptionsTab";
import HistoricalReplayTab from "@/components/assurance/HistoricalReplayTab";
import AuditorRoomTab from "@/components/assurance/AuditorRoomTab";
import VendorPromisesTab from "@/components/assurance/VendorPromisesTab";
import { useSessionUser } from "@/lib/use-session";

const tabs = ["Live evidence", "Exceptions", "Historical replay", "Auditor room", "Vendor promises"];
export default function AssurancePage() {
  const [active, setActive] = useState(0), user = useSessionUser();
  const components = [LiveEvidenceTab, ExceptionsTab, HistoricalReplayTab, AuditorRoomTab, VendorPromisesTab];
  const Tab = components[active];
  return <main className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-6"><header className="space-y-2"><p className="text-xs uppercase tracking-widest text-teal-300">Assurance workspace</p><h1 className="text-3xl font-semibold">Evidence you can explain</h1><p className="max-w-3xl text-sm leading-relaxed text-zinc-400">Collect evidence, govern exceptions, replay historical decisions and share only reviewed redactions. Unknown evidence stays unknown; imported assessments are not certification.</p>{!user && <p className="text-sm text-amber-200">Sign in to create records. Review actions require an independent reviewer or admin.</p>}</header><div role="tablist" aria-label="Assurance features" className="flex flex-wrap gap-2 border-b border-zinc-700 pb-3">{tabs.map((label, index) => <button key={label} type="button" role="tab" id={`assurance-tab-${index}`} aria-selected={active === index} aria-controls={`assurance-panel-${index}`} onClick={() => setActive(index)} className={`rounded-lg px-4 py-2 text-sm ${active === index ? "bg-teal-900 text-teal-100" : "bg-zinc-900 text-zinc-300 hover:bg-zinc-800"}`}>{label}</button>)}</div><div role="tabpanel" id={`assurance-panel-${active}`} aria-labelledby={`assurance-tab-${active}`}><Tab /></div></main>;
}
