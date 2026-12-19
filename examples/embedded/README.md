# Embed the codecs

[This program](src/main.rt) receives bytes from memory. It handles a custom
GET target, builds a 200 response and answers a masked WebSocket message
with different content. It depends on `wire_core` and the Rattle standard
library. No listener or C host is involved.

From the RattleWire root, run

```sh
./bazelw build //examples/embedded:embedded
bazel-bin/examples/embedded/embedded
```

To verify it in a separate Bazel module, set `RATTLE_ROOT` to an absolute
path as in the [quick start](../../README.md#quick-start). Then run from
the RattleWire root with a fresh directory.

```sh
repo="$PWD"
app="$(mktemp -d)"
cp -R examples/embedded/. "$app/"
cd "$app"
"${BAZEL:-$RATTLE_ROOT/build/bazel}" build \
  --override_module=rattle="$RATTLE_ROOT" \
  --override_module=rattlewire="$repo" //:embedded
bazel-bin/embedded
```

For your own app, copy the two `bazel_dep` declarations from
[MODULE.bazel](MODULE.bazel) and the dependency labels from
[BUILD.bazel](BUILD.bazel). The overrides select local checkouts. You
can also use `local_path_override` in your root module for both paths.
