"""Build a single-worker epoll/io_uring host for a Rattle application."""

load("@rattle//bazel:rules.bzl", "rattle_exports", "rattle_join", "rattle_library")
load("@rules_cc//cc:cc_binary.bzl", "cc_binary")

def wire_host(name, root = "src/host.rt", deps = [], crate_name = None):
    """The root must export a handler via wire_server::export_handler!."""
    crate = crate_name or name + "_wire"
    rattle_library(
        name = crate,
        root = root,
        const_eval = True,
        deps = [
            Label("//wire-server:wire_server"),
            Label("@rattle//library/std"),
        ] + deps,
    )
    rattle_exports(
        name = name + "_exports",
        crate = ":" + crate,
        tags = ["manual"],
    )
    cc_binary(
        name = name + "_image",
        srcs = [Label("//wire-runtime:" + path) for path in [
            "c/ring.c",
            "c/stream.c",
            "c/stream.h",
            "c/wire.h",
        ]],
        copts = ["-O3", "-Wall", "-Wextra"],
        linkopts = ["-luring"],
        tags = ["manual"],
        deps = [":" + name + "_exports"],
    )
    rattle_join(
        name = name,
        crate = ":" + crate,
        image = ":" + name + "_image",
        o3 = True,
        tags = ["manual"],
    )
