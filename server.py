import os
import stat
from heapq import nsmallest
from operator import itemgetter
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from room import Room

ROOT = Path(__file__).resolve().parent
TASK_FIELDS = ("id", "assignee", "assigner", "goal", "status", "result", "depth", "parent_id", "failure_kind")


class Person(BaseModel):
    name: str
    role: str


class Group(BaseModel):
    people: list[Person]


class Chat(BaseModel):
    text: str


def private(name):
    return name.startswith(".") or name.casefold() == "opencode.jsonl"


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
    init_lock = Lock()

    def get_room():
        # Importing server must not migrate the default database or launch its worker.
        with init_lock:
            if not hasattr(api.state, "room"):
                api.state.room = Room(data_dir if data_dir is not None else ROOT / "group-data")
            return api.state.room

    @api.get("/api/state")
    def state():
        room = get_room()
        people, messages, active, tasks = room.snapshot()
        projects, files = inventory(room.work)
        return {"brand": api.title, "active": active,
                "people": [dict(name=n, role=r, is_leader=i == 0) for i, (n, r) in enumerate(people)],
                "messages": [dict(id=i, name=n, kind=k, body=b) for i, (n, k, b) in enumerate(messages, 1)],
                "tasks": [{key: row[key] for key in TASK_FIELDS} for row in tasks],
                "workspace_projects": projects, "workspace_files": files}

    @api.post("/api/group", status_code=201)
    def group(body: Group):
        try:
            get_room().create([(p.name, p.role) for p in body.people])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return state()

    @api.post("/api/chat", status_code=202)
    def chat(body: Chat):
        try:
            get_room().start(body.text)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    @api.get("/workspace/{file_path:path}", response_class=FileResponse)
    def preview(file_path: str):
        root = get_room().work.resolve()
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
