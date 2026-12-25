#!/usr/bin/env python3
"""LiveNiro Keeper: keeps a LiveNiro Run live launcher up on your own machine.

Every minute it looks at the machine (Docker, the launcher, the public tunnel, disk,
live sessions), decides what is wrong, fixes it, and checks the fix worked. Each
decision is written to a log, so `liveniro-keeper status` can tell you what happened.

    liveniro-keeper run      the loop (what the systemd service runs)
    liveniro-keeper check    one round, printed, without fixing anything
    liveniro-keeper status   the last round and the last things it did
    liveniro-keeper hold     start the services and stay attached (keeps WSL running)

Settings come from the environment (/etc/liveniro-keeper.env); see DEFAULTS.
Standard library only.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from collections import deque
from datetime import datetime, timezone

DEFAULTS = {
    "LIVENIRO_DIR": "",                 # your LiveNiro checkout (launcher.py is in live/)
    "LIVE_PORT": "8080",                # the launcher's port
    "PUBLIC_URL": "",                   # e.g. https://your-pc.your-tailnet.ts.net
    "LIVE_IMAGE": "ghcr.io/kairo-2081/liveniro-live:latest",
    "LIVE_TIMEOUT": "600",
    "LIVE_BUILD_TIMEOUT": "900",
    "KEEPER_EVERY": "60",               # seconds between rounds
    "KEEPER_UPDATE_AT": "04:00",        # daily update time (local), when nobody is playing
    "KEEPER_MIN_FREE_GB": "8",          # below this, Docker leftovers are pruned
    "KEEPER_MAX_RESTARTS_PER_HOUR": "6",
    "KEEPER_PUBLIC_FAILS": "3",         # rounds the tunnel may fail before it is reopened
    "KEEPER_STATE_DIR": "/var/lib/liveniro-keeper",
    "KEEPER_LAUNCHER_UNIT": "liveniro-launcher",
}

LABEL = "label=liveniro.live=1"


def setting(name, env=None):
    env = os.environ if env is None else env
    return env.get(name, DEFAULTS[name])


def sh(*cmd, timeout=120):
    """Run a command; never raises. Returns (exit code, combined output)."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not installed"
    except subprocess.TimeoutExpired:
        return 124, f"{cmd[0]}: timed out after {timeout}s"


def http_ok(url, timeout=15):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "liveniro-keeper"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 400
    except Exception:
        return False


def parse_docker_time(s):
    """'2026-11-29T15:40:00.123456789Z' -> epoch seconds."""
    s = s.strip().replace("Z", "+00:00")
    if "." in s:
        head, rest = s.split(".", 1)
        tz = rest[next((i for i, c in enumerate(rest) if c in "+-"), len(rest)):]
        s = head + tz
    return datetime.fromisoformat(s).timestamp()


# ---------------------------------------------------------------- observe

def observe(run=sh, get=http_ok, now=time.time, env=None):
    """What the machine looks like right now. Pure data, no fixing."""
    port = setting("LIVE_PORT", env)
    public = setting("PUBLIC_URL", env).rstrip("/")
    obs = {"time": now()}
    code, _ = run("docker", "info", "--format", "{{.ServerVersion}}", timeout=30)
    obs["docker"] = code == 0
    code, out = run("systemctl", "is-active", setting("KEEPER_LAUNCHER_UNIT", env), timeout=15)
    state = out.strip().split("\n")[0].strip() if out else ""
    known = ("active", "inactive", "failed", "activating", "deactivating", "reloading")
    obs["launcher_service"] = state if state in known else "unknown"
    obs["local"] = get(f"http://127.0.0.1:{port}/healthz")
    obs["public"] = get(f"{public}/healthz", timeout=25) if public else None
    total, used, free = shutil.disk_usage("/")
    obs["free_gb"] = round(free / 1e9, 1)
    obs["sessions"] = []
    if obs["docker"]:
        code, ids = run("docker", "ps", "-aq", "--filter", LABEL, timeout=30)
        if code == 0 and ids.split():
            code, out = run("docker", "inspect", "-f", "{{.Name}} {{.State.Status}} {{.Created}}",
                            *ids.split(), timeout=30)
            for line in out.splitlines() if code == 0 else []:
                parts = line.split()
                if len(parts) == 3:
                    try:
                        age = now() - parse_docker_time(parts[2])
                    except ValueError:
                        continue
                    obs["sessions"].append({"name": parts[0].lstrip("/"), "state": parts[1], "age": int(age)})
    return obs


# ---------------------------------------------------------------- decide

def clock_minutes(text):
    """Minutes after midnight for a time like "04:00" or "4:00"; None if it isn't one.

    Comparing the clock as text breaks on a time without the leading zero: "4:00" is
    after every "HH:MM" from "05:00" to "23:59", so the update would never come.
    """
    hours, sep, minutes = text.partition(":")
    if not (sep and hours.isdigit() and minutes.isdigit() and len(minutes) == 2):
        return None
    h, m = int(hours), int(minutes)
    return h * 60 + m if h < 24 and m < 60 else None


def plan(obs, memory, env=None):
    """What to do about it: a list of (action, reason). Pure: it only reads obs and memory.

    memory carries what earlier rounds saw: public_fails (rounds in a row the tunnel was
    down while the launcher was fine), restarts (times of recent restarts), last_update
    (the date of the last daily update) and tunnel_retry_after.
    """
    actions = []
    now = obs["time"]
    max_age = int(setting("LIVE_TIMEOUT", env)) + int(setting("LIVE_BUILD_TIMEOUT", env)) + 600
    recent = [t for t in memory.get("restarts", []) if now - t < 3600]
    can_restart = len(recent) < int(setting("KEEPER_MAX_RESTARTS_PER_HOUR", env))

    if not obs["docker"]:
        if can_restart:
            actions.append(("restart_docker", "Docker is not answering"))
        return actions or [("wait", "Docker is down and was restarted too often this hour")]

    if not obs["local"]:
        if obs["launcher_service"] != "active":
            actions.append(("start_launcher", f"the launcher service is {obs['launcher_service']}"))
        elif can_restart:
            actions.append(("restart_launcher", "the launcher runs but does not answer /healthz"))
        else:
            actions.append(("wait", "the launcher keeps failing; restarted too often this hour"))
        return actions

    if obs["public"] is False:
        fails = memory.get("public_fails", 0) + 1
        if fails >= int(setting("KEEPER_PUBLIC_FAILS", env)) and now >= memory.get("tunnel_retry_after", 0):
            actions.append(("reopen_tunnel", f"the public address failed {fails} checks in a row"))

    running = [s for s in obs["sessions"] if s["state"] == "running"]
    for s in running:
        if s["age"] > max_age:
            actions.append(("remove_session", f"{s['name']} has run {s['age'] // 60} min, past every limit"))
    for s in obs["sessions"]:
        if s["state"] in ("exited", "dead", "created") and s["age"] > 3600:
            actions.append(("remove_session", f"{s['name']} ended over an hour ago and was left behind"))

    if obs["free_gb"] < float(setting("KEEPER_MIN_FREE_GB", env)):
        actions.append(("prune", f"only {obs['free_gb']} GB free"))

    clock = datetime.fromtimestamp(now)
    today = clock.strftime("%Y-%m-%d")
    at = setting("KEEPER_UPDATE_AT", env).strip()
    due = clock_minutes(at) if at else None
    if at and due is None:
        actions.append(("wait", f"KEEPER_UPDATE_AT={at!r} is not a time like 04:00, so daily updates are off"))
    elif due is not None and clock.hour * 60 + clock.minute >= due and memory.get("last_update") != today:
        if running:
            actions.append(("wait", f"update due, but {len(running)} visitor(s) are playing"))
        else:
            actions.append(("update", "daily update"))
    return actions


# ---------------------------------------------------------------- act

def tailscale_cmd(run=sh):
    """Tailscale inside Linux, or the Windows one through WSL interop."""
    for cand in ("tailscale", "/mnt/c/Program Files/Tailscale/tailscale.exe"):
        if shutil.which(cand) or os.path.exists(cand):
            return cand
    return None


def as_owner(path):
    """Run as the folder's owner: git refuses a repo owned by someone else, and files
    pulled as root would end up owned by root in the user's checkout."""
    try:
        import pwd
        owner = pwd.getpwuid(os.stat(path).st_uid).pw_name
    except (KeyError, OSError, ImportError):
        return []
    if os.geteuid() != 0 or owner == "root":
        return []
    return ["runuser", "-u", owner, "--"]


def act(action, reason, memory, run=sh, env=None, log=print):
    unit = setting("KEEPER_LAUNCHER_UNIT", env)
    now = time.time()
    if action == "restart_docker":
        memory.setdefault("restarts", []).append(now)
        return run("systemctl", "restart", "docker", timeout=180)
    if action == "start_launcher":
        return run("systemctl", "start", unit, timeout=60)
    if action == "restart_launcher":
        memory.setdefault("restarts", []).append(now)
        return run("systemctl", "restart", unit, timeout=60)
    if action == "reopen_tunnel":
        ts = tailscale_cmd(run)
        memory["tunnel_retry_after"] = now + 15 * 60   # don't hammer it if it is the network
        if not ts:
            return 127, "no tailscale command found (Linux or Windows)"
        return run(ts, "funnel", "--bg", setting("LIVE_PORT", env), timeout=60)
    if action == "remove_session":
        return run("docker", "rm", "-f", reason.split()[0], timeout=60)
    if action == "prune":
        c1, o1 = run("docker", "container", "prune", "-f", "--filter", "until=2h", timeout=300)
        c2, o2 = run("docker", "image", "prune", "-f", timeout=300)
        c3, o3 = run("docker", "builder", "prune", "-f", timeout=300)
        return max(c1, c2, c3), " / ".join(x.splitlines()[-1] for x in (o1, o2, o3) if x)
    if action == "update":
        memory["last_update"] = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        d = setting("LIVENIRO_DIR", env)
        changed = []
        problems = []
        if d and os.path.isdir(os.path.join(d, ".git")):
            git = as_owner(d) + ["git", "-C", d]
            _, before = run(*git, "rev-parse", "HEAD")
            code, out = run(*git, "pull", "--ff-only", timeout=180)
            _, after = run(*git, "rev-parse", "HEAD")
            if code != 0:
                problems.append("LiveNiro code not updated: " + (out.splitlines() or ["?"])[-1])
            elif before != after:
                changed.append("LiveNiro code")
        code, out = run("docker", "pull", setting("LIVE_IMAGE", env), timeout=1800)
        if code == 0 and "Downloaded newer image" in out:
            changed.append("live image")
        if changed:
            run("systemctl", "restart", unit, timeout=60)
        said = ("updated " + " and ".join(changed) + "; launcher restarted") if changed else "already up to date"
        if problems:
            return 1, "; ".join([said] + problems)
        return 0, said
    return 0, reason   # wait


# ---------------------------------------------------------------- loop

class Keeper:
    def __init__(self, env=None, run=sh, get=http_ok):
        self.env = env
        self.run, self.get = run, get
        self.dir = setting("KEEPER_STATE_DIR", env)
        self.memory = {}
        self.journal = deque(maxlen=200)
        try:
            os.makedirs(self.dir, exist_ok=True)
        except OSError:
            pass   # a read-only look (check, status) as a normal user
        try:
            with open(os.path.join(self.dir, "state.json")) as f:
                saved = json.load(f)
            self.memory = saved.get("memory", {})
            self.journal.extend(saved.get("journal", []))
        except (OSError, ValueError):
            pass

    def note(self, what, detail, ok=True):
        entry = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "what": what, "detail": detail, "ok": ok}
        self.journal.append(entry)
        print(f"[keeper] {'ok ' if ok else 'ERR'} {what}: {detail}", flush=True)

    def round(self, fix=True):
        obs = observe(self.run, self.get, env=self.env)
        actions = plan(obs, self.memory, self.env)
        # memory of the tunnel: consecutive public failures while the launcher answers
        if obs["local"] and obs["public"] is False:
            self.memory["public_fails"] = self.memory.get("public_fails", 0) + 1
        else:
            self.memory["public_fails"] = 0
        if fix:
            for action, reason in actions:
                if action == "wait":
                    if self.memory.get("last_wait") != reason:
                        self.note("wait", reason)
                    self.memory["last_wait"] = reason
                    continue
                self.memory.pop("last_wait", None)
                code, out = act(action, reason, self.memory, self.run, self.env)
                self.note(action, f"{reason} -> {out[-300:] if out else 'done'}", ok=code == 0)
        if fix:   # a check only looks: it changes nothing, not even the saved state
            self.save(obs, actions)
        return obs, actions

    def save(self, obs, actions):
        data = {"last": obs, "planned": actions, "memory": self.memory, "journal": list(self.journal)}
        tmp = os.path.join(self.dir, "state.json.tmp")
        try:
            with open(tmp, "w") as f:
                json.dump(data, f, indent=1)
            os.replace(tmp, os.path.join(self.dir, "state.json"))
        except OSError as e:
            print(f"[keeper] couldn't save the state: {e}", flush=True)

    def forever(self):
        self.note("start", f"checking every {setting('KEEPER_EVERY', self.env)}s")
        while True:
            try:
                self.round()
            except Exception as e:   # one bad round must not stop the keeper
                self.note("round", f"{type(e).__name__}: {e}", ok=False)
            time.sleep(int(setting("KEEPER_EVERY", self.env)))


def describe(obs):
    yes = lambda v: "yes" if v else ("not set" if v is None else "NO")
    lines = [
        f"Docker             {yes(obs['docker'])}",
        f"Launcher service   {obs['launcher_service']}",
        f"Launcher answers   {yes(obs['local'])}",
        f"Public address     {yes(obs['public'])}",
        f"Free disk          {obs['free_gb']} GB",
        f"Live sessions      {len([s for s in obs['sessions'] if s['state'] == 'running'])} running",
    ]
    for s in obs["sessions"]:
        lines.append(f"  {s['name']}  {s['state']}  {s['age'] // 60} min")
    return "\n".join(lines)


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "run":
        Keeper().forever()
    elif cmd == "check":
        k = Keeper()
        obs, actions = k.round(fix=False)
        print(describe(obs))
        print("\nWould do:" if actions else "\nAll good: nothing to fix.")
        for a, r in actions:
            print(f"  {a}: {r}")
    elif cmd == "status":
        try:
            with open(os.path.join(setting("KEEPER_STATE_DIR"), "state.json")) as f:
                data = json.load(f)
        except OSError:
            sys.exit("No status yet: is the liveniro-keeper service running? (systemctl status liveniro-keeper)")
        when = datetime.fromtimestamp(data["last"]["time"]).strftime("%H:%M:%S")
        print(f"Last check at {when}\n{describe(data['last'])}\n\nRecent actions:")
        for e in data["journal"][-12:] or [{"at": "", "what": "none yet", "detail": "", "ok": True}]:
            print(f"  {e['at']}  {'' if e['ok'] else 'FAILED '}{e['what']}  {e['detail']}")
    elif cmd == "hold":
        # Windows stops WSL when nothing is attached; this stays attached on purpose.
        for unit in ("docker", setting("KEEPER_LAUNCHER_UNIT"), "liveniro-keeper"):
            sh("systemctl", "start", unit, timeout=120)
        while True:
            time.sleep(3600)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
