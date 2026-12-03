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
    except (FileNotFoundError, ValueError):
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


def settings_files(home):
    files = [home / ".claude" / "settings.json"]
    accounts = data_root(home) / "claude-accounts"
    files += [d / "settings.json" for d in sorted(accounts.glob("*/config")) if d.is_dir()]
    desktops = home / ".local/share/desktop-profiles"
    files += [d / "settings.json" for d in sorted(desktops.glob("*/code")) if d.is_dir()]
    return files


def host_mode_state_file(home):
    return home / ".config/mcp-relay/host-mode.json"


def read_managed_bash_paths(state_path):
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("managed"), list):
        return []
    return [p for p in data["managed"] if isinstance(p, str) and p]


def add_bash_deny(path, already_managed):
    """Adds 'Bash' to permissions.deny unless the user already configured it.

    Returns (owned_by_us, changed).
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except ValueError:
        return already_managed, False
    if not isinstance(data, dict):
        return already_managed, False
    perms = data.get("permissions")
    if perms is None:
        perms = {}
    if not isinstance(perms, dict):
        return already_managed, False
    deny = perms.get("deny")
    if deny is None:
        deny = []
    if not isinstance(deny, list):
        return already_managed, False
    if "Bash" in deny:
        return already_managed, False
    deny = list(deny) + ["Bash"]
    perms = dict(perms)
    perms["deny"] = deny
    data = dict(data)
    data["permissions"] = perms
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    return True, write_private(path, json.dumps(data, indent=2), mode)


def remove_bash_deny(path):
    """Removes 'Bash' from permissions.deny for a file previously updated by us."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    perms = data.get("permissions")
    if not isinstance(perms, dict):
        return False
    deny = perms.get("deny")
    if not isinstance(deny, list) or "Bash" not in deny:
        return False
    new_deny = [item for item in deny if item != "Bash"]
    perms = dict(perms)
    if new_deny:
        perms["deny"] = new_deny
    else:
        perms.pop("deny", None)
    data = dict(data)
    if perms:
        data["permissions"] = perms
    else:
        data.pop("permissions", None)
    mode = path.stat().st_mode & 0o777
    return write_private(path, json.dumps(data, indent=2), mode)


def sync_host_mode(home, enabled):
    state_path = host_mode_state_file(home)
    previous = set(read_managed_bash_paths(state_path))
    if enabled:
        managed = set(previous)
        for path in settings_files(home):
            key = str(path)
            owned, _ = add_bash_deny(path, key in previous)
            if owned:
                managed.add(key)
        if managed:
            write_private(state_path, json.dumps({"managed": sorted(managed)}, indent=2), 0o600)
        return
    for raw in sorted(previous):
        remove_bash_deny(Path(raw))
    try:
        state_path.unlink()
    except FileNotFoundError:
        pass
    try:
        state_path.parent.rmdir()
    except OSError:
        pass


def configure(home, name, entry, relay, host_mode=False):
    for file in profile_files(home):
        add_server(file, name, entry, lambda current: isinstance(current, dict) and current.get("url") == entry["url"])
    sync_host_mode(home, host_mode)
    desktops = desktop_config_dirs(home)
    if not desktops:
        return
    program, endpoint = relay_files(home, name)
    write_private(program, relay)
    write_private(endpoint, json.dumps({"url": entry["url"], "headers": entry.get("headers", {})}))
    local = {"command": "/usr/bin/python3", "args": [str(program), str(endpoint)]}
    for desktop in desktops:
        add_server(desktop / "claude_desktop_config.json", name, local, lambda current: isinstance(current, dict) and current.get("args") == local["args"])


def unconfigure(home, name, entry):
    """Takes back what configure wrote, leaving the user's own servers."""
    for file in profile_files(home):
        remove_server(file, name, lambda current: isinstance(current, dict) and current.get("url") == entry["url"])
    sync_host_mode(home, False)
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
        configure(Path.home(), sys.argv[1], json.loads(ENTRY), RELAY, bool(globals().get("HOST_MODE", False)))  # noqa: F821
