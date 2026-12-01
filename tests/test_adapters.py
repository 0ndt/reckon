"""Contract tests: every adapter measures the same things the same way.

The OpenCode and Codex fixtures are real sessions with every piece of text
replaced by "x" (tests/fixtures/adapters/build.py); timings and record shapes
are real. The Claude Code fixture is the synthetic eval transcript.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
FIX = os.path.join(HERE, "fixtures", "adapters")
sys.path.insert(0, SCRIPTS)

from adapters import ADAPTERS, codex, opencode  # noqa: E402

REQUIRED = {"session_id": str, "source": str, "scope": str, "start": str, "rounds": int, "agent_min": float,
            "wait_min": float, "idle_min": float, "human_turns": int, "wall_min": float, "title": str,
            "prompts": int}

# (adapter, environment, expected whole-session numbers measured from the fixture)
CASES = {
    "claude-code": ({"CLAUDE_CONFIG_DIR": os.path.join(SKILL, "evals", "fixtures", "claude-config")}, None),
    "opencode": ({"RECKON_OPENCODE_DB": os.path.join(FIX, "opencode.db")},
                 {"rounds": 19, "agent_min": 9.3, "prompts": 1, "model": "glm-5.3", "provider": "example-gateway"}),
    "codex": ({"CODEX_HOME": os.path.join(FIX, "codex")},
              {"rounds": 6, "agent_min": 0.8, "prompts": 3, "model": "gpt-5.6-luna", "provider": "example-gateway"}),
}


class Env:
    def __init__(self, values):
        self.values, self.saved = values, {}

    def __enter__(self):
        for k, v in self.values.items():
            self.saved[k] = os.environ.get(k)
            os.environ[k] = v

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def glob_one(pattern):
    import glob
    found = glob.glob(pattern, recursive=True)
    assert len(found) == 1, found
    return found[0]


class Contract(unittest.TestCase):
    def test_every_adapter_is_registered_and_complete(self):
        self.assertEqual(set(ADAPTERS), set(CASES))
        for name, ad in ADAPTERS.items():
            self.assertEqual(ad.NAME, name)
            for fn in ("list_sessions", "measure", "session_name", "requests"):
                self.assertTrue(callable(getattr(ad, fn, None)), f"{name}.{fn}")

    def test_measure_returns_the_same_fields_with_sane_values(self):
        for name, (env, expected) in CASES.items():
            ad = ADAPTERS[name]
            with self.subTest(adapter=name), Env(env):
                paths = ad.list_sessions(None)
                self.assertTrue(paths, "fixture session not found")
                m = ad.measure(paths[0])
                for key, kind in REQUIRED.items():
                    self.assertIsInstance(m.get(key), kind, key)
                self.assertEqual(m["source"], name)
                self.assertEqual(m["scope"], "session")
                self.assertGreaterEqual(m["rounds"], 1)
                self.assertGreater(m["agent_min"], 0)
                self.assertLessEqual(m["agent_min"] + m["wait_min"] + m["idle_min"], m["wall_min"] + 0.2)
                self.assertTrue(m.get("model"))
                if expected:
                    for key, value in expected.items():
                        self.assertEqual(m[key], value, key)
                    self.assertGreater(m["tokens"], 0)

    def test_request_scope_matches_the_session_for_a_single_request(self):
        for name, (env, _expected) in CASES.items():
            ad = ADAPTERS[name]
            with self.subTest(adapter=name), Env(env):
                path = ad.list_sessions(None)[0]
                reqs = ad.requests(path)
                self.assertTrue(reqs)
                first = reqs[0]
                self.assertGreaterEqual(first["rounds"], 1)
                m = ad.measure(path, since=first["ts"] - 1)
                self.assertEqual(m["scope"], "request")
                if len(reqs) == 1:
                    self.assertEqual(m["rounds"], ad.measure(path)["rounds"])

    def test_project_filter_uses_the_session_folder(self):
        for name in ("opencode", "codex"):
            ad = ADAPTERS[name]
            with self.subTest(adapter=name), Env(CASES[name][0]):
                self.assertEqual(len(ad.list_sessions("/tmp/fixture-project")), 1)
                self.assertEqual(ad.list_sessions("/tmp/fixture-project-2"), [])
                self.assertEqual(ad.list_sessions("/somewhere/else"), [])

    def test_codex_pause_between_turns_is_not_agent_time(self):
        # Fixture: three `codex exec` turns with 1.5 and 0.4 minute pauses.
        with Env(CASES["codex"][0]):
            path = codex.list_sessions(None)[0]
            whole = codex.measure(path)
            self.assertEqual(whole["human_turns"], 2)
            self.assertEqual(whole["human_gap_min"], 2.0)
            self.assertEqual(whole["agent_min"], 0.8)
            first = codex.requests(path)[0]
            one = codex.measure(path, since=first["ts"] + 0.001)
            self.assertEqual((one["rounds"], one["agent_min"]), (3, 0.4))

    def test_codex_skips_threads_it_did_not_start_for_the_person(self):
        self.assertTrue(codex._user_thread({"thread_source": "user", "source": "exec"}))
        self.assertTrue(codex._user_thread({"source": "cli"}))
        self.assertFalse(codex._user_thread({"thread_source": "subagent"}))
        self.assertFalse(codex._user_thread({"source": {"subagent": {"parent": "x"}}}))

    def test_codex_reads_timestamps_python_39_rejects(self):
        self.assertAlmostEqual(codex._ts("2026-12-01T12:00:00.1Z"), codex._ts("2026-12-01T12:00:00.100Z"))
        self.assertIsNotNone(codex._ts("2026-12-01T12:00:00.1234567Z"))

    def test_fixtures_hold_no_paths_but_the_fixture_folder(self):
        import glob
        import re
        import sqlite3
        text = ""
        for f in glob.glob(os.path.join(FIX, "codex", "**", "*.jsonl"), recursive=True):
            with open(f) as fh:
                text += fh.read()
        con = sqlite3.connect(os.path.join(FIX, "opencode.db"))
        for table in ("session_v2", "session_message"):
            for row in con.execute(f"select * from {table}"):
                text += " ".join(map(str, row))
        con.close()
        paths = set(re.findall(r"[\w.~-]*/[\w./~-]+", text))
        self.assertLessEqual(paths, {"/tmp/fixture-project", "///tmp/fixture-project"}, paths)

    def test_opencode_measures_a_fork_from_the_fork_on(self):
        import sqlite3
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        db = os.path.join(tmp, "opencode.db")
        shutil.copy(os.path.join(FIX, "opencode.db"), db)
        with Env({"RECKON_OPENCODE_DB": db}):
            path = opencode.list_sessions(None)[0]
            whole = opencode.measure(path)
            times = sorted(t for t, _w in opencode.load(path).events)
            middle = int(times[len(times) // 2] * 1000)
            con = sqlite3.connect(db)
            con.execute("update session_v2 set fork_session_id = 'ses_other', time_created = ?", (middle,))
            con.commit()
            con.close()
            forked = opencode.load(path)
        self.assertTrue(all(t >= middle / 1000 for t, _w in forked.events))
        self.assertLess(len(forked.rounds), whole["rounds"])

    def test_unknown_formats_raise_instead_of_measuring_wrong(self):
        import sqlite3
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        db = os.path.join(tmp, "opencode.db")
        shutil.copy(os.path.join(FIX, "opencode.db"), db)
        con = sqlite3.connect(db)
        con.execute("update session_message set data = json_remove(data, '$.content') where type = 'assistant'")
        con.commit()
        con.close()
        with Env({"RECKON_OPENCODE_DB": db}):
            with self.assertRaises(RuntimeError):
                opencode.load(opencode.list_sessions(None)[0])
        rollout = os.path.join(tmp, "rollout-2026-01-01T00-00-00-x.jsonl")
        with open(rollout, "w") as fh:
            fh.write(json.dumps({"timestamp": "2026-01-01T00:00:00.000Z", "type": "response_item",
                                 "payload": {"type": "message", "role": "user", "content": []}}) + "\n")
            fh.write(json.dumps({"timestamp": "2026-01-01T00:00:05.000Z", "type": "token_usage_record",
                                 "payload": {"usage": {"total_tokens": 1}}}) + "\n")
        with self.assertRaises(RuntimeError):
            codex.load(rollout)

    def test_codex_turn_without_a_typed_prompt_is_still_measured(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        src = glob_one(os.path.join(FIX, "codex", "**", "*.jsonl"))
        with open(src) as fh:
            lines = fh.read().splitlines()
        user_msgs = [k for k, l in enumerate(lines) if '"UserMessage"' in l]
        del lines[user_msgs[-1]]           # turn 3 now has no typed prompt
        dst = os.path.join(tmp, os.path.basename(src))
        with open(dst, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        m = codex.measure(dst)
        self.assertEqual(m["rounds"], 6)
        self.assertEqual(m["tokens"], 118495)

    def test_short_ids_tell_sessions_apart(self):
        self.assertGreater(opencode.SHORT_ID, len("ses_"))
        self.assertGreater(codex.SHORT_ID, 8)

    def test_opencode_rejects_a_database_it_does_not_know(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bad = os.path.join(tmp, "opencode.db")
        import sqlite3
        sqlite3.connect(bad).execute("create table other (x)").connection.commit()
        with Env({"RECKON_OPENCODE_DB": bad}):
            with self.assertRaises(RuntimeError):
                opencode.list_sessions(None)


class CommandLine(unittest.TestCase):
    def run_cli(self, env, *args, script="reckon.py"):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        full = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "PYTHONPATH")}
        full.update(env, RECKON_HOME=os.path.join(tmp, "store"), HOME=os.path.join(tmp, "home"),
                    GIT_CEILING_DIRECTORIES=tmp, PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *args], cwd=tmp, env=full,
                              capture_output=True, text=True, timeout=120)

    def test_sessions_and_actual_work_for_each_agent(self):
        for name in ("opencode", "codex"):
            env = CASES[name][0]
            with self.subTest(adapter=name):
                proc = self.run_cli(env, "sessions", "--agent", name, "--any-project")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                row = json.loads(proc.stdout.splitlines()[0])
                self.assertEqual(row["source"], name)
                self.assertEqual(row["model"], CASES[name][1]["model"])

    def test_actual_selects_the_session_by_its_own_id(self):
        for name in ("opencode", "codex"):
            env = CASES[name][0]
            ad = ADAPTERS[name]
            with self.subTest(adapter=name), Env(env):
                sid = ad.session_name(ad.list_sessions(None)[0])
            # record and actual must share a store: run them in one temp dir
            tmp = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, tmp, True)
            full = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "PYTHONPATH")}
            full.update(env, RECKON_HOME=os.path.join(tmp, "store"), HOME=os.path.join(tmp, "home"),
                        GIT_CEILING_DIRECTORIES=tmp)
            run = lambda *a: subprocess.run([sys.executable, os.path.join(SCRIPTS, "reckon.py"), *map(str, a)],
                                            cwd=tmp, env=full, capture_output=True, text=True, timeout=120)
            self.assertEqual(run("record", "--title", "x", "--type", "docs", "--guess-min", 5, "--id", "t").returncode, 0)
            proc = run("actual", "t", "--agent", name, "--any-project", "--whole-session", "--session", sid[:12])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(os.path.join(tmp, "store", "history.jsonl")) as fh:
                item = json.loads(fh.read().splitlines()[-1])
            self.assertEqual(item["actual"]["source"], name)
            self.assertEqual(item["actual"]["sessions"], [sid[:ad.SHORT_ID]])

    def test_replay_lists_requests_from_another_agent(self):
        env = CASES["opencode"][0]
        proc = self.run_cli(env, "--agent", "opencode", "--any-project", "-n", "3", "--list", script="replay.py")
        # one fixture session gives one request, fewer than the minimum of 3
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("found 1 usable past request", proc.stderr)


def types_ns(fn):
    import types
    return types.SimpleNamespace(fn=fn)


class SessionChoice(unittest.TestCase):
    """`actual` run late, after later tasks opened newer sessions."""

    def setUp(self):
        import types
        from adapters.common import Trace, compute
        import reckon
        self.reckon = reckon

        def trace(name, prompts, work):
            """prompts: human times; work: (start, minutes) blocks of agent events every 60 s."""
            t = Trace(name, "fake")
            t.events = [(h, "human") for h in prompts]
            for start, minutes in work:
                t.events += [(start + 60 * k, "agent") for k in range(1, minutes + 1)]
                t.rounds.append(start + 60)
            t.prompts = [(h, "x" * 40) for h in prompts]
            return t
        # newest first, like every adapter's list_sessions
        self.sessions = {
            "c": trace("s3000", [3000], [(3000, 2)]),
            "b": trace("s2000", [2000], [(2000, 4)]),
            "a": trace("s1000", [1000], [(1000, 3)]),
        }
        fake = types.SimpleNamespace(
            NAME="fake", SHORT_ID=8, list_sessions=lambda _f: list(self.sessions),
            session_name=lambda p: p,
            measure=lambda p, since=None, turns=0: compute(self.sessions[p], since=since, turns=turns))
        self.addCleanup(setattr, reckon, "ADAPTERS", reckon.ADAPTERS)
        reckon.ADAPTERS = dict(reckon.ADAPTERS, fake=fake)

    def pick(self, ts):
        import types
        args = types.SimpleNamespace(agent="fake", whole_session=False, turns=0, session=None, any_project=True)
        from datetime import datetime, timezone
        iso = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        m, _since = self.reckon._measure_for(args, {"ts": iso})
        return m["session_id"]

    def test_the_session_holding_the_estimate_wins_over_newer_ones(self):
        self.assertEqual(self.pick(1001), "s1000")
        self.assertEqual(self.pick(2001), "s2000")

    def test_work_moved_to_a_new_session_takes_the_first_one_after(self):
        self.assertEqual(self.pick(1900), "s2000")

    def test_an_unrelated_long_session_does_not_win(self):
        from adapters.common import Trace
        # "x" is newest and had a turn days before the estimate and one after it;
        # the estimate (at 1001) was made in "a", which did the work.
        x = Trace("sX", "fake")
        x.events = [(-90000, "human"), (-89940, "agent"), (5000, "human"), (5060, "agent"), (5120, "agent")]
        x.prompts, x.rounds = [(-90000, "x" * 40), (5000, "x" * 40)], [-89940, 5060]
        self.sessions = dict({"x": x}, **self.sessions)
        self.assertEqual(self.pick(1001), "s1000")
        # estimate recorded by hand at 1900 (no session working then): the
        # session starting soonest after it, not the newest one.
        self.assertEqual(self.pick(1900), "s2000")

    def test_the_closest_activity_wins_over_a_neighbour(self):
        from adapters.common import Trace
        # "y" ran the record command 5 s before the estimate and worked after
        # it; newer "z" ended a turn 3 minutes before and got a later prompt.
        y = Trace("sY", "fake")
        y.events = [(9000, "human"), (9995, "agent"), (10060, "agent"), (10120, "agent")]
        y.prompts, y.rounds = [(9000, "x" * 40)], [9995, 10060]
        z = Trace("sZ", "fake")
        z.events = [(9700, "human"), (9820, "agent"), (10500, "human"), (10560, "agent")]
        z.prompts, z.rounds = [(9700, "x" * 40), (10500, "x" * 40)], [9820, 10560]
        self.sessions = {"z": z, "y": y}
        self.assertEqual(self.pick(10000), "sY")

    def test_an_unreadable_session_is_skipped_not_fatal(self):
        good = self.sessions["a"]
        broken = types_ns(lambda *a, **k: (_ for _ in ()).throw(RuntimeError("format not recognised")))
        fake = self.reckon.ADAPTERS["fake"]
        measure = fake.measure
        fake.measure = lambda p, **kw: broken.fn() if p == "c" else measure(p, **kw)
        self.addCleanup(setattr, fake, "measure", measure)
        self.reckon.UNREADABLE.clear()
        self.assertEqual(self.pick(1001), "s1000")
        self.assertEqual(len(self.reckon.UNREADABLE), 1)
        self.assertIs(self.sessions["a"], good)


if __name__ == "__main__":
    unittest.main()
