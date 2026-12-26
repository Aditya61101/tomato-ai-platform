"""Exercise the operator scripts in a disposable Linux container without a Docker socket."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = Path("/etc/tomato")
BACKUPS = Path("/var/backups/tomato")
MARKER = STATE / "current-release"
ENV_FILE = STATE / "production.env"
COPILOT_KEY = "tmt_abcdef123456." + "z" * 43
REFUND_KEY = "tmt_123456789abc." + "x" * 43


def compose_event(args):
    manifest = next(i for i, arg in enumerate(args) if arg.endswith("/compose.release.yaml"))
    action, *command = args[manifest + 1 :]
    if action == "--profile":
        profile, action, *command = command
        assert profile == "mcp"
    if action in {"config", "stop", "build"}:
        return action
    if action == "up":
        if command[-2:] == ["db", "redis"]:
            return "storage"
        return "private-control" if command[-1] == "control" and "edge" not in command else "start"
    if action == "run":
        if "migrate" in command:
            if "--check-heads" in command:
                return "schema-check"
            return "schema-drift" if command[-2:] == ["alembic", "check"] else "migrate"
        if "platform-mcp" in command:
            return "mcp-settings"
        return "gateway-settings" if "gateway" in command else "control-settings"
    if action == "exec":
        _, service, executable, *arguments = command
        if executable == "pg_dump":
            return "backup"
        if executable == "pg_restore":
            return "archive-list" if "--list" in command else "archive-read"
        if arguments == ["-", "20", "100000", "30", "copilot"]:
            return "copilot-bootstrap"
        return "refund-bootstrap" if arguments[0] == "-" else f"ready-{service}"
    raise AssertionError(f"Unexpected Compose operation: {action}")


def fake_command(exe, args):
    tool = Path(exe)
    tag = ""
    if tool.name == "docker":
        if "compose" in args:
            event = compose_event(args)
            tag = os.environ["TOMATO_BACKEND_IMAGE"].split(":")[1] + ":"
        else:
            action = args[2]
            if action == "image":
                assert args[3] == "inspect"
                event = "images"
                tag = args[4].split(":")[1] + ":"
            elif action == "ps":
                event = "legacy-discovery"
            elif action == "run":
                event = "managed-image"
                tag = (
                    next(arg for arg in args if arg.startswith("tomato-platform:")).split(":")[1]
                    + ":"
                )
            elif action in {"start", "stop"}:
                event = "legacy-" + action
            else:
                raise AssertionError(f"Unexpected Docker action {action}")
    elif tool.name == "curl":
        if args[-1].endswith(":8090/mcp"):
            event = "legacy-ready"
        else:
            event = "https-liveness" if args[-1].startswith("https://") else "edge-liveness"
    else:
        event = tool.name
    event = tag + event
    with (tool.parent / "events").open("a") as log:
        log.write(event + "\n")
    failures = json.loads((tool.parent / "failures").read_text())
    if event in failures:
        return failures[event]
    if event == "legacy-discovery":
        print((tool.parent / "legacy").read_text(), end="")
    elif event == "legacy-ready":
        print("401", end="")
    elif event.endswith("liveness"):
        print("ok")
    elif event in {"openssl", "timeout"}:
        print("fixture")
    elif event.endswith(":backup"):
        print("synthetic archive")
    elif event.endswith(":refund-bootstrap"):
        print(REFUND_KEY)
    elif event.endswith(":copilot-bootstrap"):
        print(COPILOT_KEY)
    return 0


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        STATE.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, STATE)
        BACKUPS.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, BACKUPS)
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.bin = Path(workspace.name)
        (self.bin / "legacy").write_text("")
        for command in ("docker", "curl", "openssl", "timeout"):
            shim = self.bin / command
            shim.write_text(
                "#!/bin/bash\nexec "
                + shlex.quote(sys.executable)
                + " "
                + shlex.quote(__file__)
                + ' --fake "$0" "$@"\n'
            )
            shim.chmod(0o700)
        template = (ROOT / "deploy/.env.production.example").read_text()
        ENV_FILE.write_text(template.replace("@GENERATED@", "1" * 64))
        ENV_FILE.chmod(0o600)

    def run_script(self, *args, failures=None, script="release.sh"):
        (self.bin / "failures").write_text(json.dumps(failures or {}))
        (self.bin / "events").write_text("")
        result = subprocess.run(
            ["bash", ROOT / "deploy" / script, *args],
            env=os.environ | {"PATH": f"{self.bin}:{os.environ['PATH']}"},
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        events = (self.bin / "events").read_text().splitlines()
        self.assertNotIn(REFUND_KEY, result.stdout + result.stderr)
        self.assertNotIn(COPILOT_KEY, result.stdout + result.stderr)
        return result, events

    def enable_mcp(self, *, legacy=False):
        ENV_FILE.write_text(ENV_FILE.read_text().replace("MCP_HOST=\n", "MCP_HOST=8.8.4.4\n"))
        if legacy:
            (self.bin / "legacy").write_text("legacy-container\n")

    def test_managed_mcp_cutover_and_readiness(self):
        self.enable_mcp(legacy=True)
        result, events = self.run_script("deploy", "candidate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(events.index("candidate:mcp-settings"), events.index("candidate:stop"))
        self.assertLess(events.index("legacy-stop"), events.index("candidate:start"))
        self.assertIn("candidate:ready-platform-mcp", events)
        self.assertNotIn("legacy-start", events)
        self.assertEqual(MARKER.read_text(), "candidate\n")

    def test_managed_mcp_failure_recovers_legacy_release(self):
        self.enable_mcp(legacy=True)
        MARKER.write_text("previous\n")
        result, events = self.run_script(
            "deploy",
            "candidate",
            failures={"candidate:ready-platform-mcp": 1, "previous:managed-image": 1},
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Recovered previous release previous", result.stderr)
        self.assertIn("legacy-start", events)
        self.assertIn("legacy-ready", events)
        self.assertEqual(MARKER.read_text(), "previous\n")

    def test_managed_mcp_preflight_failure_does_not_stop_previous_release(self):
        self.enable_mcp(legacy=True)
        MARKER.write_text("previous\n")
        result, events = self.run_script(
            "deploy", "candidate", failures={"candidate:mcp-settings": 1}
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("legacy-stop", events)
        self.assertNotIn("candidate:stop", events)
        self.assertEqual(MARKER.read_text(), "previous\n")

    def test_managed_mcp_rollback_includes_readiness(self):
        self.enable_mcp()
        MARKER.write_text("current\n")
        result, events = self.run_script("rollback", "previous")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("previous:ready-platform-mcp", events)
        self.assertEqual(MARKER.read_text(), "previous\n")

    def test_copilot_bootstrap_upgrades_old_env_once(self):
        ENV_FILE.write_text(ENV_FILE.read_text().replace("COPILOT_TEAM_API_KEY=\n", ""))
        result, events = self.run_script("deploy", "candidate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events.count("candidate:copilot-bootstrap"), 1)
        self.assertIn(f"COPILOT_TEAM_API_KEY={COPILOT_KEY}\n", ENV_FILE.read_text())
        self.assertEqual(ENV_FILE.stat().st_mode & 0o777, 0o600)
        result, events = self.run_script("deploy", "second")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("second:copilot-bootstrap", events)
        self.assertEqual(ENV_FILE.read_text().count(COPILOT_KEY), 1)

    def test_copilot_failure_stops_release(self):
        result, events = self.run_script(
            "deploy", "candidate", failures={"candidate:copilot-bootstrap": 77}
        )
        self.assertEqual(result.returncode, 77, result.stderr)
        self.assertNotIn("candidate:start", events)
        self.assertFalse(MARKER.exists())

    def test_backup_failure_recovers_previous_release_before_migrations(self):
        MARKER.write_text("previous\n")
        result, events = self.run_script("deploy", "candidate", failures={"candidate:backup": 73})
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertIn("before migrations", result.stderr)
        self.assertIn("Recovered previous release previous", result.stderr)
        self.assertIn("previous:schema-check", events)
        self.assertNotIn("previous:schema-drift", events)
        self.assertIn("previous:start", events)
        self.assertNotIn("candidate:migrate", events)
        self.assertEqual(MARKER.read_text(), "previous\n")

    def test_migration_failure_recovers_only_when_previous_schema_matches(self):
        MARKER.write_text("previous\n")
        result, events = self.run_script("deploy", "candidate", failures={"candidate:migrate": 42})
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertIn("after migration began", result.stderr)
        self.assertLess(events.index("previous:schema-check"), events.index("previous:start"))
        self.assertLess(events.index("previous:schema-drift"), events.index("previous:start"))
        self.assertEqual(MARKER.read_text(), "previous\n")

    def test_schema_drift_blocks_recovery_even_if_previous_head_matches(self):
        MARKER.write_text("previous\n")
        result, events = self.run_script(
            "deploy", "candidate", failures={"candidate:migrate": 43, "previous:schema-drift": 1}
        )
        self.assertEqual(result.returncode, 43, result.stderr)
        self.assertIn("Database compatibility with previous could not be verified", result.stderr)
        self.assertIn("previous:schema-check", events)
        self.assertIn("previous:schema-drift", events)
        self.assertNotIn("previous:start", events)
        self.assertEqual(MARKER.read_text(), "previous\n")

    def test_incompatible_schema_blocks_recovery_after_refund_bootstrap_failure(self):
        MARKER.write_text("previous\n")
        result, events = self.run_script(
            "deploy",
            "candidate",
            failures={"candidate:refund-bootstrap": 76, "previous:schema-check": 1},
        )
        self.assertEqual(result.returncode, 76, result.stderr)
        self.assertIn("Database compatibility with previous could not be verified", result.stderr)
        self.assertNotIn("previous:start", events)
        self.assertNotIn("previous:migrate", events)
        self.assertEqual(MARKER.read_text(), "previous\n")

    def test_candidate_readiness_failure_preserves_marker_and_recovers(self):
        MARKER.write_text("previous\n")
        result, events = self.run_script(
            "deploy", "candidate", failures={"candidate:ready-gateway": 1}
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("application startup and readiness after migration began", result.stderr)
        self.assertLess(events.index("previous:schema-check"), events.index("previous:start"))
        self.assertIn("previous:ready-refund-agent", events)
        self.assertEqual(MARKER.read_text(), "previous\n")

    def test_failed_first_deployment_has_no_previous_release_to_restart(self):
        result, events = self.run_script("deploy", "candidate", failures={"candidate:migrate": 81})
        self.assertEqual(result.returncode, 81, result.stderr)
        self.assertIn("There is no successful release to recover", result.stderr)
        self.assertIn("release.sh status candidate", result.stderr)
        self.assertNotIn("candidate:start", events)
        self.assertFalse(MARKER.exists())

    def test_first_deployment_verifies_post_bootstrap_archive_before_release(self):
        result, events = self.run_script("deploy", "candidate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events.count("candidate:backup"), 2)
        self.assertLess(
            events.index("candidate:refund-bootstrap"), events.index("candidate:archive-read")
        )
        self.assertLess(events.index("candidate:archive-read"), events.index("candidate:start"))
        self.assertEqual(MARKER.read_text(), "candidate\n")
        self.assertIn(f"REFUND_TEAM_API_KEY={REFUND_KEY}\n", ENV_FILE.read_text())
        self.assertEqual(ENV_FILE.stat().st_mode & 0o777, 0o600)
        (archive,) = BACKUPS.glob("tomato-post-bootstrap-*.dump")
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)

    def test_post_bootstrap_archive_failure_prevents_first_release(self):
        result, events = self.run_script(
            "deploy", "candidate", failures={"candidate:archive-read": 77}
        )
        self.assertEqual(result.returncode, 77, result.stderr)
        self.assertFalse(list(BACKUPS.glob("tomato-post-bootstrap-*.dump")))
        self.assertFalse(MARKER.exists())
        self.assertNotIn("candidate:start", events)

    def test_subsequent_deployment_keeps_pre_migration_backup(self):
        MARKER.write_text("previous\n")
        result, events = self.run_script("deploy", "candidate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events.count("candidate:backup"), 1)
        self.assertLess(events.index("candidate:backup"), events.index("candidate:migrate"))
        self.assertEqual(MARKER.read_text(), "candidate\n")

    def test_all_gateway_update_actions_validate_production_settings_before_stop(self):
        MARKER.write_text("previous\n")
        for action, tag in (
            ("deploy", "candidate"),
            ("rollback", "candidate"),
            ("refresh-gateway", "previous"),
        ):
            with self.subTest(action=action):
                result, events = self.run_script(
                    action, tag, failures={f"{tag}:gateway-settings": 1}
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"{tag}:gateway-settings", events)
                self.assertNotIn(f"{tag}:stop", events)
                self.assertNotIn(f"{tag}:start", events)
                self.assertEqual(MARKER.read_text(), "previous\n")

    def test_healthy_edge_does_not_mask_any_unready_backend(self):
        MARKER.write_text("previous\n")
        for service in ("gateway", "control", "refund-agent"):
            with self.subTest(service=service):
                result, events = self.run_script(
                    "verify", failures={f"previous:ready-{service}": 1}
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"Application readiness failed for {service}", result.stderr)
                self.assertIn("edge-liveness", events)

    def test_https_operator_check_requires_private_application_readiness(self):
        MARKER.write_text("previous\n")
        result, events = self.run_script(
            "check", "8.8.4.4", script="https.sh", failures={"previous:ready-gateway": 1}
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Application readiness failed for gateway", result.stderr)
        self.assertIn("https-liveness", events)
        self.assertIn("previous:ready-gateway", events)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fake"]:
        sys.exit(fake_command(sys.argv[2], sys.argv[3:]))
    if (
        not Path("/.dockerenv").exists()
        or os.geteuid()
        or Path("/var/run/docker.sock").exists()
        or STATE.exists()
        or BACKUPS.exists()
    ):
        sys.exit("Run in a disposable root Linux container with no Docker socket or state mounts.")
    unittest.main()
