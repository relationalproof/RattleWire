// Exercise a separate WebSocket implementation, including its close handshake.
import assert from "node:assert/strict";
import { once } from "node:events";

const socket = new WebSocket(`ws://127.0.0.1:${process.argv[2]}/ws`);
socket.binaryType = "arraybuffer";
await once(socket, "open");

const text = "Hello, 世界 👋";
socket.send(text);
const [message] = await once(socket, "message");
assert.equal(message.data, text);

for (const size of [0, 125, 126, 4096, 4097, 65535, 65536]) {
  const bytes = Uint8Array.from({ length: size }, (_, i) => i % 251);
  socket.send(bytes);
  const [reply] = await once(socket, "message");
  assert.deepEqual(new Uint8Array(reply.data), bytes);
}

socket.close(1000, "done");
const [close] = await once(socket, "close");
assert.equal(close.code, 1000);
assert.equal(close.reason, "done");
assert.ok(close.wasClean);
