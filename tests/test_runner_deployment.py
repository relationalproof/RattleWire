"""Exercise private runner deployment with no GitHub credentials, network or host changes."""
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(PATH=f"{tmp.name}:/usr/bin:/bin", HOME=tmp.name, VISIBILITY="private")
        self.controller = "org/private-controller"
        self.fake("gh", """
echo "$@" >> "$HOME/gh.calls"
if [[ "$*" == *generate-jitconfig* ]]; then
    echo 'synthetic-jit'
else
    echo "$VISIBILITY"
fi
""")
        self.fake("ssh", """
echo "$@" >> "$HOME/ssh.calls"
if [[ "$*" == *--jitconfig* ]]; then
    cat >"$HOME/config"
    exit 17
fi
exit "${PREFLIGHT:-0}"
""")

    def fake(self, name, body):
        path = self.home / name
        path.write_text("#!/usr/bin/env bash\nset -eu\n" + body)
        path.chmod(0o700)

    def start(self, *args):
        return subprocess.run(["tools/start-benchmark-runner", *args], env=self.env,
                              capture_output=True, text=True, timeout=5)

    def test_rejects_public_or_internal_repositories_and_bad_targets_before_registration(self):
        for visibility in ("public", "internal", ""):
            self.env["VISIBILITY"] = visibility
            self.assertEqual(self.start(self.controller, "host").returncode, 2)
        for args in ([], [self.controller, "-oProxyCommand=bad"], ["../other/repo", "host"]):
            self.assertEqual(self.start(*args).returncode, 2)
        self.assertNotIn("generate-jitconfig", (self.home / "gh.calls").read_text())
        self.assertFalse((self.home / "ssh.calls").exists())

    def test_failed_host_check_never_requests_jit_config(self):
        self.env["PREFLIGHT"] = "19"
        self.assertEqual(self.start(self.controller, "host").returncode, 19)
        self.assertNotIn("generate-jitconfig", (self.home / "gh.calls").read_text())

    def test_private_job_streams_config_and_propagates_remote_failure(self):
        result = self.start(self.controller, "host")
        self.assertEqual(result.returncode, 17)
        self.assertEqual((self.home / "config").read_text(), "synthetic-jit\n")
        commands = (self.home / "ssh.calls").read_text()
        self.assertIn("StrictHostKeyChecking=yes", commands)
        self.assertNotIn("synthetic-jit", commands + result.stdout + result.stderr)
        api = (self.home / "gh.calls").read_text()
        self.assertEqual(api.count("generate-jitconfig"), 1)
        self.assertIn("labels[]=rattlewire-capacity", api)

    def test_install_never_replaces_an_existing_runner(self):
        (self.home / "rattlewire-runner").mkdir()
        self.fake("curl", 'touch "$HOME/download"')
        result = subprocess.run(["tools/prepare-benchmark-runner"], env=self.env, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.home / "download").exists())

    @unittest.skipIf(os.geteuid() == 0, "runner installer refuses root")
    def test_corrupt_download_is_rejected_before_extraction(self):
        self.fake("curl", 'echo corrupted >runner.tar.gz')
        self.fake("tar", 'touch "$HOME/extracted"')
        result = subprocess.run(["tools/prepare-benchmark-runner"], env=self.env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"FAILED", result.stdout)
        self.assertFalse((self.home / "extracted").exists())
        self.assertFalse((self.home / "rattlewire-runner").exists())
        self.assertFalse(list(self.home.glob(".runner-install.*")))
