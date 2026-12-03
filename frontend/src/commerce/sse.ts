/** 按 SSE 帧解析，不把一次网络 read 当成一个事件；中文 UTF-8 可以跨多个 read。 */
export async function readSSE(
  body: ReadableStream<Uint8Array>,
  onEvent: (event: string, data: unknown) => boolean | void,
) {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let buffer = "", event = "message", data: string[] = [];
  function line(value: string) {
    if (value === "") {
      const name = event, payload = data.join("\n");
      event = "message";
      data = [];
      if (payload) return onEvent(name, JSON.parse(payload));
    } else if (!value.startsWith(":")) {
      const colon = value.indexOf(":");
      const field = colon < 0 ? value : value.slice(0, colon);
      let content = colon < 0 ? "" : value.slice(colon + 1);
      if (content.startsWith(" ")) content = content.slice(1);
      if (field === "event") event = content;
      if (field === "data") data.push(content);
    }
  }
  try {
    while (true) {
      const chunk = await reader.read();
      buffer += chunk.done ? decoder.decode() : decoder.decode(chunk.value, { stream: true });
      let end: number;
      while ((end = buffer.indexOf("\n")) >= 0) {
        const value = buffer.slice(0, end).replace(/\r$/, "");
        buffer = buffer.slice(end + 1);
        if (line(value) === false) return;
      }
      if (buffer.length > 2_000_000) throw new Error("流式事件过大");
      if (chunk.done) break;
    }
    // 没有空行结束的帧不能当作完整事件；调用方还必须检查是否收到 done。
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
