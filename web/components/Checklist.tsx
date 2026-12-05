"use client";
// "Innan jag handlar": the owner's own checklist on the Trading page - a reminder to think a trade through.
// Points are ticked off before a trade; when a new own position or order appears (from any device) the ticks are
// cleared for the next one. The points can be edited (add / remove) right in the panel. Stored server-side in the
// app's settings (key "checklist") so every device shows the same list and ticks.
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { Snapshot } from "@/lib/types";
import { IconPlus, IconX } from "./Icons";

interface Item { id: string; text: string }
interface State { items: Item[]; checked: string[]; notes?: string } // notes: "Min plan", free text under the list

const DEFAULT: State = {
  items: [
    "Går trenden på högre tidsram åt mitt håll?",
    "Går jag in vid en tydlig nivå – inte mitt i ingenstans?",
    "SL ligger bakom en logisk nivå, inte bara på ett belopp",
    "Minst 1:1,5 i R:R till nästa nivå",
    "Inga stora nyheter inom 30 minuter",
    "Följer jag min plan – inte FOMO eller hämnd?",
  ].map((text, i) => ({ id: `d${i}`, text })),
  checked: [],
};
const own = (c?: string) => !(c ?? "").startsWith("agent:");

export function Checklist({ snap }: { snap: Snapshot }) {
  const [st, setSt] = useState<State | null>(null);
  const [edit, setEdit] = useState(false);
  const [draft, setDraft] = useState("");
  const [notesDraft, setNotesDraft] = useState("");
  // "Min plan" folded or open, remembered per device
  const [planOpen, setPlanOpen] = useState(false);
  useEffect(() => { try { setPlanOpen(localStorage.getItem("plan-open") === "1"); } catch {} }, []);
  const togglePlan = () => setPlanOpen((o) => { try { localStorage.setItem("plan-open", o ? "0" : "1"); } catch {} return !o; });
  const stRef = useRef<State | null>(null);
  stRef.current = st;

  const save = (next: State) => {
    setSt(next);
    api("/api/settings", { method: "PUT", body: JSON.stringify({ key: "checklist", value: next }) }).catch(() => {});
  };
  useEffect(() => {
    let gone = false;
    const load = () => api<{ value: State | null }>("/api/settings?key=checklist")
      .then((r) => !gone && setSt(r.value?.items ? r.value : DEFAULT)).catch(() => !gone && setSt((cur) => cur ?? DEFAULT));
    load();
    const iv = setInterval(() => { if (!edit) load(); }, 20_000); // ticks made on another device
    return () => { gone = true; clearInterval(iv); };
  }, [edit]);

  // a new own position or pending order = a trade was placed: clear the ticks for the next one
  const tickets = [...snap.positions.filter((p) => own(p.comment)).map((p) => p.ticket),
    ...snap.orders.filter((o) => own(o.comment)).map((o) => o.ticket)];
  const seen = useRef<Set<number> | null>(null);
  const key = tickets.sort((a, b) => a - b).join(",");
  useEffect(() => {
    const now = new Set(tickets);
    if (seen.current && tickets.some((t) => !seen.current!.has(t))) {
      const cur = stRef.current;
      if (cur?.checked.length) save({ ...cur, checked: [] });
    }
    seen.current = now;
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!st) return <div className="cl-empty small muted">Laddar…</div>;
  const done = st.items.filter((i) => st.checked.includes(i.id)).length;
  const all = st.items.length > 0 && done === st.items.length;
  const toggle = (id: string) => save({ ...st, checked: st.checked.includes(id) ? st.checked.filter((x) => x !== id) : [...st.checked, id] });
  const add = () => {
    const text = draft.trim();
    if (!text) return;
    save({ ...st, items: [...st.items, { id: Date.now().toString(36), text: text.slice(0, 140) }] });
    setDraft("");
  };
  const remove = (id: string) => save({ ...st, items: st.items.filter((i) => i.id !== id), checked: st.checked.filter((x) => x !== id) });
  const startEdit = () => { setNotesDraft(st.notes ?? ""); setEdit(true); };
  const finishEdit = () => {
    if ((st.notes ?? "") !== notesDraft) save({ ...st, notes: notesDraft.slice(0, 20_000) });
    setEdit(false);
  };
  const notes = (st.notes ?? "").trim();

  return (
    <div className="cl">
      <div className={`cl-head ${all ? "ready" : ""}`}>
        <span className="small">{all ? "Allt avbockat – redo att handla" : `${done} av ${st.items.length} avbockade`}</span>
        <span className="spacer" />
        {!edit && st.checked.length > 0 && <button className="link-btn" onClick={() => save({ ...st, checked: [] })}>Nollställ</button>}
        <button className="link-btn" onClick={() => (edit ? finishEdit() : startEdit())}>{edit ? "Klar" : "Ändra"}</button>
      </div>
      <ul className="cl-list">
        {st.items.map((it) => {
          const on = st.checked.includes(it.id);
          return (
            <li key={it.id} className={on ? "on" : ""}>
              {edit ? (
                <>
                  <span className="cl-text">{it.text}</span>
                  <button className="icon-btn cl-del" aria-label={`Ta bort ${it.text}`} onClick={() => remove(it.id)}><IconX size={13} /></button>
                </>
              ) : (
                <button className="cl-item" role="checkbox" aria-checked={on} onClick={() => toggle(it.id)}>
                  <span className="cl-box" aria-hidden>{on && <svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>}</span>
                  <span className="cl-text">{it.text}</span>
                </button>
              )}
            </li>
          );
        })}
        {st.items.length === 0 && !edit && <li className="small muted">Tryck på Ändra och lägg till det du vill kolla innan varje affär.</li>}
      </ul>
      {edit && (
        <form className="cl-add" onSubmit={(e) => { e.preventDefault(); add(); }}>
          <input className="input" value={draft} maxLength={140} placeholder="Ny punkt, t.ex. Har jag väntat på stängning?" onChange={(e) => setDraft(e.target.value)} />
          <button className="btn btn-sm" type="submit" disabled={!draft.trim()} aria-label="Lägg till punkt"><IconPlus size={14} /></button>
        </form>
      )}
      {edit ? (
        <label className="cl-notes-edit">
          <span className="small muted">Min plan – rutiner, regler och påminnelser (rader som börjar med * blir punkter, 1. blir numrerade, övriga rader rubriker)</span>
          <textarea className="input" rows={10} value={notesDraft} maxLength={20_000} onChange={(e) => setNotesDraft(e.target.value)} />
        </label>
      ) : notes && (
        <div className="cl-plan">
          <button className="cl-plan-head" aria-expanded={planOpen} onClick={togglePlan}>
            <span>Min plan</span>
            <svg viewBox="0 0 24 24" className={planOpen ? "up" : ""} aria-hidden><path d="M6 9l6 6 6-6" /></svg>
          </button>
          {planOpen && <PlanText text={notes} />}
        </div>
      )}
    </div>
  );
}

// Light formatting of the plan: "* x" / "- x" bullets, "1. x" numbered, any other line a heading
function PlanText({ text }: { text: string }) {
  const blocks: { kind: "h" | "ul" | "ol"; lines: string[] }[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const bullet = /^[*•-]\s+(.*)$/.exec(line);
    const num = /^\d+[.)]\s+(.*)$/.exec(line);
    const kind = bullet ? "ul" : num ? "ol" : "h";
    const body = bullet?.[1] ?? num?.[1] ?? line;
    const last = blocks[blocks.length - 1];
    if (kind !== "h" && last?.kind === kind) last.lines.push(body);
    else blocks.push({ kind, lines: [body] });
  }
  return (
    <div className="cl-plan-body">
      {blocks.map((b, i) =>
        b.kind === "h" ? <div key={i} className="cl-plan-h">{b.lines[0]}</div>
        : b.kind === "ul" ? <ul key={i}>{b.lines.map((l, j) => <li key={j}>{l}</li>)}</ul>
        : <ol key={i}>{b.lines.map((l, j) => <li key={j}>{l}</li>)}</ol>)}
    </div>
  );
}
