"""report.py and replay.py --estimator."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import report  # noqa: E402
import replay  # noqa: E402


def item(agent, model, kind, p50, p90, actual, date="2026-12-01", **extra):
    it = {"id": f"{agent}-{actual}-{p50}", "date": date, "type": kind, "agent": agent, "repo": "r",
          "estimate": {"a_p50": p50, "a_p90": p90, "method": "guess cold", "model": model},
          "actual": {"agent_min": actual, "model": model, "source": agent, **extra}}
    return it


class Report(unittest.TestCase):
    def items(self):
        out = [item("claude-code", "m1", "bugfix", 5, 15, a) for a in (2, 4, 5, 6, 9, 20)]
        out += [item("codex", "m2", "bugfix", 5, 15, a, tokens=1000, cost_usd=0.5) for a in (3, 3, 4, 4, 30)]
        out += [item("opencode", "m3", "docs", 2, 6, 1)]
        out.append({"id": "open", "estimate": {"a_p50": 3, "a_p90": 9}})      # not finished
        return out

    def test_overall_and_groups(self):
        res = report.build(self.items(), ["agent", "model"])
        self.assertEqual(res["n"], 12)
        agents = res["by"]["agent"]
        self.assertEqual(list(agents), ["claude-code", "codex", "opencode"])   # largest first
        cc = agents["claude-code"]
        self.assertEqual(cc["n"], 6)
        self.assertAlmostEqual(cc["at_or_below_p50"], 3 / 6, places=3)
        self.assertAlmostEqual(cc["at_or_below_p90"], 5 / 6, places=3)
        self.assertLessEqual(cc["mdape_ci"][0], cc["mdape"])
        self.assertGreaterEqual(cc["mdape_ci"][1], cc["mdape"])
        self.assertIn("note", agents["opencode"])                      # one item: not scored
        self.assertEqual(agents["codex"]["tokens_median"], 1000)
        self.assertEqual((agents["codex"]["cost_n"], agents["codex"]["cost_usd_median"]), (5, 0.5))
        self.assertEqual(agents["codex"]["tokens_n"], 5)

    def test_known_answers(self):
        # actual 2, 4, 5, 6, 9, 20 against P50 5 / P90 15
        cc = report.build(self.items(), ["agent"])["by"]["agent"]["claude-code"]
        # |P50 - actual| / actual: 1.5 .25 0 .167 .444 .75 -> median of .25 and .444
        self.assertAlmostEqual(cc["mdape"], round((0.25 + 4 / 9) / 2, 3), places=3)
        geo = round((2 * 4 * 5 * 6 * 9 * 20) ** (1 / 6) / 5, 2)
        self.assertEqual(cc["actual_over_p50"], geo)
        lo, hi = cc["actual_over_p50_ci"]
        self.assertLessEqual(lo, geo)
        self.assertGreaterEqual(hi, geo)

    def test_a_perfect_small_group_still_has_an_honest_interval(self):
        items = [item("x", "m", "docs", 10, 30, a) for a in (5, 6, 7, 8, 9)]
        s = report.build(items, [])["overall"]
        self.assertEqual(s["at_or_below_p90"], 1.0)
        self.assertLess(s["at_or_below_p90_ci"][0], 0.6)     # Wilson at 5 of 5: about 0.57-1
        self.assertEqual(s["at_or_below_p90_ci"][1], 1.0)

    def test_hand_edited_history_does_not_crash(self):
        bad = [
            {"estimate": "x", "actual": [1]},
            {"estimate": {"a_p50": 5, "a_p90": 15}, "actual": {"agent_min": "Infinity"}},
            {"estimate": {"a_p50": 5, "a_p90": 2}, "actual": {"agent_min": 3}},          # P90 below P50
            {"date": 20261201, "agent": {"a": 1}, "type": 7,
             "estimate": {"a_p50": 5, "a_p90": 15}, "actual": {"agent_min": 3, "source": "manual"}},
            "not an object",
        ]
        res = report.build(self.items() + bad, list(report.GROUPS), with_compare=True)
        self.assertEqual(res["n"], 13)
        self.assertIn("unknown", res["by"]["agent"])           # dict agent, manual source
        self.assertIn("7", res["by"]["type"])
        report.markdown(res)
        report.html_page(res)

    def test_group_names_cannot_break_the_table(self):
        items = [item("a|b\nc", "m", "docs", 2, 6, 1)]
        md = report.markdown(report.build(items, ["agent"]))
        self.assertIn("| a/b c |", md)

    def test_compare_only_types_done_by_several_agents(self):
        res = report.build(self.items(), [], with_compare=True)
        self.assertEqual(list(res["compare"]), ["bugfix"])
        self.assertEqual(set(res["compare"]["bugfix"]), {"claude-code", "codex"})

    def test_since_filters_by_estimate_date(self):
        items = self.items() + [item("codex", "m2", "bugfix", 5, 15, 7, date="2026-11-01")]
        self.assertEqual(report.build(items, [], since="2026-12-01")["n"], 12)

    def test_outputs(self):
        res = report.build(self.items(), ["agent"], with_compare=True, history="h")
        md = report.markdown(res)
        self.assertIn("## By agent", md)
        self.assertIn("| claude-code | 6 |", md)
        page = report.html_page(dict(res, since="<x>"))
        self.assertIn("&lt;x&gt;", page)
        self.assertNotIn("<x>", page)

    def test_command_line(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        hist = os.path.join(tmp, "history.jsonl")
        with open(hist, "w") as fh:
            for it in self.items():
                fh.write(json.dumps(it) + "\n")
        page = os.path.join(tmp, "r.html")
        proc = subprocess.run([sys.executable, os.path.join(SCRIPTS, "report.py"), "--history", hist,
                               "--by", "type,agent", "--compare", "--html", page, "--json"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["n"], 12)
        self.assertTrue(os.path.exists(page))
        run = lambda *a: subprocess.run([sys.executable, os.path.join(SCRIPTS, "report.py"), "--history", hist, *a],
                                        capture_output=True, text=True, timeout=60)
        self.assertNotEqual(run("--by", "colour").returncode, 0)
        wrong_date = run("--since", "01/12/2026")
        self.assertNotEqual(wrong_date.returncode, 0)
        self.assertIn("2026-12-01", wrong_date.stderr)
        with open(hist, "a") as fh:
            fh.write("{broken\n")
        tolerant = run()
        self.assertEqual(tolerant.returncode, 0, tolerant.stderr)
        self.assertIn("skipped 1 line", tolerant.stderr)
        missing = subprocess.run([sys.executable, os.path.join(SCRIPTS, "report.py"), "--history", hist + ".nope"],
                                 capture_output=True, text=True, timeout=60)
        self.assertIn("cannot read", missing.stderr)


class OtherEstimators(unittest.TestCase):
    """replay.py --estimator opencode|codex, with stand-in commands."""

    def fake(self, body):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "fake-agent")
        with open(path, "w") as fh:
            fh.write("#!" + sys.executable + "\n" + body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    REQS = [{"id": f"r0{k}", "context": "", "text": "do something useful here please"} for k in (1, 2, 3)]

    def test_opencode_answer_on_stdout(self):
        binary = self.fake("import os, sys\n"
                           "assert os.environ['PWD'] == os.getcwd() or os.path.realpath(os.environ['PWD']) == os.path.realpath(os.getcwd())\n"
                           "for k in (1, 2, 3): print('{\"id\": \"r0%d\", \"guess_min\": %d}' % (k, 5 * k))\n")
        guesses, cost = replay.ask_agent("opencode", self.REQS, "p/m", binary)
        self.assertEqual(guesses, {"r01": 5.0, "r02": 10.0, "r03": 15.0})
        self.assertEqual(cost["calls"], 1)

    def test_codex_answer_in_the_last_message_file(self):
        binary = self.fake("import sys\n"
                           "out = sys.argv[sys.argv.index('-o') + 1]\n"
                           "assert '-s' in sys.argv and sys.argv[sys.argv.index('-s') + 1] == 'read-only'\n"
                           "open(out, 'w').write('\\n'.join('{\"id\": \"r0%d\", \"guess_min\": 4}' % k for k in (1, 2, 3)))\n"
                           "print('chatter that is not an answer')\n")
        guesses, _cost = replay.ask_agent("codex", self.REQS, None, binary)
        self.assertEqual(guesses, {"r01": 4.0, "r02": 4.0, "r03": 4.0})

    def replay_folders(self):
        return {n for n in os.listdir(tempfile.gettempdir()) if n.startswith("reckon-replay-")}

    def test_a_failing_agent_stops_with_its_message_and_cleans_up(self):
        before = self.replay_folders()
        binary = self.fake("import sys\nsys.stderr.write('no key configured')\nsys.exit(3)\n")
        with self.assertRaises(SystemExit) as ctx:
            replay.ask_agent("codex", self.REQS, None, binary)
        self.assertIn("no key configured", str(ctx.exception))
        self.assertEqual(self.replay_folders(), before)

    def test_a_silent_agent_times_out_and_cleans_up(self):
        before = self.replay_folders()
        binary = self.fake("import time\ntime.sleep(30)\n")
        saved = replay.AGENT_TIMEOUT_S
        replay.AGENT_TIMEOUT_S = 1
        self.addCleanup(setattr, replay, "AGENT_TIMEOUT_S", saved)
        with self.assertRaises(SystemExit) as ctx:
            replay.ask_agent("opencode", self.REQS, None, binary)
        self.assertIn("no answer", str(ctx.exception))
        self.assertEqual(self.replay_folders(), before)

    def test_codex_gets_the_prompt_on_stdin(self):
        binary = self.fake("import sys\n"
                           "assert sys.argv[-1] == '-'\n"
                           "text = sys.stdin.read()\n"
                           "assert 'Do not use any tools' in text and '### r01' in text\n"
                           "out = sys.argv[sys.argv.index('-o') + 1]\n"
                           "open(out, 'w').write('{\"id\": \"r01\", \"guess_min\": 2}')\n")
        guesses, _ = replay.ask_agent("codex", self.REQS, None, binary)
        self.assertEqual(guesses, {"r01": 2.0})

    def test_adapters_skip_the_guessing_calls_own_sessions(self):
        from adapters.common import replay_folder
        self.assertTrue(replay_folder("/tmp/reckon-replay-abc123"))
        self.assertTrue(replay_folder("/tmp/reckon-replay-abc123/"))
        self.assertFalse(replay_folder("/tmp/my-reckon-replay"))
        self.assertFalse(replay_folder(None))

    def test_actuals_keep_cost_fields(self):
        import reckon
        for key in ("provider", "branch", "tokens", "cost_usd"):
            self.assertIn(key, reckon.HISTORY_KEYS)
        m = {"agent_min": 3, "branch": "feat/ACME-123-customer", "tokens": 10}
        self.assertEqual(reckon._stored(m)["branch"], "feat/ACME-123-customer")
        os.environ["RECKON_HASH_TITLES"] = "1"
        try:
            hashed = reckon._stored(m)["branch"]
        finally:
            del os.environ["RECKON_HASH_TITLES"]
        self.assertTrue(hashed.startswith("sha1:"))
        self.assertNotIn("ACME", hashed)


if __name__ == "__main__":
    unittest.main()
