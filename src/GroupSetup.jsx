import React, { useEffect, useRef, useState } from "react";
import { createRoom } from "./api";
import { Icon, Logo, ThemeToggle } from "./icons";

export default function GroupSetup({ current, onCancel, onCreated }) {
  const [rows, setRows] = useState([{ id: 0 }, { id: 1 }, { id: 2 }]);
  const nextId = useRef(3);
  const mounted = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const people = rows.map(({ id }) => ({ name: data.get("name-" + id).trim(), role: data.get("role-" + id).trim() }));
    if (people.some(p => !p.name || !p.role)) { setError("请填写每位成员的名称和职责。"); return; }
    setBusy(true);
    setError("");
    try {
      const room = await createRoom(data.get("title").trim(), people, data.get("work_dir"));
      if (mounted.current) onCreated(room);
    }
    catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }
  return <main className="setup"><ThemeToggle /><section className="setup-card" aria-labelledby="brand">
    {current && <button className="cancel-room" onClick={onCancel}>取消</button>}
    <div className="setup-title"><Logo /><h1 id="brand">OpenBot</h1><p>多智能体协作工作台</p></div>
    <form noValidate onSubmit={submit}><fieldset disabled={busy}>
      <label className="group-title">群聊名称<input name="title" placeholder="留空自动生成" /></label>
      <div className="group-title">
        <label htmlFor="work-dir">项目目录（选填）</label>
        <input id="work-dir" name="work_dir" aria-describedby="work-dir-help" spellCheck={false} autoComplete="off"
          placeholder="留空使用默认隔离工作区，或粘贴本机项目绝对路径（如 D:\projects\my-app）" />
        <small id="work-dir-help">绑定后 Agent 将直接在该目录内协作读写，建群后不可更改</small>
      </div>
      <div className="roster-heading">群成员 <span className="count">{rows.length} / 5</span></div>
      {current && <button className="reuse-members" type="button" onClick={() =>
        setRows(current.people.map(p => ({ ...p, id: nextId.current++ })))}>复用当前群成员</button>}
      <div className="member-row labels" aria-hidden="true"><span>名称</span><span>职责</span></div>
      {rows.map(({ id, name, role }, i) => <div className="member-row" key={id}>
        <label className="name-field"><input aria-label={"成员 " + (i + 1) + " 的名称"} name={"name-" + id}
          placeholder="成员名称" defaultValue={name} required />{!i && <small>群主</small>}</label>
        <input aria-label={"成员 " + (i + 1) + " 的职责"} name={"role-" + id} placeholder="角色与职责" defaultValue={role} required />
        <button type="button" className="icon-btn" aria-label={"移除成员 " + (i + 1)} title="移除成员" disabled={rows.length === 2}
          onClick={() => setRows(rows.filter(row => row.id !== id))}><Icon name="close" /></button>
      </div>)}
      <button className="add-member" type="button" disabled={rows.length >= 5}
        onClick={() => setRows([...rows, { id: nextId.current++ }])}><Icon name="add" /> 添加成员</button>
    </fieldset>
    <button className="create" disabled={busy}>{busy ? "正在创建..." : "创建群聊"}<Icon name="next" /></button>
    {error && <p className="error" role="alert">{error}</p>}</form>
  </section></main>;
}
