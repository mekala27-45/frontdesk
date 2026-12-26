"use client";

import { useState } from "react";
import styles from "./visit-trace.module.css";

interface Flow {
  id: string;
  category: string;
  turns: {summary: string; calls: {name: string; code: string}[]}[];
}

const names: Record<string,string> = {
  booking: "New booking", changes: "Booking change", privacy: "Privacy check",
};

export function VisitTrace({flows}: {flows: Flow[]}) {
  const [index, setIndex] = useState(0);
  const [cursor, setCursor] = useState(0);
  const flow = flows[index];
  if (!flow) return null;
  const turn = flow.turns[cursor];
  if (!turn) return null;
  return (
    <section aria-label="Booking walkthrough" className={styles.room}>
      <header>
        <div>
          <small>FICTIONAL CLINIC / RECORDED TEST</small>
          <h2>What happens before a booking?</h2>
          <p>Choose a scenario and follow the recorded turns. Each summary shows exactly which tools ran.</p>
        </div>
        <div className={styles.scenarios}>
          {flows.map((item, i) => (
            <button key={item.id} aria-pressed={index === i}
              onClick={() => {setIndex(i); setCursor(0);}}>
              {names[item.category]}
            </button>
          ))}
        </div>
      </header>
      <div className={styles.body}>
        <ol>
          {flow.turns.map((step,i) => (
            <li key={i}>
              <button aria-current={cursor === i ? "step" : undefined} onClick={() => setCursor(i)}>
                <span>{i+1}</span>{step.summary}
              </button>
            </li>
          ))}
        </ol>
        <div className={styles.receipt} aria-live="polite">
          <small>{flow.id} · Turn {cursor+1} of {flow.turns.length}</small>
          <h3>{turn.summary}</h3>
          {turn.calls.length ? turn.calls.map((call,i) => (
            <div key={i} className={styles.call}>
              <code>{call.name}</code><b>{call.code}</b>
            </div>
          )) : <p>No tool call recorded for this turn.</p>}
          <button className={styles.next} disabled={flow.turns.length===1}
            onClick={() => setCursor((cursor+1)%flow.turns.length)}>
            {flow.turns.length===1 ? "Single turn" : cursor===flow.turns.length-1 ? "Start again" : "Next turn →"}
          </button>
        </div>
      </div>
    </section>
  );
}
