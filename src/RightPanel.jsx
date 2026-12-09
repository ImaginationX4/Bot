import React, { useEffect, useRef, useState } from "react";
import { uploadRoomFiles } from "./api";
import { Icon } from "./icons";

const statusLabels = { PENDING: "排队中", RUNNING: "执行中", DONE: "已完成", FAILED: "失败" };
const failureLabels = { timeout: "超时", error: "错误", restart: "重启中断" };

function TaskCard({ task }) {
  const [expanded, setExpanded] = useState(false);
  const failure = failureLabels[task.failure_kind] ?? task.failure_kind;
  return <article className="task-card"><header><code>#{task.id}</code>
    <span className="task-status"><i className={"dot " + task.status} />{statusLabels[task.status] ?? task.status}{failure && " (" + failure + ")"}</span></header>
    <div className="assignment">{task.assigner ?? "—"} <Icon name="next" /> {task.assignee}</div>
    <p>{task.goal}</p>{task.result && <details onToggle={e => setExpanded(e.currentTarget.open)}>
      <summary><Icon name="chevron" />{expanded ? "收起结果" : "查看结果"}</summary><pre>{task.result}</pre></details>}
  </article>;
}

function fileSize(size) {
  if (size < 1024) return size + " B";
  if (size < 1048576) return (size / 1024).toFixed(1) + " KB";
  return (size / 1048576).toFixed(1) + " MB";
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    const previous = document.activeElement;
    const field = document.createElement("textarea");
    field.value = text;
    field.readOnly = true;
    field.style.position = "fixed";
    field.style.opacity = "0";
    document.body.append(field);
    try {
      field.select();
      if (!document.execCommand("copy")) throw new Error("无法复制路径。");
    } finally {
      field.remove();
      previous?.focus();
    }
  }
}

function CopyPath({ path }) {
  const [label, setLabel] = useState("复制路径");
  const timer = useRef();
  useEffect(() => () => clearTimeout(timer.current), []);
  async function copy(event) {
    event.stopPropagation();
    try {
      await copyText(path);
      setLabel("已复制");
    } catch {
      setLabel("复制失败");
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setLabel("复制路径"), 1500);
  }
  return <button className="file-action" type="button" onClick={copy}>{label}</button>;
}

function FileTree({ roomId, files }) {
  const groups = new Map();
  for (const file of files) {
    if (!groups.has(file.project)) groups.set(file.project, []);
    groups.get(file.project).push(file);
  }
  return Array.from(groups, ([project, entries]) => <details className="project" key={project} open>
    <summary><Icon name="chevron" /><Icon name="folder" /><span>{project}{entries[0].path !== project && "/"}</span></summary>
    {entries.map(({ path, size }) => <div className="file-row" key={path}>
      <a title={path} target="_blank" rel="noopener noreferrer"
        href={"/workspace/" + encodeURIComponent(roomId) + "/" + path.split("/").map(encodeURIComponent).join("/")}>
        <Icon name="file" /><span>{path.startsWith(project + "/") ? path.slice(project.length + 1) : path}</span>
        <small>{fileSize(size)}</small><Icon name="external" /></a>
      <CopyPath path={path} />
    </div>)}
  </details>);
}

export default function RightPanel({ open, roomId, tasks, files, workspaceDir, isCustomWorkspace, workspaceAvailable = true, onUpload }) {
  const [tab, setTab] = useState("任务");
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const picker = useRef(null);
  const isTasks = tab === "任务";
  async function upload(event) {
    const input = event.currentTarget;
    if (!input.files.length) return;
    setUploading(true);
    setUploadError("");
    try {
      await uploadRoomFiles(roomId, input.files);
      await onUpload();
    } catch (err) {
      setUploadError(err.message);
    } finally {
      input.value = "";
      setUploading(false);
    }
  }
  return <aside id="inspector" aria-label="工作区" hidden={!open}>
    <nav className="tabs" aria-label="工作区视图">{[["任务", tasks.length], ["文件", files.length]].map(([name, count]) =>
      <button key={name} aria-pressed={tab === name} onClick={() => setTab(name)}>{name} <span>({count})</span></button>)}</nav>
    {!isTasks && <div className="file-toolbar">
      <div className="workspace-source"><span>{isCustomWorkspace ? "本地项目" : "隔离工作区"}</span>
        {isCustomWorkspace && <code title={workspaceDir}>{workspaceDir}</code>}
      </div>
      {isCustomWorkspace && !workspaceAvailable && <p className="workspace-missing error" role="status">绑定目录不存在或已移动</p>}
      <input type="file" ref={picker} multiple hidden onChange={upload} />
      <button className="file-action" type="button" disabled={uploading || !workspaceAvailable} onClick={() => picker.current.click()}>
        {uploading ? "上传中..." : "上传文件"}
      </button>
      {uploadError && <p className="error" role="alert">{uploadError}</p>}
    </div>}
    {(isTasks || workspaceAvailable) && <div className="panel-body" key={tab}>{(isTasks ? tasks : files).length === 0
      ? <div className="empty-panel"><Icon name={isTasks ? "tasks" : "folder"} /><p>{isTasks ? "暂无任务" : "工作区暂无文件"}</p></div>
      : isTasks ? tasks.map(task => <TaskCard key={task.id} task={task} />) : <FileTree roomId={roomId} files={files} />}</div>}
  </aside>;
}
