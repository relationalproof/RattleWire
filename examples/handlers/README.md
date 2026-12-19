# Stateful HTTP and WebSocket example

Build from the repository root after the [toolchain setup](../../README.md#quick-start).

```sh
./bazelw build //examples/handlers:handlers
bazel-bin/examples/handlers/handlers
```

Use the printed port in a second terminal.

```sh
PORT=12345
curl -fsS "http://127.0.0.1:$PORT/hello"
curl -fsS "http://127.0.0.1:$PORT/visit" "http://127.0.0.1:$PORT/visit"
websocat "ws://127.0.0.1:$PORT/chat"
```

The first request to `/visit` on a connection returns `first`, then
`again` on subsequent requests. Send `visit` after a WebSocket upgrade
to see whether that connection visited the HTTP route. A new websocat
connection starts with `new`. Send `quiet` for no reply or `bye` to close.
Other text receives `welcome`, and binary messages are echoed.

## Run with another event loop

Both [entry points](src/) import the same [App](src/app.rt). The
[host adapter](../../wire-runtime/README.md) needs liburing. Build the
checked library and the joined executable together.

```sh
./bazelw build //examples/handlers:handlers_host_wire //examples/handlers:handlers_host
bazel-bin/examples/handlers/handlers_host 64
```

Pass `epoll` in place of `64` for the hosted epoll control. Use the
same HTTP and WebSocket commands with the newly printed port.

## Build outside the repository

This example has its own [Bazel module](MODULE.bazel). With an absolute
`RATTLE_ROOT` set, run these commands from the RattleWire root.

```sh
repo="$PWD"
app="$(mktemp -d)"
cp -R examples/handlers/. "$app/"
cd "$app"
"${BAZEL:-$RATTLE_ROOT/build/bazel}" build \
  --override_module=rattle="$RATTLE_ROOT" \
  --override_module=rattlewire="$repo" //:handlers
bazel-bin/handlers
```

To include both hosted backends, append `//:handlers_host_wire //:handlers_host`
to the build command. Run `bazel-bin/handlers_host 64` for io_uring.

See the [handler API](../../wire-server/README.md) for borrowing,
connection lifetime, response limits and error handling.
