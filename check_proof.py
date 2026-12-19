"""Check that targeted changes to production code fail the expected proof."""
import shutil
import subprocess
import tempfile
from pathlib import Path

# File, original source, incorrect replacement, expected failed obligation.
MUTATIONS = [
    ("limits", "return payload + 8;", "return payload + 7;", "long"),
    ("framing", "if available < end", "if available <= end", "complete_short"),
    ("framing", "buf[k + 3]", "buf[k + 2]", "mask"),
    ("framing", "buf[2], buf[3]", "buf[3], buf[2]", "extended"),
    ("framing", "return Some(size + 2);", "return Some(size + 1);", "short_write"),
    ("framing", "&[op, 126]", "&[op, 125]", "long_write"),
]


def check_rejection(module, original, changed, clause):
    with tempfile.TemporaryDirectory(dir=".", prefix="mutation_") as tmp:
        package = Path(tmp)
        shutil.copytree("wire-core", package, dirs_exist_ok=True)
        path = package / f"src/{module}.rt"
        source = path.read_text()
        assert source.count(original) == 1, original
        path.write_text(source.replace(original, changed))
        result = subprocess.run(["./bazelw", "build", f"//{package.name}:wire_core"],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode == 0 or f"clause-{clause}" not in result.stdout:
            raise AssertionError(result.stdout)
        print(f"Rejected {module}.rt mutation {changed!r} (clause-{clause})", flush=True)


if __name__ == "__main__":
    for mutation in MUTATIONS:
        check_rejection(*mutation)
