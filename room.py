import json
import logging
import os
import queue
import re
import shutil
import sqlite3
import subprocess
from collections import deque
from io import TextIOWrapper
from itertools import islice
from pathlib import Path
from threading import RLock, Thread, Timer

MAX_TURNS = 5
MAX_WAKE_DEPTH = 3
WORKSPACE_FILE_LIMIT = 500
TASK_BLOCK = re.compile(r"```task(?=\s)((?:(?!```).)*)```(?!\w)", re.DOTALL)


class TaskTimeout(RuntimeError):
    pass


class DisallowedTaskPath(ValueError):
    pass


def find_disallowed_path(goal: str) -> str | None:
    # URL paths and query strings can contain the same segments as local paths.
    local_text = re.sub(r"""https?://[^\s<>"'\x60\\，。；、“”‘’（）]+""", " ", goal, flags=re.IGNORECASE)
    for token in re.findall(r"""[^\s<>"'\x60()[\]{},;=，。；、：“”‘’（）]+""", local_text):
        windows = re.search(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]|^\\\\[^\\/]+[\\/][^\\/]+", token)
        if windows:
            return token[windows.start():]
        if ".." in token.replace("\\", "/").split("/") or token.startswith(
                ("~/", "~\\", "/Users/", "/home/", "/etc/", "/tmp/", "/var/")):
            return token
    return None


def validate_workspace_path(raw_path: str, forbidden_roots: list[Path] | None = None) -> Path:
    cleaned = raw_path.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        cleaned = cleaned[1:-1]
    path = Path(cleaned)
    if os.name == "nt" and str(path).startswith(("\\\\?\\", "\\\\.\\")):
        # Compare extended drive and UNC paths in the same namespace as the data root.
        native = str(path)[4:]
        path = Path("\\\\" + native[4:] if native[:4].upper() == "UNC\\" else native)
    if not path.is_absolute():
        raise ValueError("请输入本机项目目录的绝对路径。")
    try:
        if not path.exists():
            raise ValueError("项目目录不存在，请检查路径。")
        if not path.is_dir():
            raise ValueError("项目路径必须是文件夹。")
        resolved = path.resolve(strict=True)
        if resolved == resolved.parent or resolved == Path.home().resolve():
            raise ValueError("不能将文件系统根目录或用户主目录绑定为项目目录。")
        if os.name == "nt":
            system_dirs = [Path(resolved.anchor) / name for name in
                           ("Windows", "Program Files", "Program Files (x86)", "ProgramData")]
            for key in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
                if os.environ.get(key):
                    system_dirs.append(Path(os.environ[key]))
        else:
            system_dirs = [Path(p) for p in ("/etc", "/usr", "/bin", "/sbin", "/var", "/System")]
        if any(resolved.is_relative_to(p.resolve()) for p in system_dirs):
            raise ValueError("不能绑定系统目录或其子目录。")
        for root in forbidden_roots or ():
            root = root.resolve()
            if resolved.is_relative_to(root) or root.is_relative_to(resolved):
                raise ValueError("不能绑定群聊数据目录、其子目录或其上级目录。")
    except (OSError, RuntimeError) as exc:
        raise ValueError("无法访问项目目录，请检查路径和权限。") from exc
    return resolved


def workspace_available(path: Path) -> bool:
    # A link substituted at a previously bound location must not redirect the room.
    try:
        return path.is_dir() and path.resolve(strict=True) == path
    except (OSError, RuntimeError):
        return False


def private(name: str) -> bool:
    return name.startswith(".") or name.casefold() == "opencode.jsonl"


def walk_workspace(root: Path):
    for folder, dirs, names in os.walk(root):
        folder = Path(folder)
        dirs[:] = sorted(d for d in dirs if not private(d)
                         and d.casefold() not in {"node_modules", "venv", "__pycache__", "dist", "build", "target"}
                         and not (folder / d).is_symlink() and not (folder / d).is_junction())
        yield folder, dirs, sorted(n for n in names if not private(n))


def list_workspace_projects(work_root: Path) -> list[str]:
    for folder, dirs, names in walk_workspace(work_root):
        files = (n for n in names if not (folder / n).is_symlink() and (folder / n).is_file())
        return sorted([d + "/" for d in dirs] + list(islice(files, WORKSPACE_FILE_LIMIT)))
    return []


def parse_tasks(text: str, member_names: list[str]) -> list[dict]:
    names = {name.casefold(): name for name in member_names}
    tasks = []
    for block in TASK_BLOCK.finditer(text):
        try:
            item = json.loads(block[1])
        except (ValueError, RecursionError):
            continue
        if not isinstance(item, dict):
            continue
        assignee, goal = item.get("assignee"), item.get("goal")
        if not isinstance(assignee, str) or not isinstance(goal, str):
            continue
        name = names.get(assignee.strip().casefold())
        if name and goal.strip() and not re.search(r"[\ud800-\udfff]", goal):
            tasks.append({"assignee": name, "goal": goal.strip()})
    return tasks


def parse_mention(text: str, member_names: list[str]) -> str | None:
    names = {name.casefold(): name for name in member_names if name}
    if not names or "@" not in text:
        return None
    alternatives = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    match = re.search(r"@(" + alternatives + r")(?!\w)", text.casefold())
    return names[match[1]] if match else None


def run_turn(folder, agent, prompt, show_tool, log_dir: Path | None = None):
    command = shutil.which("opencode")
    if not command:
        raise RuntimeError("Install OpenCode and add it to PATH.")
    native = Path(command).parent / "node_modules/opencode-ai/bin/opencode.exe"
    args = [str(native) if native.is_file() else command, "run", "--format", "json", "--agent", agent,
            "--model", "deepseek/deepseek-v4-pro"]
    tmp_dir = Path(folder) / ".tmp"
    if tmp_dir.is_symlink() or tmp_dir.is_junction():
        raise ValueError("工作区的 .tmp 目录不能是链接。")
    tmp_dir.mkdir(exist_ok=True)
    tmp_path = str(tmp_dir.resolve())
    env = os.environ.copy()
    env.update(TEMP=tmp_path, TMP=tmp_path, TMPDIR=tmp_path)
    log_path = (log_dir if log_dir is not None else Path(folder)) / "opencode.jsonl"
    recent_lines = deque(maxlen=5)
    last_tool = ""
    timed_out = False
    with (log_path.open("a", encoding="utf-8", newline="") as log,
          subprocess.Popen(args, cwd=folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process):
        if isinstance(process.stdout, TextIOWrapper):
            process.stdout.reconfigure(newline="")  # Preserve CLI line endings in the log.

        def on_timeout():
            nonlocal timed_out
            timed_out = True
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                except OSError:
                    pass  # Still kill the direct child if taskkill is unavailable.
            process.kill()

        timer = Timer(600, on_timeout)
        timer.start()
        replies, failure, diagnostic, finish = [], "", "", ""
        try:
            try:
                with process.stdin:
                    process.stdin.write(prompt)
            except BrokenPipeError:
                pass  # The child can exit before reading its prompt. Drain its diagnostics.
            for line in process.stdout:
                log.write(line)
                log.flush()
                raw = line.rstrip("\r\n")
                if raw.strip():
                    recent_lines.append(raw[:400])
                try:
                    event = json.loads(line)
                except ValueError:
                    diagnostic = line.strip() or diagnostic
                    continue
                if not isinstance(event, dict):
                    continue
                part = event.get("part", {})
                kind = event.get("type")
                if kind == "text":
                    replies.append(part["text"])
                elif kind == "tool_use":
                    state = part["state"]
                    title = state.get("title") or part["tool"]
                    last_tool = f"{part['tool']} ({state.get('status', '')}) · {title}"
                    detail = state.get("error") or state.get("output") or ""
                    show_tool(f"{part['tool']} · {state.get('status', '')} · {title}\n{str(detail)[:1500]}")
                elif kind == "step_finish":
                    finish = part.get("reason")
                elif kind == "error":
                    error = event.get("error") or {}
                    failure = error.get("data", {}).get("message") or error.get("name") or "OpenCode failed."
            code = process.wait()
        finally:
            timer.cancel()
            timer.join()
            if process.poll() is None:
                process.kill()
    reply = "\n\n".join(replies).strip()
    if timed_out or failure or code or finish != "stop" or not reply:
        reason = failure or diagnostic or f"OpenCode stopped before it finished (exit {code}, reason {finish})."
        details = ["OpenCode timed out after 600s" if timed_out else reason]
        if last_tool:
            details.append(f"Last tool: {last_tool}")
        if recent_lines:
            details.extend(["Last raw events:", *recent_lines])
        details.append(f"Full log: {log_path}")
        error_type = TaskTimeout if timed_out else RuntimeError
        raise error_type("\n".join(details))
    return reply


def saved_work_dir(db) -> Path | None:
    if db.execute("PRAGMA table_info(room_meta)").fetchone():
        row = db.execute("SELECT value FROM room_meta WHERE key='work_dir'").fetchone()
        if row:
            return Path(row[0])
    return None


class Room:
    def __init__(self, folder, work_dir: str | Path | None = None):
        self.folder = Path(folder).resolve()
        requested = (validate_workspace_path(str(work_dir), [self.folder])
                     if work_dir is not None and str(work_dir).strip() else None)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.active = ""
        self._pending_wakes = deque()
        self.db = sqlite3.connect(self.folder / "group.db", check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("CREATE TABLE IF NOT EXISTS people (name TEXT, role TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS messages (name TEXT, kind TEXT, body TEXT)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, assignee TEXT NOT NULL, goal TEXT NOT NULL,
            status TEXT NOT NULL, result TEXT DEFAULT '', work_dir TEXT NOT NULL)""")
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("CREATE TABLE IF NOT EXISTS room_meta (key TEXT PRIMARY KEY, value TEXT)")
                saved = saved_work_dir(self.db)
                if requested is not None and requested != saved:
                    if saved is not None or self.db.execute("SELECT 1 FROM people LIMIT 1").fetchone():
                        raise ValueError("建群后不可更改项目目录。")
                    self.db.execute("INSERT INTO room_meta VALUES ('work_dir', ?)", (str(requested),))
                    saved = requested
                self.custom_work_dir = saved is not None
                self.work = saved if saved is not None else self.folder / "work"
                if not self.custom_work_dir:
                    self.work.mkdir(exist_ok=True)
        except Exception:
            self.db.close()
            raise
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(tasks)")}
            for name, definition in (("assigner", "TEXT"), ("depth", "INTEGER NOT NULL DEFAULT 0"),
                                     ("parent_id", "INTEGER"), ("failure_kind", "TEXT")):
                if name not in columns:
                    self.db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
            self.db.execute("""UPDATE tasks SET status='FAILED', result='App restarted before task finished.', failure_kind='restart'
                               WHERE status IN ('PENDING', 'RUNNING')""")
        # TaskWake starts a conversation. Worker notifications do not change its restart status.
        last = self.db.execute("""SELECT kind FROM messages WHERE kind NOT IN ('TaskDispatch', 'TaskRejected', 'TaskResult', 'Tool')
                                  ORDER BY rowid DESC LIMIT 1""").fetchone()
        if last and last[0] not in ("Final result", "Chat reply", "Stopped"):
            self.post("Group", "Stopped", "The app closed before the conversation finished.")
        self._task_queue = queue.Queue()
        self._worker_thread = Thread(target=self._task_worker, daemon=True, name="task-worker")
        self._worker_thread.start()

    def require_workspace(self) -> Path:
        if not workspace_available(self.work):
            raise ValueError("绑定目录不存在或已移动" if self.custom_work_dir else "隔离工作区不可用。")
        return self.work

    def snapshot(self):
        with self.lock:
            people = self.db.execute("SELECT name, role FROM people ORDER BY rowid").fetchall()
            messages = self.db.execute("SELECT name, kind, body FROM messages ORDER BY rowid").fetchall()
            cursor = self.db.cursor()
            cursor.row_factory = sqlite3.Row
            tasks = cursor.execute("SELECT * FROM tasks ORDER BY id DESC").fetchall()
            return people, messages, self.active, tasks

    def create(self, people):
        people = [(name.strip(), role.strip()) for name, role in people]
        if not 2 <= len(people) <= 5 or not all(name and role for name, role in people):
            raise ValueError("Enter a name and role for each of 2 to 5 members.")
        if len({name.casefold() for name, _ in people}) != len(people):
            raise ValueError("Give each person a different name.")
        with self.lock, self.db:
            if self.db.execute("SELECT 1 FROM people").fetchone():
                raise ValueError("A group already exists. Reload the page to open it.")
            self.db.executemany("INSERT INTO people VALUES (?, ?)", people)

    def post(self, name, kind, body):
        with self.lock, self.db:
            self.db.execute("INSERT INTO messages VALUES (?, ?, ?)", (name, kind, body))

    def start(self, task):
        with self.lock:
            people = self.db.execute("SELECT name, role FROM people ORDER BY rowid").fetchall()
            if self.active or not people or not task.strip():
                raise ValueError("Create a group, then send a message when the conversation is idle.")
            self.require_workspace()
            speaker = parse_mention(task, [name for name, _ in people]) or people[0][0]
            self.post("You", "Chat", task.strip())
            self.active = f"{speaker} · Chat"
            try:
                Thread(target=self.run, args=(people, speaker), daemon=True).start()
            except RuntimeError as exc:
                self.active = ""
                self.post("Group", "Stopped", str(exc))
                raise

    def run(self, people, speaker, wake=None):
        roles = dict(people)
        names = list(roles)
        depth = wake["depth"] + 1 if wake is not None else 0
        parent_id = wake["id"] if wake is not None else None
        try:
            for turn in range(1, MAX_TURNS + 1):
                with self.lock:
                    self.active = f"{speaker} · Chat"
                    recent = self.db.execute("""SELECT name, kind, body FROM messages WHERE kind != 'Tool'
                                               ORDER BY rowid DESC LIMIT 20""").fetchall()
                    tasks = self.db.execute("SELECT id, assignee, status, goal FROM tasks ORDER BY id DESC LIMIT 10").fetchall()
                board = "\n".join(f"[Task #{i} | {name} | {status}] {goal}" for i, name, status, goal in tasks)
                workspace = ", ".join(list_workspace_projects(self.require_workspace())) or "(empty)"
                layout = ("The current directory is the bound project. Use paths relative to its root.\n"
                          if self.custom_work_dir else
                          "All tasks share one workspace root. Put each distinct project in its own subfolder "
                          "using relative paths (e.g., grokbot-site/index.html).\n")
                follow_up = ""
                if wake is not None and turn == 1:
                    follow_up = (f"Task #{parent_id} that you assigned to {wake['assignee']} has finished with status {wake['status']}.\n"
                                 f"Goal: {wake['goal']}\nResult: {wake['result']}\n"
                                 "You assigned this task, so you own the follow-up. If the work meets the goal, summarize it "
                                 "for the user and do not @ anyone. If it needs changes, assign a rework task. If a teammate "
                                 "should check it, @ them.\n"
                                 "Check the current task board first: do not duplicate tasks that are already PENDING or RUNNING; "
                                 "if sibling tasks are still in progress, briefly acknowledge this result and do not @ anyone "
                                 "unless immediate action is needed.\n")
                    if wake["failure_kind"] == "timeout":
                        follow_up += ("The task ran out of time. It is probably too large or too vague. Consider splitting "
                                      "it into smaller tasks or making the goal more specific.\n")
                prompt = (f"You are {speaker}. Your role is {roles[speaker]}.\n"
                          f"Group members and roles: {json.dumps(roles, ensure_ascii=False)}\n"
                          f"Workspace directories/files: {workspace}\n{layout}"
                          "NEVER put absolute paths (like C:\\... or Desktop), .., or ~ in any task goal.\n"
                          f"Recent tasks:\n{board}\n{follow_up}"
                          'To assign hands-on work, append a task block at the end of your reply:\n'
                          '```task\n{"assignee": "member name", "goal": "specific goal"}\n```\n'
                          "Write one chat reply. Only discuss; do not use tools or perform tasks. "
                          "To invite a teammate to speak next, write @ followed by their exact name. "
                          "Mention at most one teammate. If the question is answered or you need a "
                          "response from the user, do not @ anyone.\n"
                          + json.dumps(recent[::-1], ensure_ascii=False))
                reply = run_turn(self.work, "plan", prompt, lambda detail: self.post(speaker, "Tool", detail),
                                 log_dir=self.folder)
                next_speaker = parse_mention(TASK_BLOCK.sub("", reply), names)
                handoff = next_speaker and next_speaker != speaker and turn < MAX_TURNS
                self.post(speaker, "Handoff" if handoff else "Chat reply", reply)
                for task in parse_tasks(reply, names):
                    try:
                        self.dispatch_task(task["assignee"], task["goal"], assigner=speaker, depth=depth, parent_id=parent_id)
                    except DisallowedTaskPath:
                        continue  # The rejection is already in chat. Process the remaining task blocks.
                if not handoff:
                    break
                speaker = next_speaker
        except Exception as exc:
            self.post(speaker, "Stopped", str(exc))
        finally:
            with self.lock:
                thread = self._reserve_next_wake_locked()
            self._launch_wake(thread)

    def dispatch_task(self, assignee, goal, assigner=None, depth=0, parent_id=None):
        blocked = find_disallowed_path(goal)
        if blocked is not None:
            reason = (f"Task for {assignee} blocked: the goal contains a path outside the workspace ({blocked}). "
                      "Use a workspace-relative path, e.g., project-name/index.html.")
            self.post("Group", "TaskRejected", reason)
            raise DisallowedTaskPath(reason)
        with self.lock:
            with self.db:
                task_id = self.db.execute("""INSERT INTO tasks(assignee, goal, status, work_dir, assigner, depth, parent_id)
                                             VALUES (?, ?, 'PENDING', ?, ?, ?, ?)""",
                                          (assignee, goal, str(self.work), assigner, depth, parent_id)).lastrowid
                self.db.execute("INSERT INTO messages VALUES ('Group', 'TaskDispatch', ?)",
                                (f"Dispatched Task #{task_id} to {assignee}",))
            self._task_queue.put(task_id)
        return task_id

    def _task_worker(self):
        while True:
            task_id = self._task_queue.get()
            try:
                self.run_task(task_id)
            except Exception as exc:
                try:
                    self._finish_task(task_id, "FAILED", str(exc))
                except Exception:
                    logging.exception("Could not record failure for task %s", task_id)
            finally:
                self._task_queue.task_done()

    def wait_for_tasks(self):
        self._task_queue.join()

    def run_task(self, task_id):
        try:
            with self.lock, self.db:
                claimed = self.db.execute("UPDATE tasks SET status='RUNNING' WHERE id=? AND status='PENDING'", (task_id,))
                if claimed.rowcount != 1:
                    return
                name, role, goal = self.db.execute("""SELECT assignee, role, goal
                    FROM tasks JOIN people ON people.name=tasks.assignee WHERE tasks.id=?""", (task_id,)).fetchone()
            prompt = json.dumps({"name": name, "role": role, "goal": goal}, ensure_ascii=False)
            prompt += ("\nYou are running unattended inside an isolated workspace. "
                       "Never read or write any path outside the current working directory. "
                       "Put all temporary files and self-check artifacts inside the current directory.\n")
            prompt += ("Work directly in the bound project using workspace-relative paths."
                       if self.custom_work_dir else
                       "The current directory is the shared workspace root. Work in the project subfolder "
                       "using the relative paths specified in the goal.")
            result = run_turn(self.require_workspace(), "build", prompt,
                              lambda detail: self.post(name, "Tool", f"[Task #{task_id}] {detail}"), log_dir=self.folder)
        except TaskTimeout as exc:
            self._finish_task(task_id, "FAILED", str(exc), failure_kind="timeout")
        except Exception as exc:
            self._finish_task(task_id, "FAILED", str(exc))
        else:
            self._finish_task(task_id, "DONE", result)

    def _finish_task(self, task_id, status, result, failure_kind=None):
        if status == "FAILED" and failure_kind is None:
            failure_kind = "error"
        with self.lock:
            with self.db:
                updated = self.db.execute("""UPDATE tasks SET status=?, result=?, failure_kind=?
                    WHERE id=? AND status IN ('PENDING', 'RUNNING')""", (status, result, failure_kind, task_id))
                if not updated.rowcount:
                    return
                cursor = self.db.cursor()
                cursor.row_factory = sqlite3.Row
                task = cursor.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
                body = f"[Task #{task_id} | {status}] {result}"
                wake = task["assigner"] is not None
                if wake and failure_kind == "error":
                    wake = False
                    body += "\n(No automatic follow-up: this failure needs the user.)"
                elif wake and task["depth"] >= MAX_WAKE_DEPTH:
                    wake = False
                    body += "\n(Automatic follow-up limit reached; waiting for the user.)"
                self.db.execute("INSERT INTO messages VALUES ('Group', 'TaskResult', ?)",
                                (body,))
            if not wake:
                return
            self._pending_wakes.append(task)
            if self.active:
                return
            thread = self._reserve_next_wake_locked()
        self._launch_wake(thread)

    def _reserve_next_wake_locked(self):
        while self._pending_wakes:
            task = self._pending_wakes.popleft()
            speaker = task["assigner"]
            people = self.db.execute("SELECT name, role FROM people ORDER BY rowid").fetchall()
            if speaker not in dict(people):
                continue
            self.post("Group", "TaskWake", f"Waking {speaker} for Task #{task['id']}")
            self.active = f"{speaker} · Chat"
            return Thread(target=self.run, args=(people, speaker, task), daemon=True)
        self.active = ""
        return None

    def _launch_wake(self, thread):
        while thread is not None:
            try:
                thread.start()
                return
            except RuntimeError as exc:
                with self.lock:
                    self.post("Group", "Stopped", str(exc))
                    thread = self._reserve_next_wake_locked()
