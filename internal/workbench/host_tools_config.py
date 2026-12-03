# Adds one MCP server to every Claude client of this user: Claude Code reads
# it over HTTP, the desktop app starts a small relay program instead.
# ENTRY and RELAY (JSON strings) are defined by the lines placed before this
# script; the server's name is the first argument and "add" or "remove" the
# second.
import json
import os
import sys
import tempfile
from pathlib import Path


def data_root(home):
    # Environments whose components predate the current names keep the data
    # under the former one until their next update moves it.
    current = home / ".local/share/workbench"
    former = home / ".local/share/cage"
    return former if not os.path.lexists(current) and former.is_dir() else current


def profile_files(home):
    files = [home / ".claude.json"]
    accounts = data_root(home) / "claude-accounts"
    files += [d / ".claude.json" for d in sorted(accounts.glob("*/config")) if d.is_dir()]
    desktops = home / ".local/share/desktop-profiles"
    files += [d / ".claude.json" for d in sorted(desktops.glob("*/code")) if d.is_dir()]
    return files


def desktop_config_dirs(home):
    dirs = []
    default = home / ".config/Claude"
    if default.is_dir():
        dirs.append(default)
    desktops = home / ".local/share/desktop-profiles"
    dirs += [d for d in sorted(desktops.glob("*/data")) if d.is_dir()]
    return dirs


def write_private(path, text, mode=0o600):
    """Replaces path in one step; returns whether its content changed."""
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except (FileNotFoundError, ValueError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as output:
            output.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    return True


def add_server(path, name, entry, ours):
    """Adds the entry to a client's configuration; returns whether it wrote.

    ours tells whether an existing entry of this name is one written here, as
    opposed to the user's own server, which is kept.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except ValueError:
        # The client may be part-way through rewriting it; the next start retries.
        return False
    if not isinstance(data, dict):
        return False
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    current = servers.get(name)
    if current == entry or (current is not None and not ours(current)):
        return False
    servers[name] = entry
    data["mcpServers"] = servers
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    return write_private(path, json.dumps(data, indent=2), mode)


def remove_server(path, name, ours):
    """Removes the entry written here from a client's configuration."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict) or name not in servers or not ours(servers[name]):
        return False
    del servers[name]
    if not servers:
        del data["mcpServers"]
    return write_private(path, json.dumps(data, indent=2), path.stat().st_mode & 0o777)


def relay_files(home, name):
    return home / ".local/share/mcp-relay/relay.py", home / ".config/mcp-relay" / (name + ".json")


def host_mode_state_file(home):
    return home / ".config/mcp-relay/host-mode.json"


def read_managed_rules(state_path):
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    # v0.2.4 recorded only the settings files where it added the Bash deny.
    rules = {path: {"deny": ["Bash"]} for path in state.get("managed", []) if isinstance(path, str) and path}
    rules.update(state.get("rules", {}))
    return rules


def save_managed_rules(path, rules):
    if rules:
        write_private(path, json.dumps({"rules": rules}, sort_keys=True))
    else:
        path.unlink(missing_ok=True)


def update_rules(path, desired, records, state_path):
    key = str(path)
    previous = records.get(key, {})
    if not desired and not previous:
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except ValueError:
        if previous:
            raise ValueError("Client settings are being written; retry permission cleanup") from None
        return
    permissions = data.get("permissions", {}) if isinstance(data, dict) else None
    if not isinstance(permissions, dict):
        if previous:
            raise ValueError("Cannot clean up invalid client permissions")
        return
    permissions = dict(permissions)
    owned = {}
    pending = {}
    for kind in ("allow", "deny"):
        current = permissions.get(kind, [])
        if not isinstance(current, list):
            if previous:
                raise ValueError("Cannot clean up invalid client permission rules")
            return
        wanted = desired.get(kind, [])
        prior = previous.get(kind, [])
        added = [rule for rule in wanted if rule not in current or rule in prior]
        if added:
            owned[kind] = added
        values = list(current)
        retained = set(prior)
        for rule in prior:
            if rule not in wanted and rule in values:
                values.remove(rule)
                if rule in values:
                    # A second copy belongs to the user. Relinquish ownership
                    # before writing so a retried revoke cannot remove it.
                    retained.discard(rule)
        if retained or added:
            pending[kind] = sorted(retained.union(added))
        values.extend(rule for rule in wanted if rule not in values)
        if values != current:
            if values:
                permissions[kind] = values
            else:
                permissions.pop(kind, None)

    if permissions != data.get("permissions", {}):
        # Journal new entries before writing settings. Keep ownership of removals
        # until settings are replaced so an interrupted revoke can be retried.
        if pending != previous:
            records[key] = pending
            save_managed_rules(state_path, records)
        if permissions:
            data["permissions"] = permissions
        else:
            data.pop("permissions", None)
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
        write_private(path, json.dumps(data, indent=2), mode)
    if owned:
        records[key] = owned
    else:
        records.pop(key, None)


def configured_server(path, name, expected):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return isinstance(servers, dict) and servers.get(name) == expected


def sync_host_mode(home, name, entry, enabled, desktop_entry=None, keep_guest_bash=False):
    state_path = host_mode_state_file(home)
    records = read_managed_rules(state_path)
    for profile in profile_files(home):
        is_default = profile.parent == home
        settings = (home / ".claude" if is_default else profile.parent) / "settings.json"
        # Pre-migration journals name the same account settings through the
        # former data directory. Claim those entries only for the same folder.
        current = home / ".local/share/workbench"
        if settings.is_relative_to(current):
            former = home / ".local/share/cage" / settings.relative_to(current)
            if str(former) in records and former.parent.is_dir() and former.parent.samefile(settings.parent):
                owned = records.setdefault(str(settings), {})
                for kind, rules in records.pop(str(former)).items():
                    owned[kind] = list(dict.fromkeys(owned.get(kind, []) + rules))
        desktop = None
        if is_default:
            desktop = home / ".config/Claude"
        elif profile.parent.name == "code":
            desktop = profile.parent.parent / "data"
        desired = {}
        if enabled and configured_server(profile, name, entry):
            desired["deny"] = [] if keep_guest_bash else ["Bash"]
            # Desktop and Code may share a settings file. A user's own server
            # named "computer" must never inherit the built-in tool approvals.
            if (desktop is None or not desktop.is_dir() or
                    configured_server(desktop / "claude_desktop_config.json", name, desktop_entry)):
                desired["deny"].append("mcp__terminal__run_in_terminal")
        update_rules(settings, desired, records, state_path)
    save_managed_rules(state_path, {p: rules for p, rules in records.items() if Path(p).is_file()})


def configure(home, name, entry, relay, host_mode=False, keep_guest_bash=False):
    for file in profile_files(home):
        add_server(file, name, entry, lambda current: isinstance(current, dict) and current.get("url") == entry["url"])
    desktops = desktop_config_dirs(home)
    program, endpoint = relay_files(home, name)
    local = {"command": "/usr/bin/python3", "args": [str(program), str(endpoint)]}
    if desktops:
        write_private(program, relay)
        write_private(endpoint, json.dumps({"url": entry["url"], "headers": entry.get("headers", {})}))
        for desktop in desktops:
            add_server(desktop / "claude_desktop_config.json", name, local, lambda current: isinstance(current, dict) and current.get("args") == local["args"])
    sync_host_mode(home, name, entry, host_mode, local, keep_guest_bash)


def unconfigure(home, name, entry):
    """Takes back what configure wrote, leaving the user's own servers."""
    for file in profile_files(home):
        remove_server(file, name, lambda current: isinstance(current, dict) and current.get("url") == entry["url"])
    sync_host_mode(home, name, entry, False)
    program, endpoint = relay_files(home, name)
    args = [str(program), str(endpoint)]
    for desktop in desktop_config_dirs(home):
        remove_server(desktop / "claude_desktop_config.json", name, lambda current: isinstance(current, dict) and current.get("args") == args)
    # The endpoint file holds the token; the relay program has no other user.
    for file in (endpoint, program):
        try:
            file.unlink()
        except FileNotFoundError:
            pass
    for directory in (endpoint.parent, program.parent):
        try:
            directory.rmdir()
        except OSError:
            pass


if __name__ == "__main__":
    if sys.argv[2] == "remove":
        unconfigure(Path.home(), sys.argv[1], json.loads(ENTRY))  # noqa: F821
    else:
        configure(Path.home(), sys.argv[1], json.loads(ENTRY), RELAY, bool(globals().get("HOST_MODE", False)),
                  bool(globals().get("KEEP_GUEST_BASH", False)))  # noqa: F821
