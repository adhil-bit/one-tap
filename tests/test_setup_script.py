"""packaging/linux/edgeflow-setup: switches GDM to Xorg and opens ufw ports
at install, and undoes exactly that on uninstall."""
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "packaging", "linux", "edgeflow-setup")

UBUNTU_DEFAULT = textwrap.dedent("""\
    # GDM configuration storage
    [daemon]
    # Uncomment the line below to force the login screen to use Xorg
    #WaylandEnable=false

    [security]
    """)

FAKE_UFW = textwrap.dedent("""\
    #!/bin/sh
    DB="$(dirname "$0")/rules"
    touch "$DB"
    case "$1" in
      show) sed 's/^/ufw allow /' "$DB" ;;
      allow) echo "$2" >> "$DB" ;;
      delete) grep -vx "$3" "$DB" > "$DB.tmp"; mv "$DB.tmp" "$DB" ;;
    esac
    """)


@unittest.skipUnless(shutil.which("sh") and shutil.which("sed"), "needs sh + sed")
class TestSetupScript(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.conf = os.path.join(self.d, "custom.conf")
        self.ufw = os.path.join(self.d, "ufw")
        with open(self.ufw, "w") as fh:
            fh.write(FAKE_UFW)
        os.chmod(self.ufw, 0o755)
        self.env = dict(os.environ, EDGEFLOW_GDM_CONF=self.conf, EDGEFLOW_UFW=self.ufw,
                        EDGEFLOW_STATE_DIR=os.path.join(self.d, "state"))

    def run_script(self, *args):
        return subprocess.run(["sh", SCRIPT, *args], env=self.env, capture_output=True,
                              text=True, check=True).stdout

    def conf_text(self):
        return open(self.conf).read()

    def rules(self):
        p = os.path.join(self.d, "rules")
        return open(p).read().split() if os.path.exists(p) else []

    def test_ubuntu_default_round_trip(self):
        open(self.conf, "w").write(UBUNTU_DEFAULT)
        out = self.run_script("apply")
        self.assertIn("\nWaylandEnable=false\n", self.conf_text())
        self.assertIn("restart", out)
        self.assertEqual(sorted(self.rules()), ["47820:47822/udp", "47821/tcp"])
        self.run_script("apply")                         # idempotent
        self.assertEqual(self.conf_text().count("WaylandEnable=false"), 1)
        self.assertEqual(len(self.rules()), 2)
        self.run_script("revert")
        self.assertIn("#WaylandEnable=false", self.conf_text())
        self.assertNotIn("\nWaylandEnable=false", self.conf_text())
        self.assertEqual(self.rules(), [])
        self.assertTrue(os.path.exists(self.conf + ".edgeflow-bak"))

    def test_users_own_rule_survives_uninstall(self):
        open(self.conf, "w").write(UBUNTU_DEFAULT)
        open(os.path.join(self.d, "rules"), "w").write("47821/tcp\n")   # added by hand
        self.run_script("apply")
        self.run_script("revert")
        self.assertEqual(self.rules(), ["47821/tcp"])

    def test_already_xorg_is_left_alone_on_uninstall(self):
        open(self.conf, "w").write("[daemon]\nWaylandEnable=false\n")
        self.run_script("xorg")
        self.run_script("revert")
        self.assertIn("\nWaylandEnable=false\n", self.conf_text())

    def test_daemon_section_without_the_line(self):
        open(self.conf, "w").write("[daemon]\nAutomaticLogin=x\n")
        self.run_script("xorg")
        self.assertIn("[daemon]\nWaylandEnable=false\n", self.conf_text())

    def test_no_daemon_section(self):
        open(self.conf, "w").write("[security]\n")
        self.run_script("xorg")
        self.assertIn("[daemon]\nWaylandEnable=false", self.conf_text())

    def test_no_gdm_and_no_ufw_is_harmless(self):
        self.env["EDGEFLOW_UFW"] = "definitely-not-installed"
        out = self.run_script("apply")
        self.assertIn("no GDM config", out)
        self.assertFalse(os.path.exists(self.conf))


if __name__ == "__main__":
    unittest.main(verbosity=2)
