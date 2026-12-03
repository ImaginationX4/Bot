from contextlib import contextmanager

from fastapi.testclient import TestClient

from room import find_disallowed_path
from server import create_app


@contextmanager
def workspace(tmp_path):
    app = create_app(tmp_path / "groups")
    with TestClient(app) as client:
        response = client.post("/api/rooms", json={"people": [
            {"name": "Alice", "role": "Editor"}, {"name": "Bo", "role": "Builder"},
        ]})
        assert response.status_code == 201
        room = app.state.manager.get_room(response.json()["room_id"])
        try:
            yield client, "/api/rooms/" + response.json()["room_id"], room.work
        finally:
            room.db.close()


def test_upload_visible_and_relative(tmp_path):
    with workspace(tmp_path) as (client, route, work):
        response = client.post(route + "/workspace/upload", files={"files": ("demo.txt", b"demo")})
        assert response.status_code == 201
        assert response.json() == {"ok": True, "files": [{"path": "uploads/demo.txt", "size": 4}]}
        assert find_disallowed_path(response.json()["files"][0]["path"]) is None
        assert (work / "uploads/demo.txt").read_bytes() == b"demo"
        assert [f["path"] for f in client.get(route + "/state").json()["workspace_files"]] == ["uploads/demo.txt"]
        assert not list(work.rglob("*.tmp"))


def test_multiple_uploads_keep_existing_files(tmp_path):
    with workspace(tmp_path) as (client, route, work):
        url = route + "/workspace/upload"
        assert client.post(url, files={"files": ("demo.txt", b"first")}).status_code == 201
        response = client.post(url, files=[("files", ("demo.txt", b"second")), ("files", ("folder/demo.txt", b"third"))])
        assert response.status_code == 201
        assert [f["path"] for f in response.json()["files"]] == ["uploads/demo_1.txt", "uploads/demo_2.txt"]
        assert [(work / "uploads" / name).read_bytes() for name in ("demo.txt", "demo_1.txt", "demo_2.txt")] == [
            b"first", b"second", b"third",
        ]


def test_invalid_names_write_nothing(tmp_path):
    with workspace(tmp_path) as (client, route, work):
        for name in (".env", "opencode.jsonl", "../../evil.txt", r"..\..\evil.txt", "bad:name", "bad.txt ", "bad."):
            result = client.post(route + "/workspace/upload", files={"files": (name, b"blocked")})
            assert result.status_code == 400, (name, result.text)
        assert not list(work.iterdir())
        assert not list(tmp_path.rglob("evil.txt"))
