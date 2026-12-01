import React, { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { getState, sendChat } from "./api";
import GroupSetup from "./GroupSetup";
import { ChatStream, Composer } from "./ChatStream";
import RightPanel from "./RightPanel";
import { Icon, Logo, ThemeToggle } from "./icons";
import "./style.css";

function App() {
  const [state, setState] = useState(null);
  const [syncError, setSyncError] = useState("");
  const [sendError, setSendError] = useState("");
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [open, setOpen] = useState(() => window.matchMedia("(min-width: 800px)").matches);
  const input = useRef(null);
  const pending = useRef(null);

  const refresh = useCallback(async (replace = false) => {
    if (pending.current && !replace) return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    try {
      const snapshot = await getState(controller.signal);
      if (!controller.signal.aborted) { setState(snapshot); setSyncError(""); }
    } catch (err) { if (!controller.signal.aborted) setSyncError(err.message); }
    finally { if (pending.current === controller) pending.current = null; }
  }, []);
  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 1000);
    return () => { clearInterval(timer); pending.current?.abort(); };
  }, [refresh]);

  function mention(name) {
    const el = input.current;
    const before = draft.slice(0, el.selectionStart);
    const prefix = before + (before && !/\s$/.test(before) ? " " : "") + "@" + name + " ";
    setDraft(prefix + draft.slice(el.selectionEnd));
    el.focus();
    requestAnimationFrame(() => el.setSelectionRange(prefix.length, prefix.length));
  }
  async function send() {
    if (state.active || sending || !draft.trim()) return;
    setSending(true);
    setSendError("");
    try {
      await sendChat(draft.trim());
      setDraft(current => current === draft ? "" : current);
      await refresh(true);
    } catch (err) { setSendError(err.message); }
    finally { setSending(false); }
  }
  const speaker = state?.active.match(/^(.+) · [^·]+$/u)?.[1].trim();
  const activity = speaker ? speaker + " 思考中" : state?.active || "空闲";
  const panelLabel = open ? "收起工作区" : "展开工作区";
  return <div className="app">{syncError && <div className="sync-error" role="alert">同步中断 · {syncError}</div>}
    {!state ? <main className="loading" role="status">正在连接 OpenBot...</main>
      : !state.people.length ? <GroupSetup onCreated={snapshot => { pending.current?.abort(); setState(snapshot); setSyncError(""); }} />
      : <><header className="topbar"><div className="wordmark"><Logo />OpenBot</div>
        <nav className="members" aria-label="提及群成员">{state.people.map(p =>
          <button key={p.name} title={"点击插入 @" + p.name} onClick={() => mention(p.name)}>@{p.name}</button>)}</nav>
        <div className="activity" role="status" title={activity}><i className={"dot " + (state.active ? "RUNNING" : "PENDING")} />
          <span>{activity}</span></div><ThemeToggle />
        <button className="icon-btn toggle" aria-label={panelLabel} title={panelLabel} aria-expanded={open} aria-controls="inspector"
          onClick={() => setOpen(!open)}><Icon name="panel" /></button></header>
      <div className="workspace"><main className="conversation"><ChatStream people={state.people} messages={state.messages}
        active={state.active} speaker={speaker} tasks={state.tasks} />
        <Composer {...{ input, draft, setDraft, send }} thinking={Boolean(state.active)} sending={sending} error={sendError} /></main>
        <RightPanel open={open} tasks={state.tasks} files={state.workspace_files} /></div></>}
  </div>;
}

createRoot(document.getElementById("root")).render(<App />);
