import React, { memo, useLayoutEffect, useRef } from "react";
import { Formatted, memberPattern } from "./format";
import { Icon } from "./icons";

const events = {
  TaskDispatch: ["next", "派发任务"], TaskWake: ["wake", "任务唤醒"],
  TaskResult: ["done", "任务结果"], TaskRejected: ["stop", "派单拦截"], Stopped: ["stop", "已中止"],
};

const Message = memo(function Message({ name, kind, body, role, names }) {
  if (name === "You") return <article className="user-msg" aria-label="我"><Formatted text={body} names={names} /></article>;
  if (kind === "Tool") {
    const [title, ...output] = body.split("\n");
    return <details className="tool"><summary><Icon name="tool" /><span>工具调用 · {title}</span><Icon name="chevron" /></summary>
      <pre>{output.join("\n") || title}</pre></details>;
  }
  if (Object.hasOwn(events, kind)) {
    const [icon, label] = events[kind];
    return <article className={"event " + kind}><Icon name={icon} /><div><strong>{label}</strong><div>{body}</div></div></article>;
  }
  return <article className="agent-msg"><div className="speaker"><span className="avatar">{Array.from(name)[0]}</span>
    <strong>{name}</strong><span>{role}</span></div><Formatted text={body} names={names} /></article>;
});

function goalSummary(goal) {
  const chars = Array.from(goal);
  return chars.length > 40 ? chars.slice(0, 39).join("") + "…" : goal;
}

export function ChatStream({ messages, people, active, speaker, tasks }) {
  const view = useRef(null);
  const following = useRef(true);
  const running = tasks.filter(t => t.status === "RUNNING");
  const runningIds = running.map(t => t.id).join(",");
  const hasActivity = Boolean(active || running.length);
  useLayoutEffect(() => {
    if (following.current) view.current.scrollTop = view.current.scrollHeight;
  }, [messages.length, active, runningIds]);
  const names = memberPattern(people);
  return <section className="stream" aria-label="群聊记录" ref={view} onScroll={({ currentTarget: el }) => {
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  }}>
    {messages.length || hasActivity ? <div className="messages" role="log">{messages.map(m =>
      <Message key={m.id} {...m} names={names} role={people.find(p => p.name === m.name)?.role} />)}
      {hasActivity && <div className="live-activity">
        {active && <div className="live-row"><i className="dot RUNNING" /><span>{speaker ? speaker + " 正在思考..." : active + "..."}</span></div>}
        {running.map(task => <div className="live-row" key={task.id}><i className="dot RUNNING" />
          <span>{task.assignee} 正在执行任务 #{task.id}...</span><small>{goalSummary(task.goal)}</small></div>)}
      </div>}</div>
      : <div className="empty-chat"><Icon name="chat" /><h1>开始群聊</h1><p>给大家发条消息，也可以 @成员名 指定发言。</p></div>}
  </section>;
}

export function Composer({ input, draft, setDraft, thinking, sending, send, error }) {
  return <div className="composer-wrap"><form className="composer" onSubmit={event => { event.preventDefault(); send(); }}>
    <textarea ref={input} rows="2" aria-label="群聊消息" placeholder={thinking ? "成员正在回复中..." : "输入消息，或使用 @成员名 指定发言（Enter 发送，Shift+Enter 换行）"}
      value={draft} onChange={e => setDraft(e.target.value)} onKeyDown={e => {
        if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229) {
          e.preventDefault();
          if (!e.repeat) e.currentTarget.form.requestSubmit();
        }
      }} />
    <div className="composer-foot"><span><kbd>Enter</kbd> 发送 · <kbd>Shift+Enter</kbd> 换行</span>
      <button className="send" aria-label="发送消息" title="发送消息" disabled={thinking || sending}><Icon name="up" /></button></div>
  </form>{error && <div className="error" role="alert">{error}</div>}</div>;
}
