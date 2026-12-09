import json
import os
import re
import shutil
import sqlite3
import stat
import time
from concurrent.futures import Future
from contextlib import closing
from operator import itemgetter
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from room import (WORKSPACE_FILE_LIMIT, Room, private, saved_work_dir, validate_workspace_path,
                  walk_workspace, workspace_available)

ROOT = Path(__file__).resolve().parent
TASK_FIELDS = ("id", "assignee", "assigner", "goal", "status", "result", "depth", "parent_id", "failure_kind")


class Person(BaseModel):
    name: str
    role: str


class Group(BaseModel):
    title: str = ""
    people: list[Person]
    work_dir: str | None = None


class Chat(BaseModel):
    text: str


class _NewRoom(Room):
    """Only start consuming tasks after the new room is registered on disk."""
    def __init__(self, folder, work_dir=None):
        self.registered = Future()
        super().__init__(folder, work_dir)

    def _task_worker(self):
        if self.registered.result():
            super()._task_worker()


class RoomManager:
    def __init__(self, data_dir: Path):
        self.root = data_dir.resolve()
        self.index = self.root / "rooms.json"
        self.lock = RLock()
        self._rooms: dict[str, Room] = {}
        self._entries = {}
        if self.index.is_file():
            self._entries = {e["id"]: e for e in json.loads(self.index.read_text(encoding="utf-8"))}
            return
        legacy = self.root / "group.db"
        if legacy.is_file():
            with closing(sqlite3.connect(legacy.as_uri() + "?mode=ro", uri=True)) as db:
                if not {"name", "role"} <= {row[1] for row in db.execute("PRAGMA table_info(people)")}:
                    return
                people = db.execute("SELECT name, role FROM people ORDER BY rowid").fetchall()
                work_dir = saved_work_dir(db)
            if len(people) >= 2:
                self._register("default", "默认群聊", ".", people, work_dir)

    def _register(self, room_id, title, rel_dir, people, work_dir=None):
        entry = dict(id=room_id, title=title, rel_dir=rel_dir, created_at=time.time(),
                     people=[dict(name=n, role=r) for n, r in people])
        if work_dir is not None:
            # The immutable binding also belongs in the index for cold room listings.
            entry["work_dir"] = str(work_dir)
        tmp = self.index.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps([*self._entries.values(), entry], ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.index)
        finally:
            tmp.unlink(missing_ok=True)
        self._entries[room_id] = entry

    def list_rooms(self):
        with self.lock:
            result = []
            for entry in sorted(self._entries.values(), key=itemgetter("created_at"), reverse=True):
                item = {k: entry[k] for k in ("id", "title", "people", "created_at")}
                active, running = "", 0
                room = self._rooms.get(entry["id"])
                if room is not None:
                    with room.lock:
                        active = room.active
                        running = room.db.execute("SELECT count(*) FROM tasks WHERE status='RUNNING'").fetchone()[0]
                    info = workspace_info(room.work, room.custom_work_dir)
                else:
                    saved = entry.get("work_dir")
                    work = Path(saved) if saved else self.root / entry["rel_dir"] / "work"
                    info = workspace_info(work, bool(saved))
                result.append(dict(item, active=active, running_tasks=running, **info))
            return result

    def get_room(self, room_id):
        with self.lock:
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", room_id):
                raise KeyError(room_id)
            entry = self._entries[room_id]
            expected = "." if room_id == "default" else "rooms/" + room_id
            folder = self.root / expected
            if entry["rel_dir"] != expected or folder.resolve() != folder:
                raise KeyError(room_id)
            if any(p.resolve() != p for p in (folder / "work", folder / "group.db")):
                raise KeyError(room_id)
            if room_id not in self._rooms:
                if not (folder / "group.db").is_file():
                    raise KeyError(room_id)
                self._rooms[room_id] = Room(folder)
            return self._rooms[room_id]

    def title(self, room_id):
        with self.lock:
            return self._entries[room_id]["title"]

    def create_room(self, people, title="", work_dir: str | None = None):
        workspace = validate_workspace_path(work_dir, [self.root]) if work_dir and work_dir.strip() else None
        with self.lock:
            parent = self.root / "rooms"
            if parent.resolve() != parent:
                raise ValueError("群聊目录无效。")
            parent.mkdir(parents=True, exist_ok=True)
            while True:
                room_id = uuid4().hex[:8]
                folder = parent / room_id
                if room_id in self._entries:
                    continue
                try:
                    folder.mkdir()
                    break
                except FileExistsError:
                    continue
            room = None
            try:
                room = _NewRoom(folder, workspace)
                if room.custom_work_dir and room.work != workspace:
                    raise ValueError("项目目录在建群期间已移动，请重新选择。")
                room.create(people)
                members = room.snapshot()[0]
                self._register(room_id, title.strip() or " · ".join(n for n, _ in members),
                               "rooms/" + room_id, members, room.work if room.custom_work_dir else None)
            except Exception:
                if room is not None:
                    room.registered.set_result(False)
                    room._worker_thread.join()
                    room.db.close()
                shutil.rmtree(folder)
                raise
            self._rooms[room_id] = room
            room.registered.set_result(True)
            return room_id


def workspace_info(work, custom):
    return dict(workspace_dir=str(work), is_custom_workspace=custom, workspace_available=workspace_available(work))


def upload_name(filename):
    parts = (filename or "").replace("\\", "/").split("/")
    name = parts[-1]
    if (not name or private(name) or ".." in name or ".." in parts
            or name.endswith((" ", ".")) or re.search(r'[:*?"<>|\x00-\x1f]', name)
            or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", name.split(".")[0].rstrip(), re.I)):
        raise HTTPException(400, "文件名不合法。")
    return name


def checked_upload_path(root, path):
    try:
        resolved = path.resolve()
        if resolved.is_relative_to(root):
            return resolved
    except (OSError, RuntimeError):
        pass
    raise HTTPException(403, "上传路径超出当前群聊的工作区。")


def inventory(root):
    projects = []
    files = []
    for folder, dirs, names in walk_workspace(root):
        if folder == root:
            projects.extend(d + "/" for d in dirs)
        for name in names:
            path = folder / name
            try:
                info = path.lstat()
            except OSError:
                continue  # Files can move or become inaccessible between polls.
            if not stat.S_ISREG(info.st_mode):
                continue
            rel = path.relative_to(root)
            if folder == root:
                projects.append(name)
            files.append(dict(path=rel.as_posix(), project=rel.parts[0], size=info.st_size))
            if len(files) == WORKSPACE_FILE_LIMIT:
                break
        if len(files) == WORKSPACE_FILE_LIMIT:
            break
    return sorted(projects), sorted(files, key=itemgetter("path"))


def create_app(data_dir: Path | None = None) -> FastAPI:
    api = FastAPI(title="OpenBot")
    init_lock = RLock()
    upload_lock = RLock()  # Two rooms can now upload to the same project directory.

    def manager():
        with init_lock:
            if not hasattr(api.state, "manager"):
                api.state.manager = RoomManager(data_dir if data_dir is not None else ROOT / "group-data")
            return api.state.manager

    def get_room(room_id):
        try:
            return manager().get_room(room_id)
        except KeyError:
            raise HTTPException(404, "找不到这个群聊。") from None

    def require_workspace(room):
        try:
            return room.require_workspace()
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({"detail": "请求参数无效。"}, status_code=400)

    @api.get("/api/rooms")
    def list_rooms():
        return {"brand": api.title, "rooms": manager().list_rooms()}

    @api.get("/api/rooms/{room_id}/state")
    def state(room_id: str):
        room = get_room(room_id)
        people, messages, active, tasks = room.snapshot()
        info = workspace_info(room.work, room.custom_work_dir)
        projects, files = inventory(room.work) if info["workspace_available"] else ([], [])
        return {"brand": api.title, "room_id": room_id, "title": manager().title(room_id), "active": active,
                "people": [dict(name=n, role=r, is_leader=i == 0) for i, (n, r) in enumerate(people)],
                "messages": [dict(id=i, name=n, kind=k, body=b) for i, (n, k, b) in enumerate(messages, 1)],
                "tasks": [{key: row[key] for key in TASK_FIELDS} for row in tasks],
                "workspace_projects": projects, "workspace_files": files, **info}

    @api.post("/api/rooms", status_code=201)
    def group(body: Group):
        try:
            room_id = manager().create_room([(p.name, p.role) for p in body.people], body.title, body.work_dir)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return state(room_id)

    @api.post("/api/rooms/{room_id}/chat", status_code=202)
    def chat(room_id: str, body: Chat):
        try:
            get_room(room_id).start(body.text)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    @api.post("/api/rooms/{room_id}/workspace/upload", status_code=201)
    def upload(room_id: str, files: list[UploadFile] = File()):
        room = get_room(room_id)
        names = [upload_name(file.filename) for file in files]
        root = require_workspace(room)
        folder = root / "uploads"
        if checked_upload_path(root, folder) != folder:
            raise HTTPException(403, "上传目录不能是链接。")
        folder.mkdir(exist_ok=True)
        saved = []
        for file, name in zip(files, names):
            base = folder / name
            checked_upload_path(root, base)
            temp = None
            try:
                with NamedTemporaryFile(dir=folder, prefix=".upload_", suffix=".tmp", delete=False) as stream:
                    temp = Path(stream.name)
                    shutil.copyfileobj(file.file, stream)
                    size = stream.tell()
                with upload_lock:
                    target = base
                    suffix = 0
                    while True:
                        checked_upload_path(root, target)
                        if not os.path.lexists(target):
                            break
                        suffix += 1
                        target = base.with_name(f"{base.stem}_{suffix}{base.suffix}")
                    os.replace(temp, target)
                saved.append({"path": target.relative_to(root).as_posix(), "size": size})
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
        return {"ok": True, "files": saved}

    @api.get("/workspace/{room_id}/{file_path:path}", response_class=FileResponse)
    def preview(room_id: str, file_path: str):
        root = require_workspace(get_room(room_id))
        parts = file_path.replace("\\", "/").split("/")
        if (Path(file_path).anchor or any(private(p) for p in parts)
                or (os.name == "nt" and any(":" in p or p.endswith((" ", ".")) for p in parts))):
            raise HTTPException(403)
        try:
            target = (root / file_path).resolve()
            if not target.is_relative_to(root) or any(private(p) for p in target.relative_to(root).parts):
                raise HTTPException(403)
            if target.is_file():
                return FileResponse(target)
        except (OSError, RuntimeError, ValueError):
            pass
        raise HTTPException(404)

    dist_dir = ROOT / "dist"
    if dist_dir.is_dir():
        api.mount("/", StaticFiles(directory=dist_dir, html=True), name="web")
    return api


app = create_app()
