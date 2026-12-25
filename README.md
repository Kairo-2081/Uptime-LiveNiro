<div align="center">

# Uptime LiveNiro

**Keeps your own laptop serving LiveNiro's Run live, without you watching it.**

[![Run live](https://img.shields.io/website?url=https%3A%2F%2Fdesktop-k2o54k0.tail3a969c.ts.net%2Fhealthz&label=Run%20live&up_message=online&down_message=offline&up_color=2BB3A3&down_color=EF6F5E&style=for-the-badge)](https://desktop-k2o54k0.tail3a969c.ts.net/run?repo=Kairo-2081/Bounce-Classic)
[![Test](https://github.com/Kairo-2081/Uptime-LiveNiro/actions/workflows/test.yml/badge.svg)](https://github.com/Kairo-2081/Uptime-LiveNiro/actions/workflows/test.yml)

</div>

[LiveNiro](https://github.com/Kairo-2081/LiveNiro)'s **Run live** button streams a
project to a visitor's browser from a launcher you host. Hosting it on a laptop works,
until something quietly stops: WSL shuts down when you close Ubuntu, Docker hangs, the
launcher crashes, the tunnel drops after a network change, a stuck session holds a seat,
or the disk fills with build leftovers. Every one of those turns the README button into
"session over", and you only find out when someone tells you.

The keeper (the `liveniro-keeper` command) watches all of that and fixes it on its own.

```
 Windows log-on ──▶ scheduled task (no window) ──▶ WSL stays on
                                                     │
                     systemd ──▶ Docker
                             ──▶ LiveNiro launcher  :8080 ──▶ Tailscale Funnel ──▶ visitors
                             ──▶ keeper, every minute:
                                   look ──▶ decide ──▶ fix ──▶ write it down

 GitHub Actions, every 15 min ──▶ is the public address answering?
                                   no  ──▶ open an "offline" issue (you get an email)
                                   yes ──▶ close it
```

## What it fixes

Each minute the keeper looks at the machine, works out what is wrong in order of
importance, and acts:

| It sees | It does |
| --- | --- |
| Docker isn't answering | Restarts Docker |
| The launcher service has stopped | Starts it |
| The launcher runs but doesn't answer `/healthz` | Restarts it, at most 6 times an hour, so a broken setup doesn't loop |
| The launcher is fine but the public address has failed 3 checks in a row | Reopens the tunnel with `tailscale funnel --bg 8080` (Linux or Windows Tailscale), then waits 15 min before trying again |
| A session has run past every time limit | Removes its container, freeing the seat |
| A finished session was left behind for over an hour | Removes it |
| Less than 8 GB of disk free | Prunes old containers, dangling images and build cache (never your cache volumes) |
| It's 04:00 and nobody is playing | Pulls LiveNiro and the live image; restarts the launcher only if something changed |

It never restarts the launcher while it is healthy, because a restart ends every live
session. Updates wait until no one is playing.

Everything it does goes into a journal. For example:

```
$ liveniro-keeper status
Last check at 21:52:08
Docker             yes
Launcher service   active
Launcher answers   yes
Public address     yes
Free disk          61.4 GB
Live sessions      1 running
  liveniro-live-Qx3k…  running  4 min

Recent actions:
  2026-11-29 04:00:12  update  daily update -> already up to date
  2026-11-29 21:31:40  reopen_tunnel  the public address failed 3 checks in a row -> Available on the internet: …
```

`liveniro-keeper check` runs one round and prints what it *would* do, without
touching anything.

## Install

You need Windows 10/11 with WSL and Ubuntu, and a launcher reachable from the internet
(see [Run live](https://github.com/Kairo-2081/LiveNiro#run-live)). If you already
run the launcher by hand, the keeper takes over from it.

**1. In Ubuntu:**

```bash
git clone https://github.com/Kairo-2081/Uptime-LiveNiro
cd Uptime-LiveNiro
bash wsl/install.sh --public-url https://your-pc.your-tailnet.ts.net --allow 'your-name/*'
```

The first time, it may turn on systemd and ask you to run `wsl --shutdown` in PowerShell
and then run the installer again. It installs Docker if needed, clones LiveNiro if it
isn't there, and sets up three services: Docker, the launcher and the keeper.

**2. In Windows PowerShell**, from the same folder (in File Explorer it's under
`\\wsl$\Ubuntu\home\<you>\Uptime-LiveNiro`, or copy the `windows` folder anywhere):

```powershell
powershell -ExecutionPolicy Bypass -File windows\install.ps1 -KeepAwakeOnPower
```

This adds a scheduled task that keeps WSL running from the moment you log in, with no
window. `-KeepAwakeOnPower` stops the laptop sleeping while it's plugged in, including
with the lid closed. On battery it still sleeps as before.

**3. On GitHub (optional):** fork or push this repo and set the repository variable
`LIVE_URL` to your public address. The Uptime workflow then emails you through an
issue when the launcher goes offline, and closes it when it's back.

## Settings

Saved in `/etc/liveniro-keeper.env`, read by the launcher and the keeper. After editing,
run `sudo systemctl restart liveniro-launcher liveniro-keeper`.

| Setting | Default | |
| --- | --- | --- |
| `LIVE_ALLOW` | *(asked)* | Repos visitors may run, e.g. `your-name/*` |
| `PUBLIC_URL` | *(asked)* | Your public address; empty turns off tunnel checks |
| `LIVENIRO_DIR` | `~/LiveNiro` | Your LiveNiro checkout |
| `LIVE_PORT` | `8080` | The launcher's port |
| `KEEPER_EVERY` | `60` | Seconds between checks |
| `KEEPER_UPDATE_AT` | `04:00` | Daily update time (24-hour, `4:00` works too); empty turns updates off |
| `KEEPER_MIN_FREE_GB` | `8` | Prune Docker leftovers below this |
| `KEEPER_MAX_RESTARTS_PER_HOUR` | `6` | Restart budget before it stops trying and waits |
| `KEEPER_PUBLIC_FAILS` | `3` | Failed public checks before the tunnel is reopened |

Any launcher setting (`LIVE_MAX_SESSIONS`, `LIVE_TIMEOUT`, …) can go in the same file.

## What it can't do

- **Turn the laptop on.** If the laptop is off, asleep on battery, or has no network,
  nothing on it can run. The Uptime workflow tells you, and the badge above shows
  *offline*. Waking a machine from outside needs a second, always-on device on the same
  network (a phone or a Raspberry Pi sending Wake-on-LAN), and most laptops don't wake
  from Wi-Fi.
- **Start before you log in.** WSL runs per user, so the task starts at log-on. To come
  back after a power cut by itself, turn on automatic sign-in for that Windows account.
- **Fix a broken project.** If a repo stops building, the visitor's waiting page shows
  the build log; that's a fix in the project, not on the machine.

## Uninstall

```bash
bash wsl/uninstall.sh                         # in Ubuntu
```
```powershell
powershell -ExecutionPolicy Bypass -File windows\install.ps1 -Uninstall
```

Docker, LiveNiro, the live image and your settings file stay.

## How it's built

One Python file, [`keeper/keeper.py`](./keeper/keeper.py), standard library only. Each
round is split into three steps, so the decisions can be tested without a real machine:

- `observe()` reads the machine;
- `plan()` decides what to do, using only what it observed and what earlier rounds
  remembered;
- `act()` does it.

`tests/test_keeper.py` covers every rule with fake commands, and CI also runs a real
check against Docker on a GitHub runner.

## License

MIT
