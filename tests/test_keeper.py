"""Tests for the keeper's decisions, with fake commands instead of a real machine."""
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "keeper"))
import keeper  # noqa: E402

NOON = datetime(2026, 11, 29, 12, 0).timestamp()
ENV = {"PUBLIC_URL": "https://pc.example.ts.net", "KEEPER_UPDATE_AT": "04:00"}


def healthy(**over):
    obs = {"time": NOON, "docker": True, "launcher_service": "active", "local": True,
           "public": True, "free_gb": 50.0, "sessions": []}
    obs.update(over)
    return obs


def kinds(actions):
    return [a for a, _ in actions]


class Plan(unittest.TestCase):
    def test_healthy_machine_needs_nothing(self):
        self.assertEqual(keeper.plan(healthy(), {"last_update": "2026-11-29"}, ENV), [])

    def test_docker_down_comes_first(self):
        self.assertEqual(kinds(keeper.plan(healthy(docker=False, local=False), {}, ENV)), ["restart_docker"])

    def test_stopped_launcher_is_started(self):
        acts = keeper.plan(healthy(local=False, launcher_service="failed"), {}, ENV)
        self.assertEqual(kinds(acts), ["start_launcher"])

    def test_hung_launcher_is_restarted_but_not_forever(self):
        obs = healthy(local=False)
        self.assertEqual(kinds(keeper.plan(obs, {}, ENV)), ["restart_launcher"])
        busy = {"restarts": [NOON - 60 * i for i in range(6)]}
        self.assertEqual(kinds(keeper.plan(obs, busy, ENV)), ["wait"])
        old = {"restarts": [NOON - 7200] * 6}   # restarts over an hour ago don't count
        self.assertEqual(kinds(keeper.plan(obs, old, ENV)), ["restart_launcher"])

    def test_tunnel_is_reopened_after_a_few_failures(self):
        obs = healthy(public=False)
        mem = {"last_update": "2026-11-29"}
        self.assertEqual(keeper.plan(obs, dict(mem, public_fails=0), ENV), [])
        self.assertEqual(kinds(keeper.plan(obs, dict(mem, public_fails=2), ENV)), ["reopen_tunnel"])
        later = dict(mem, public_fails=5, tunnel_retry_after=NOON + 600)
        self.assertEqual(keeper.plan(obs, later, ENV), [])

    def test_no_public_url_means_no_tunnel_checks(self):
        self.assertEqual(keeper.plan(healthy(public=None), {"last_update": "2026-11-29"}, ENV), [])

    def test_stuck_and_leftover_sessions_are_removed(self):
        sessions = [
            {"name": "liveniro-live-ok", "state": "running", "age": 300},
            {"name": "liveniro-live-stuck", "state": "running", "age": 3 * 3600},
            {"name": "liveniro-live-old", "state": "exited", "age": 2 * 3600},
            {"name": "liveniro-live-fresh", "state": "exited", "age": 60},   # the launcher still reads its log
        ]
        acts = keeper.plan(healthy(sessions=sessions), {"last_update": "2026-11-29"}, ENV)
        self.assertEqual([r.split()[0] for a, r in acts if a == "remove_session"],
                         ["liveniro-live-stuck", "liveniro-live-old"])

    def test_low_disk_prunes(self):
        acts = keeper.plan(healthy(free_gb=3.2), {"last_update": "2026-11-29"}, ENV)
        self.assertEqual(kinds(acts), ["prune"])

    def test_update_waits_for_visitors(self):
        self.assertEqual(kinds(keeper.plan(healthy(), {}, ENV)), ["update"])
        playing = healthy(sessions=[{"name": "liveniro-live-a", "state": "running", "age": 100}])
        self.assertEqual(kinds(keeper.plan(playing, {}, ENV)), ["wait"])
        early = healthy(time=datetime(2026, 11, 29, 3, 0).timestamp())
        self.assertEqual(keeper.plan(early, {}, ENV), [])

    def test_update_time_without_leading_zero(self):
        env = dict(ENV, KEEPER_UPDATE_AT="4:00")
        self.assertEqual(kinds(keeper.plan(healthy(), {}, env)), ["update"])          # noon
        late = healthy(time=datetime(2026, 11, 29, 23, 30).timestamp())
        self.assertEqual(kinds(keeper.plan(late, {}, env)), ["update"])
        early = healthy(time=datetime(2026, 11, 29, 3, 59).timestamp())
        self.assertEqual(keeper.plan(early, {}, env), [])

    def test_bad_update_time_is_reported_not_ignored(self):
        for bad in ("4am", "25:00", "04:7", "noon"):
            acts = keeper.plan(healthy(), {}, dict(ENV, KEEPER_UPDATE_AT=bad))
            self.assertEqual(kinds(acts), ["wait"], bad)
            self.assertIn("KEEPER_UPDATE_AT", acts[0][1])

    def test_empty_update_time_turns_updates_off(self):
        self.assertEqual(keeper.plan(healthy(), {}, dict(ENV, KEEPER_UPDATE_AT="")), [])


class Act(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def fake(self, outputs=None):
        outputs = outputs or {}

        def run(*cmd, timeout=0):
            self.calls.append(cmd)
            for key, val in outputs.items():
                if key in " ".join(cmd):
                    return val
            return 0, ""
        return run

    def test_update_restarts_only_when_something_changed(self):
        mem = {}
        code, out = keeper.act("update", "daily", mem, self.fake({"docker pull": (0, "Image is up to date")}), ENV)
        self.assertEqual(out, "already up to date")
        self.assertFalse(any(c[:2] == ("systemctl", "restart") for c in self.calls))
        code, out = keeper.act("update", "daily", mem, self.fake({"docker pull": (0, "Downloaded newer image")}), ENV)
        self.assertIn("live image", out)
        self.assertTrue(any(c[:2] == ("systemctl", "restart") for c in self.calls))
        self.assertIn("last_update", mem)

    def test_update_reports_a_failed_pull(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, ".git"))
            env = dict(ENV, LIVENIRO_DIR=d)
            run = self.fake({"pull": (1, "fatal: detected dubious ownership in repository"),
                             "docker pull": (0, "Image is up to date")})
            code, out = keeper.act("update", "daily", {}, run, env)
            self.assertEqual(code, 1)
            self.assertIn("LiveNiro code not updated: fatal: detected dubious ownership", out)

    def test_git_runs_as_the_checkout_owner(self):
        with tempfile.TemporaryDirectory() as d:
            if os.geteuid() == 0:
                os.chown(d, 65534, 65534)   # nobody
                self.assertEqual(keeper.as_owner(d)[:2], ["runuser", "-u"])
            else:
                self.assertEqual(keeper.as_owner(d), [])

    def test_restarts_are_counted(self):
        mem = {}
        keeper.act("restart_launcher", "hung", mem, self.fake(), ENV)
        self.assertEqual(len(mem["restarts"]), 1)

    def test_remove_session_uses_the_container_name(self):
        keeper.act("remove_session", "liveniro-live-x has run 99 min", {}, self.fake(), ENV)
        self.assertEqual(self.calls[-1], ("docker", "rm", "-f", "liveniro-live-x"))


class Observe(unittest.TestCase):
    def test_reads_sessions_from_docker(self):
        def run(*cmd, timeout=0):
            if cmd[:2] == ("docker", "ps"):
                return 0, "abc\ndef"
            if cmd[:2] == ("docker", "inspect"):
                return 0, ("/liveniro-live-a running 2026-11-29T05:50:00.123456789Z\n"
                           "/liveniro-live-b exited 2026-11-29T04:00:00Z")
            if cmd[:2] == ("systemctl", "is-active"):
                return 0, "active"
            return 0, ""
        obs = keeper.observe(run, lambda url, timeout=0: "127.0.0.1" in url,
                             now=lambda: datetime(2026, 11, 29, 6, 0, tzinfo=keeper.timezone.utc).timestamp(),
                             env=ENV)
        self.assertTrue(obs["local"])
        self.assertFalse(obs["public"])
        self.assertEqual([(s["name"], s["state"], s["age"] // 60) for s in obs["sessions"]],
                         [("liveniro-live-a", "running", 10), ("liveniro-live-b", "exited", 120)])


class Keep(unittest.TestCase):
    def test_a_round_fixes_and_remembers(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(ENV, KEEPER_STATE_DIR=d, PUBLIC_URL="")
            calls = []

            def run(*cmd, timeout=0):
                calls.append(cmd)
                if cmd[:2] == ("systemctl", "is-active"):
                    return 3, "failed"
                return 0, ""
            k = keeper.Keeper(env, run, lambda url, timeout=0: False)
            k.memory["last_update"] = datetime.fromtimestamp(NOON).strftime("%Y-%m-%d")
            k.round()
            self.assertIn(("systemctl", "start", "liveniro-launcher"), calls)
            self.assertEqual(k.journal[-1]["what"], "start_launcher")
            again = keeper.Keeper(env, run, lambda url, timeout=0: False)
            self.assertEqual(again.journal[-1]["what"], "start_launcher")   # saved to disk

    def test_check_works_without_write_access(self):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o555)   # like /var/lib/liveniro-keeper for a normal user
            env = dict(ENV, KEEPER_STATE_DIR=d, PUBLIC_URL="")
            run = lambda *cmd, timeout=0: (0, "active")
            obs, actions = keeper.Keeper(env, run, lambda url, timeout=0: True).round(fix=False)
            self.assertTrue(obs["local"])
            self.assertEqual(os.listdir(d), [])   # a check leaves nothing behind


if __name__ == "__main__":
    unittest.main()
