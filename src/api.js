async function request(path, { signal, body } = {}) {
  const options = body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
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

export const getState = signal => request("state", { signal });
export const createGroup = people => request("group", { body: { people } });
export const sendChat = text => request("chat", { body: { text } });
