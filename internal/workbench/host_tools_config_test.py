"""Temporary fixtures only; never inspect the actual user's home."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("host_tools_config", Path(__file__).with_name("host_tools_config.py"))
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)

ENTRY = {"type": "http", "url": "http://127.0.0.1:18962/", "headers": {"Authorization": "Bearer t"}}


def ours(current):
    return isinstance(current, dict) and current.get("url") == ENTRY["url"]


class HostToolsConfigTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)

    def test_every_profile_is_found(self):
        account = self.home / ".local/share/cage/claude-accounts/work/config"
        account.mkdir(parents=True)
        desktop_code = self.home / ".local/share/desktop-profiles/0123456789abcdef01234567/code"
        desktop_code.mkdir(parents=True)
        self.assertEqual(
            config.profile_files(self.home),
            [self.home / ".claude.json", account / ".claude.json", desktop_code / ".claude.json"],
        )

    def test_entry_is_added_beside_existing_settings(self):
        path = self.home / ".claude.json"
        path.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}))
        path.chmod(0o640)
        self.assertTrue(config.add_server(path, "computer", ENTRY, ours))
        data = json.loads(path.read_text())
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["mcpServers"], {"other": {"command": "x"}, "computer": ENTRY})
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_missing_file_is_created_private(self):
        path = self.home / ".claude.json"
        self.assertTrue(config.add_server(path, "computer", ENTRY, ours))
        self.assertEqual(json.loads(path.read_text()), {"mcpServers": {"computer": ENTRY}})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_unchanged_entry_is_not_rewritten(self):
        path = self.home / ".claude.json"
        config.add_server(path, "computer", ENTRY, ours)
        before = path.stat().st_ino
        self.assertFalse(config.add_server(path, "computer", ENTRY, ours))
        self.assertEqual(path.stat().st_ino, before)

    def test_new_token_replaces_the_old_entry(self):
        path = self.home / ".claude.json"
        config.add_server(path, "computer", ENTRY, ours)
        newer = dict(ENTRY, headers={"Authorization": "Bearer u"})
        self.assertTrue(config.add_server(path, "computer", newer, ours))
        self.assertEqual(json.loads(path.read_text())["mcpServers"]["computer"], newer)

    def test_the_users_own_server_of_that_name_is_kept(self):
        path = self.home / ".claude.json"
        own = {"type": "http", "url": "https://example.com/mcp"}
        path.write_text(json.dumps({"mcpServers": {"computer": own}}))
        self.assertFalse(config.add_server(path, "computer", ENTRY, ours))
        self.assertEqual(json.loads(path.read_text())["mcpServers"]["computer"], own)

    def test_unreadable_file_is_left_alone(self):
        path = self.home / ".claude.json"
        path.write_text("{not json")
        self.assertFalse(config.add_server(path, "computer", ENTRY, ours))
        self.assertEqual(path.read_text(), "{not json")
        self.assertEqual([p.name for p in self.home.iterdir()], [".claude.json"])

    def test_desktop_app_gets_a_relay_and_keeps_its_preferences(self):
        desktop = self.home / ".config/Claude"
        desktop.mkdir(parents=True)
        (desktop / "claude_desktop_config.json").write_text(json.dumps({"preferences": {"sidebarMode": "x"}}))
        config.configure(self.home, "computer", ENTRY, "# relay\n")
        config.configure(self.home, "computer", ENTRY, "# relay\n")
        program = self.home / ".local/share/mcp-relay/relay.py"
        endpoint = self.home / ".config/mcp-relay/computer.json"
        self.assertEqual(program.read_text(), "# relay\n")
        self.assertEqual(json.loads(endpoint.read_text()), {"url": ENTRY["url"], "headers": ENTRY["headers"]})
        self.assertEqual(endpoint.stat().st_mode & 0o777, 0o600)
        data = json.loads((desktop / "claude_desktop_config.json").read_text())
        self.assertEqual(data["preferences"], {"sidebarMode": "x"})
        self.assertEqual(data["mcpServers"]["computer"], {"command": "/usr/bin/python3", "args": [str(program), str(endpoint)]})
        self.assertNotIn("Bearer", (desktop / "claude_desktop_config.json").read_text())

    def test_without_the_desktop_app_nothing_is_installed_for_it(self):
        config.configure(self.home, "computer", ENTRY, "# relay\n")
        self.assertFalse((self.home / ".config").exists())
        self.assertFalse((self.home / ".local/share/mcp-relay").exists())
        self.assertIn("computer", json.loads((self.home / ".claude.json").read_text())["mcpServers"])

    def test_removal_takes_back_only_what_was_added(self):
        desktop = self.home / ".config/Claude"
        desktop.mkdir(parents=True)
        (desktop / "claude_desktop_config.json").write_text(json.dumps({"preferences": {"a": 1}}))
        code = self.home / ".claude.json"
        code.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}))
        config.configure(self.home, "computer", ENTRY, "# relay\n")
        config.unconfigure(self.home, "computer", ENTRY)
        self.assertEqual(json.loads(code.read_text()), {"theme": "dark", "mcpServers": {"other": {"command": "x"}}})
        self.assertEqual(json.loads((desktop / "claude_desktop_config.json").read_text()), {"preferences": {"a": 1}})
        self.assertFalse((self.home / ".config/mcp-relay").exists())
        self.assertFalse((self.home / ".local/share/mcp-relay").exists())

    def test_removal_keeps_the_users_own_server_of_that_name(self):
        code = self.home / ".claude.json"
        own = {"type": "http", "url": "https://example.com/mcp"}
        code.write_text(json.dumps({"mcpServers": {"computer": own}}))
        config.unconfigure(self.home, "computer", ENTRY)
        self.assertEqual(json.loads(code.read_text())["mcpServers"]["computer"], own)

    def test_numbered_desktop_profiles_are_configured_and_cleaned(self):
        default_desktop = self.home / ".config/Claude"
        default_desktop.mkdir(parents=True)
        first = self.home / ".local/share/desktop-profiles/0123456789abcdef01234567/data"
        second = self.home / ".local/share/desktop-profiles/fedcba9876543210fedcba98/data"
        first_code = first.parent / "code"
        first.mkdir(parents=True)
        second.mkdir(parents=True)
        first_code.mkdir(parents=True)
        (first / "claude_desktop_config.json").write_text(json.dumps({"preferences": {"sidebarMode": "chat"}}))
        own_desktop = {"command": "/usr/local/bin/custom"}
        (second / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {"computer": own_desktop}}))

        config.configure(self.home, "computer", ENTRY, "# relay\n")
        program = self.home / ".local/share/mcp-relay/relay.py"
        endpoint = self.home / ".config/mcp-relay/computer.json"
        expected_relay = {"command": "/usr/bin/python3", "args": [str(program), str(endpoint)]}
        self.assertEqual(json.loads((default_desktop / "claude_desktop_config.json").read_text())["mcpServers"]["computer"], expected_relay)
        first_data = json.loads((first / "claude_desktop_config.json").read_text())
        self.assertEqual(first_data["preferences"], {"sidebarMode": "chat"})
        self.assertEqual(first_data["mcpServers"]["computer"], expected_relay)
        self.assertEqual(json.loads((second / "claude_desktop_config.json").read_text())["mcpServers"]["computer"], own_desktop)
        self.assertEqual(json.loads((first_code / ".claude.json").read_text())["mcpServers"]["computer"], ENTRY)

        config.unconfigure(self.home, "computer", ENTRY)
        self.assertEqual(json.loads((first / "claude_desktop_config.json").read_text()), {"preferences": {"sidebarMode": "chat"}})
        self.assertEqual(json.loads((second / "claude_desktop_config.json").read_text())["mcpServers"]["computer"], own_desktop)
        self.assertEqual(json.loads((first_code / ".claude.json").read_text()), {})
        self.assertFalse((self.home / ".config/mcp-relay").exists())
        self.assertFalse((self.home / ".local/share/mcp-relay").exists())

    def test_numbered_desktop_alone_installs_relay(self):
        numbered = self.home / ".local/share/desktop-profiles/0123456789abcdef01234567/data"
        numbered.mkdir(parents=True)
        config.configure(self.home, "computer", ENTRY, "# relay\n")
        program = self.home / ".local/share/mcp-relay/relay.py"
        endpoint = self.home / ".config/mcp-relay/computer.json"
        self.assertTrue(program.is_file())
        self.assertTrue(endpoint.is_file())
        self.assertEqual(
            json.loads((numbered / "claude_desktop_config.json").read_text())["mcpServers"]["computer"],
            {"command": "/usr/bin/python3", "args": [str(program), str(endpoint)]},
        )
        self.assertFalse((self.home / ".config/Claude").exists())

    def test_host_mode_denies_guest_bash_and_restores_cleanly(self):
        default_settings = self.home / ".claude/settings.json"
        default_settings.parent.mkdir(parents=True)
        default_settings.write_text(json.dumps({"theme": "dark", "permissions": {"deny": ["WebFetch"]}}))

        account = self.home / ".local/share/cage/claude-accounts/work/config"
        account.mkdir(parents=True)
        # User already denied Bash in this account: turning host mode off must keep it.
        (account / "settings.json").write_text(json.dumps({"permissions": {"deny": ["Bash"]}}))

        desktop_code = self.home / ".local/share/desktop-profiles/0123456789abcdef01234567/code"
        desktop_code.mkdir(parents=True)

        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)

        self.assertEqual(
            json.loads(default_settings.read_text()),
            {"theme": "dark", "permissions": {"deny": ["WebFetch", "Bash"]}},
        )
        self.assertEqual(
            json.loads((account / "settings.json").read_text()),
            {"permissions": {"deny": ["Bash"]}},
        )
        self.assertEqual(
            json.loads((desktop_code / "settings.json").read_text()),
            {"permissions": {"deny": ["Bash"]}},
        )

        # Turning off commands plugin (host_mode=False) while keeping MCP removes
        # only the Bash deny rules we added.
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=False)
        self.assertEqual(
            json.loads(default_settings.read_text()),
            {"theme": "dark", "permissions": {"deny": ["WebFetch"]}},
        )
        self.assertEqual(
            json.loads((account / "settings.json").read_text()),
            {"permissions": {"deny": ["Bash"]}},
        )
        self.assertEqual(json.loads((desktop_code / "settings.json").read_text()), {})
        self.assertFalse((self.home / ".config/mcp-relay/host-mode.json").exists())

        # Re-enable then unconfigure completely removes both MCP and managed Bash deny.
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        config.unconfigure(self.home, "computer", ENTRY)
        self.assertEqual(
            json.loads(default_settings.read_text()),
            {"theme": "dark", "permissions": {"deny": ["WebFetch"]}},
        )
        self.assertEqual(
            json.loads((account / "settings.json").read_text()),
            {"permissions": {"deny": ["Bash"]}},
        )
        self.assertFalse((self.home / ".config/mcp-relay").exists())

    def write_settings(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def deny(self, path):
        return json.loads(path.read_text()).get("permissions", {}).get("deny")

    def state(self):
        path = self.home / ".config/mcp-relay/host-mode.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_keep_guest_bash_round_trips_without_touching_the_users_rules(self):
        default_settings = self.home / ".claude/settings.json"
        self.write_settings(default_settings, {"permissions": {"deny": ["WebFetch", "Bash(rm:*)"]}})
        work = self.home / ".local/share/cage/claude-accounts/work/config/settings.json"
        # Present before host mode was ever turned on.
        self.write_settings(work, {"permissions": {"deny": ["Bash"]}})
        home_account = self.home / ".local/share/cage/claude-accounts/home/config/settings.json"
        self.write_settings(home_account, {"model": "x"})

        for _ in range(2):
            config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
            self.assertEqual(self.deny(default_settings), ["WebFetch", "Bash(rm:*)", "Bash"])
            self.assertEqual(self.deny(home_account), ["Bash"])
            self.assertEqual(self.deny(work), ["Bash"])
            self.assertEqual(self.state()["managed"], sorted([str(default_settings), str(home_account)]))

            config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
            self.assertEqual(self.deny(default_settings), ["WebFetch", "Bash(rm:*)"])
            self.assertEqual(json.loads(home_account.read_text()), {"model": "x"})
            self.assertEqual(self.deny(work), ["Bash"])
            self.assertIsNone(self.state())
            # Repeated refreshes with the switch on change nothing.
            config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
            self.assertEqual(self.deny(default_settings), ["WebFetch", "Bash(rm:*)"])
            self.assertEqual(self.deny(work), ["Bash"])

    def test_a_bash_deny_the_user_adds_later_is_kept(self):
        default_settings = self.home / ".claude/settings.json"
        work = self.home / ".local/share/cage/claude-accounts/work/config/settings.json"
        self.write_settings(work, {})
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
        self.assertIsNone(self.deny(work))
        # The user then denies Bash in one account themselves.
        self.write_settings(work, {"permissions": {"deny": ["Bash"]}})
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        self.assertEqual(self.state()["managed"], [str(default_settings)])
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
        self.assertEqual(self.deny(work), ["Bash"])
        self.assertIsNone(self.deny(default_settings))
        # Turning the commands plugin off, or removing the tools, keeps it too.
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=False)
        self.assertEqual(self.deny(work), ["Bash"])
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        config.unconfigure(self.home, "computer", ENTRY)
        self.assertEqual(self.deny(work), ["Bash"])
        self.assertIsNone(self.deny(default_settings))

    def test_rules_the_user_adds_beside_ours_survive_its_removal(self):
        default_settings = self.home / ".claude/settings.json"
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        data = json.loads(default_settings.read_text())
        data["permissions"]["deny"] = ["Read(./.env)", "Bash", "Bash(curl:*)"]
        data["permissions"]["allow"] = ["Bash(ls:*)"]
        default_settings.write_text(json.dumps(data))
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
        self.assertEqual(
            json.loads(default_settings.read_text()),
            {"permissions": {"deny": ["Read(./.env)", "Bash(curl:*)"], "allow": ["Bash(ls:*)"]}},
        )

    def test_record_from_an_older_version_is_honoured_and_upgraded(self):
        default_settings = self.home / ".claude/settings.json"
        work = self.home / ".local/share/cage/claude-accounts/work/config/settings.json"
        self.write_settings(default_settings, {"permissions": {"deny": ["WebFetch", "Bash"]}})
        self.write_settings(work, {"permissions": {"deny": ["Bash"]}})
        state = self.home / ".config/mcp-relay/host-mode.json"
        state.parent.mkdir(parents=True)
        # As written by earlier versions: no version, only the default profile.
        state.write_text(json.dumps({"managed": [str(default_settings)]}))

        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        self.assertEqual(self.state(), {"version": 2, "managed": [str(default_settings)]})
        self.assertEqual(self.deny(default_settings), ["WebFetch", "Bash"])

        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
        self.assertEqual(self.deny(default_settings), ["WebFetch"])
        self.assertEqual(self.deny(work), ["Bash"])

    def test_older_record_alone_is_enough_to_take_back_the_rule(self):
        default_settings = self.home / ".claude/settings.json"
        self.write_settings(default_settings, {"permissions": {"deny": ["Bash"]}})
        state = self.home / ".config/mcp-relay/host-mode.json"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"managed": [str(default_settings), 7, ""]}))
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
        self.assertEqual(json.loads(default_settings.read_text()), {})
        self.assertFalse(state.exists())

    def test_a_file_unreadable_for_now_stays_on_record(self):
        default_settings = self.home / ".claude/settings.json"
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        text = default_settings.read_text()
        default_settings.write_text("{half")
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
        self.assertEqual(default_settings.read_text(), "{half")
        self.assertEqual(self.state()["managed"], [str(default_settings)])
        default_settings.write_text(text)
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True, keep_guest_bash=True)
        self.assertEqual(json.loads(default_settings.read_text()), {})
        self.assertIsNone(self.state())

    def test_a_removed_profile_is_dropped_from_the_record(self):
        default_settings = self.home / ".claude/settings.json"
        work = self.home / ".local/share/cage/claude-accounts/work/config/settings.json"
        self.write_settings(work, {})
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        self.assertEqual(self.state()["managed"], sorted([str(default_settings), str(work)]))
        shutil.rmtree(work.parent.parent)
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=True)
        self.assertEqual(self.state()["managed"], [str(default_settings)])

    def test_keep_guest_bash_without_host_mode_changes_nothing(self):
        work = self.home / ".local/share/cage/claude-accounts/work/config/settings.json"
        self.write_settings(work, {"permissions": {"deny": ["Bash"]}})
        config.configure(self.home, "computer", ENTRY, "# relay\n", host_mode=False, keep_guest_bash=True)
        self.assertEqual(self.deny(work), ["Bash"])
        self.assertFalse((self.home / ".claude/settings.json").exists())


if __name__ == "__main__":
    unittest.main()
