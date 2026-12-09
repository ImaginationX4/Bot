async function request(path, { signal, body } = {}) {
  const options = body instanceof FormData ? { method: "POST", body }
    : body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
  let response;
  try { response = await fetch("/api/" + path, { ...options, signal, cache: "no-store" }); }
  catch (err) {
    if (signal?.aborted) throw err;
    throw new Error("无法连接工作台，请检查连接后重试。");
  }
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    throw new Error(typeof detail === "string" ? detail : "请求失败（HTTP " + response.status + "）。");
  }
  return response.json();
}

export const listRooms = signal => request("rooms", { signal });
export const createRoom = (title, people, workDir) =>
  request("rooms", { body: { title, people, work_dir: workDir?.trim() || null } });
export const getRoomState = (roomId, signal) => request("rooms/" + encodeURIComponent(roomId) + "/state", { signal });
export const sendRoomChat = (roomId, text) => request("rooms/" + encodeURIComponent(roomId) + "/chat", { body: { text } });

export function uploadRoomFiles(roomId, files) {
  const body = new FormData();
  for (const file of files) body.append("files", file);
  return request("rooms/" + encodeURIComponent(roomId) + "/workspace/upload", { body });
}
