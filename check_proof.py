"""A one-byte bug in an isolated copy must fail the frame length contract."""
import shutil
import subprocess
import tempfile
from pathlib import Path


def check_rejection():
    with tempfile.TemporaryDirectory(dir=".", prefix="mutation_") as tmp:
        package = Path(tmp)
        shutil.copytree("wire-core", package, dirs_exist_ok=True)
        limits = package / "src/limits.rt"
        source = limits.read_text()
        assert source.count("return payload + 8;") == 1
        limits.write_text(source.replace("return payload + 8;", "return payload + 7;"))
        result = subprocess.run(["./bazelw", "build", f"//{package.name}:wire_core"],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode == 0 or "clause-long" not in result.stdout:
            raise AssertionError(result.stdout)
        print("Rejected the off-by-one mutation in frame_size (clause-long)")


if __name__ == "__main__":
    check_rejection()
