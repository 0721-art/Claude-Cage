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


def profile_files(home):
    files = [home / ".claude.json"]
    accounts = home / ".local/share/cage/claude-accounts"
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
    accounts = home / ".local/share/cage/claude-accounts"
    files += [d / "settings.json" for d in sorted(accounts.glob("*/config")) if d.is_dir()]
    desktops = home / ".local/share/desktop-profiles"
    files += [d / "settings.json" for d in sorted(desktops.glob("*/code")) if d.is_dir()]
    return files


def host_mode_state_file(home):
    return home / ".config/mcp-relay/host-mode.json"


# The record of which settings files hold a Bash deny rule written here. Older
# versions wrote {"managed": [...]} without a version; it reads the same.
HOST_MODE_STATE_VERSION = 2


def read_managed_bash_paths(state_path):
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("managed"), list):
        return []
    return [p for p in data["managed"] if isinstance(p, str) and p]


def write_managed_bash_paths(state_path, managed):
    """Keeps the record, or removes it once nothing is recorded."""
    if managed:
        data = {"version": HOST_MODE_STATE_VERSION, "managed": sorted(managed)}
        write_private(state_path, json.dumps(data, indent=2), 0o600)
        return
    try:
        state_path.unlink()
    except FileNotFoundError:
        pass
    try:
        state_path.parent.rmdir()
    except OSError:
        pass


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
    """Removes the 'Bash' rule written here from permissions.deny.

    Only the one rule this script appended is taken out; any other rule the
    user keeps, including a second plain 'Bash', stays. Returns False when the
    file could not be read right now, so the caller keeps it on record and
    tries again later; True once nothing of ours is left in it.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True
    except ValueError:
        # The client may be part-way through rewriting it.
        return False
    except OSError:
        return False
    if not isinstance(data, dict):
        return True
    perms = data.get("permissions")
    if not isinstance(perms, dict):
        return True
    deny = perms.get("deny")
    if not isinstance(deny, list) or "Bash" not in deny:
        return True
    last = len(deny) - 1 - deny[::-1].index("Bash")
    new_deny = deny[:last] + deny[last + 1:]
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
    try:
        mode = path.stat().st_mode & 0o777
        write_private(path, json.dumps(data, indent=2), mode)
    except OSError:
        return False
    return True


def sync_host_mode(home, enabled):
    """Adds, or takes back, the Bash deny rule host mode needs.

    enabled is True while host mode routes shell work to the host and the user
    has not chosen to keep the environment's Bash. Only rules recorded as
    written here are ever taken back: a Bash deny the user had before, or adds
    later to a file where none of ours is, is left as it is.
    """
    state_path = host_mode_state_file(home)
    previous = set(read_managed_bash_paths(state_path))
    if enabled:
        managed = set()
        current = {str(path) for path in settings_files(home)}
        for path in settings_files(home):
            key = str(path)
            owned, _ = add_bash_deny(path, key in previous)
            if owned:
                managed.add(key)
        # A recorded file of a profile no longer found keeps its record while
        # it exists, so the rule can still be taken back.
        managed |= {raw for raw in previous - current if Path(raw).exists()}
        # Unchanged records are not rewritten; an older record gains a version.
        write_managed_bash_paths(state_path, managed)
        return
    # Files that could not be read now stay on record for the next run.
    remaining = {raw for raw in previous if not remove_bash_deny(Path(raw))}
    write_managed_bash_paths(state_path, remaining)


def configure(home, name, entry, relay, host_mode=False, keep_guest_bash=False):
    for file in profile_files(home):
        add_server(file, name, entry, lambda current: isinstance(current, dict) and current.get("url") == entry["url"])
    sync_host_mode(home, host_mode and not keep_guest_bash)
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
        configure(Path.home(), sys.argv[1], json.loads(ENTRY), RELAY,  # noqa: F821
                  bool(globals().get("HOST_MODE", False)), bool(globals().get("KEEP_GUEST_BASH", False)))
