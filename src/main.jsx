import React, { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { listRooms, getRoomState, sendRoomChat } from "./api";
import GroupSetup from "./GroupSetup";
import { ChatStream, Composer } from "./ChatStream";
import RightPanel from "./RightPanel";
import { Icon, Logo, ThemeToggle } from "./icons";
import "./style.css";

function usePolling(load, apply, interval) {
  const [error, setError] = useState("");
  const pending = useRef(null);
  const sequence = useRef(0);
  const mounted = useRef(false);
  const refresh = useCallback(async (replace = false) => {
    if (!mounted.current || (pending.current && !replace)) return;
    const request = ++sequence.current;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    try {
      const data = await load(controller.signal);
      if (request === sequence.current) { apply(data); setError(""); }
    } catch (err) { if (request === sequence.current) setError(err.message); }
    finally { if (request === sequence.current) pending.current = null; }
  }, [load, apply]);
  useEffect(() => {
    mounted.current = true;
    refresh();
    const timer = setInterval(refresh, interval);
    return () => {
      mounted.current = false;
      sequence.current++;
      clearInterval(timer);
      pending.current?.abort();
      pending.current = null;
    };
  }, [refresh, interval]);
  return { refresh, error, mounted };
}

function RoomView({ roomId }) {
  const [state, setState] = useState(null);
  const [sendError, setSendError] = useState("");
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [open, setOpen] = useState(() => window.matchMedia("(min-width: 800px)").matches);
  const input = useRef(null);
  const load = useCallback(signal => getRoomState(roomId, signal), [roomId]);
  const accept = useCallback(data => { if (data.room_id === roomId) setState(data); }, [roomId]);
  const { refresh, error, mounted } = usePolling(load, accept, 1000);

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
      await sendRoomChat(roomId, draft.trim());
      if (!mounted.current) return;
      setDraft(current => current === draft ? "" : current);
      await refresh(true);
    } catch (err) { setSendError(err.message); }
    finally { setSending(false); }
  }
  const speaker = state?.active.match(/^(.+) · [^·]+$/u)?.[1].trim();
  const activity = speaker ? speaker + " 思考中" : state?.active || "空闲";
  const panelLabel = open ? "收起工作区" : "展开工作区";
  return <>{error && <div className="sync-error" role="alert">同步中断 · {error}</div>}
    {!state ? <main className="loading" role="status">正在打开群聊...</main> : <>
      <header className="topbar"><strong className="room-name" title={state.title}>{state.title}</strong>
        <nav className="members" aria-label="提及群成员">{state.people.map(p =>
          <button key={p.name} title={"点击插入 @" + p.name} onClick={() => mention(p.name)}>@{p.name}</button>)}</nav>
        <div className="activity" role="status" title={activity}><i className={"dot " + (state.active ? "RUNNING" : "PENDING")} />
          <span>{activity}</span></div><ThemeToggle />
        <button className="icon-btn toggle" aria-label={panelLabel} title={panelLabel} aria-expanded={open} aria-controls="inspector"
          onClick={() => setOpen(!open)}><Icon name="panel" /></button></header>
      <div className="workspace"><main className="conversation"><ChatStream people={state.people} messages={state.messages}
        active={state.active} speaker={speaker} tasks={state.tasks} />
        <Composer {...{ input, draft, setDraft, send }} thinking={Boolean(state.active)} sending={sending} error={sendError} /></main>
        <RightPanel open={open} roomId={roomId} tasks={state.tasks} files={state.workspace_files}
          workspaceDir={state.workspace_dir} isCustomWorkspace={state.is_custom_workspace} workspaceAvailable={state.workspace_available}
          onUpload={() => refresh(true)} /></div></>}
  </>;
}

function RoomSidebar({ rooms, selected, onSelect, onNew, onClose }) {
  return <aside className="room-sidebar" aria-label="群聊侧栏">
    <div className="sidebar-brand"><div className="wordmark"><Logo />OpenBot</div>
      <button className="icon-btn" title="收起群聊列表" aria-label="收起群聊列表" onClick={onClose}><Icon name="panel" /></button></div>
    <button className="new-room" onClick={onNew}><Icon name="add" />新建群聊</button>
    <nav aria-label="历史群聊">{rooms?.map(r => <button key={r.id} title={r.title}
      aria-current={selected === r.id ? "page" : undefined} onClick={() => onSelect(r.id)}>
      <span className="room-item-title"><strong>{r.title}</strong>
        {(r.active || r.running_tasks > 0) && <i className="dot RUNNING" role="img" aria-label="该群仍在运行" title="该群仍在运行" />}</span>
      <small>{r.people.map(p => p.name).join("、")}</small></button>)}</nav>
  </aside>;
}

function App() {
  const [rooms, setRooms] = useState(null);
  const [roomId, setRoomId] = useState(() => {
    try { return localStorage.getItem("openbot-last-room"); } catch { return null; }
  });
  const [creating, setCreating] = useState(false);
  const [sidebar, setSidebar] = useState(() => window.matchMedia("(min-width: 1000px)").matches);
  const acceptList = useCallback(({ rooms: items }) => {
    setRooms(items);
    setRoomId(id => items.some(r => r.id === id) ? id : items[0]?.id ?? null);
  }, []);
  const { refresh, error } = usePolling(listRooms, acceptList, 3000);
  const current = rooms?.find(r => r.id === roomId);
  const selectedId = current?.id;
  useEffect(() => {
    if (selectedId) {
      try { localStorage.setItem("openbot-last-room", selectedId); } catch { /* 存储不可用时仍可切群。 */ }
    }
  }, [selectedId]);

  function navigate(id, setup = false) {
    setRoomId(id);
    setCreating(setup);
    if (window.matchMedia("(max-width: 999px)").matches) setSidebar(false);
  }
  function created(state) {
    setRooms(items => [{ id: state.room_id, title: state.title, people: state.people, active: state.active, running_tasks: 0 },
      ...items.filter(r => r.id !== state.room_id)]);
    navigate(state.room_id);
    refresh(true);
  }

  return <div className="app">{error && <div className="sync-error" role="alert">群聊列表同步中断 · {error}</div>}
    <div className="room-shell">
      {sidebar && <RoomSidebar rooms={rooms} selected={creating ? null : roomId} onSelect={navigate}
        onNew={() => navigate(roomId, true)} onClose={() => setSidebar(false)} />}
      <div className={"room-content" + (sidebar ? "" : " sidebar-closed")}>
        {!sidebar && <button className="icon-btn open-rooms" title="展开群聊列表" aria-label="展开群聊列表" onClick={() => setSidebar(true)}><Icon name="panel" /></button>}
        {rooms === null ? <main className="loading" role="status">正在连接 OpenBot...</main>
          : creating || !current ? <GroupSetup current={current} onCancel={() => setCreating(false)} onCreated={created} />
          : <RoomView key={roomId} roomId={roomId} />}
      </div>
    </div>
  </div>;
}

createRoot(document.getElementById("root")).render(<App />);
