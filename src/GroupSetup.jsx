import React, { useRef, useState } from "react";
import { createGroup } from "./api";
import { Icon, Logo, ThemeToggle } from "./icons";

export default function GroupSetup({ onCreated }) {
  const [rows, setRows] = useState([0, 1, 2]);
  const nextId = useRef(3);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const people = rows.map(id => ({ name: data.get("name-" + id).trim(), role: data.get("role-" + id).trim() }));
    if (people.some(p => !p.name || !p.role)) { setError("请填写每位成员的名称和职责。"); return; }
    setBusy(true);
    setError("");
    try { onCreated(await createGroup(people)); }
    catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }
  return <main className="setup"><ThemeToggle /><section className="setup-card" aria-labelledby="brand">
    <div className="setup-title"><Logo /><h1 id="brand">OpenBot</h1><p>多智能体协作工作台</p></div>
    <form noValidate onSubmit={submit}><fieldset disabled={busy}>
      <legend>群成员 <span className="count">{rows.length} / 5</span></legend>
      <div className="member-row labels" aria-hidden="true"><span>名称</span><span>职责</span></div>
      {rows.map((id, i) => <div className="member-row" key={id}>
        <label className="name-field"><input aria-label={"成员 " + (i + 1) + " 的名称"} name={"name-" + id}
          placeholder="成员名称" required />{!i && <small>群主</small>}</label>
        <input aria-label={"成员 " + (i + 1) + " 的职责"} name={"role-" + id} placeholder="角色与职责" required />
        <button type="button" className="icon-btn" aria-label={"移除成员 " + (i + 1)} title="移除成员" disabled={rows.length === 2}
          onClick={() => setRows(rows.filter(row => row !== id))}><Icon name="close" /></button>
      </div>)}
      <button className="add-member" type="button" disabled={rows.length === 5}
        onClick={() => setRows([...rows, nextId.current++])}><Icon name="add" /> 添加成员</button>
    </fieldset>
    <button className="create" disabled={busy}>{busy ? "正在创建..." : "创建群聊"}<Icon name="next" /></button>
    {error && <p className="error" role="alert">{error}</p>}</form>
  </section></main>;
}
