import json
import os
import re
import shutil
import sqlite3
import stat
import time
from concurrent.futures import Future
from contextlib import closing
from heapq import nsmallest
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

from room import Room

ROOT = Path(__file__).resolve().parent
TASK_FIELDS = ("id", "assignee", "assigner", "goal", "status", "result", "depth", "parent_id", "failure_kind")


class Person(BaseModel):
    name: str
    role: str


class Group(BaseModel):
    title: str = ""
    people: list[Person]


class Chat(BaseModel):
    text: str


class _NewRoom(Room):
    """Only start consuming tasks after the new room is registered on disk."""
    def __init__(self, folder):
        self.registered = Future()
        super().__init__(folder)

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
            if len(people) >= 2:
                self._register("default", "默认群聊", ".", people)

    def _register(self, room_id, title, rel_dir, people):
        entry = dict(id=room_id, title=title, rel_dir=rel_dir, created_at=time.time(),
                     people=[dict(name=n, role=r) for n, r in people])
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
                result.append(dict(item, active=active, running_tasks=running))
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

    def create_room(self, people, title=""):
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
                room = _NewRoom(folder)
                room.create(people)
                members = room.snapshot()[0]
                self._register(room_id, title.strip() or " · ".join(n for n, _ in members), "rooms/" + room_id, members)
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


def private(name):
    return name.startswith(".") or name.casefold() == "opencode.jsonl"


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

    def files():
        for folder, dirs, names in root.walk():
            def listed(name):
                return not private(name) and name.casefold() not in {"__pycache__", "node_modules"}

            dirs[:] = [d for d in dirs if listed(d) and not (folder / d).is_junction()]
            if folder == root:
                projects.extend(d + "/" for d in dirs)
            for name in filter(listed, names):
                path = folder / name
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue  # A build can move its outputs during a poll.
                if stat.S_ISREG(info.st_mode):
                    rel = path.relative_to(root)
                    if folder == root:
                        projects.append(name)
                    yield {"path": rel.as_posix(), "project": rel.parts[0], "size": info.st_size}

    first = nsmallest(500, files(), key=itemgetter("path"))
    return sorted(projects), first


def create_app(data_dir: Path | None = None) -> FastAPI:
    api = FastAPI(title="OpenBot")
    init_lock = RLock()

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
        projects, files = inventory(room.work)
        return {"brand": api.title, "room_id": room_id, "title": manager().title(room_id), "active": active,
                "people": [dict(name=n, role=r, is_leader=i == 0) for i, (n, r) in enumerate(people)],
                "messages": [dict(id=i, name=n, kind=k, body=b) for i, (n, k, b) in enumerate(messages, 1)],
                "tasks": [{key: row[key] for key in TASK_FIELDS} for row in tasks],
                "workspace_projects": projects, "workspace_files": files}

    @api.post("/api/rooms", status_code=201)
    def group(body: Group):
        try:
            room_id = manager().create_room([(p.name, p.role) for p in body.people], body.title)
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
        root = room.work.resolve()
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
                with room.lock:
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
        root = get_room(room_id).work.resolve()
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
