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
        self.assertEqual(agents["codex"]["cost_usd_total"], 2.5)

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
        bad = subprocess.run([sys.executable, os.path.join(SCRIPTS, "report.py"), "--history", hist, "--by", "colour"],
                             capture_output=True, text=True, timeout=60)
        self.assertNotEqual(bad.returncode, 0)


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

    def test_a_failing_agent_stops_with_its_message(self):
        binary = self.fake("import sys\nsys.stderr.write('no key configured')\nsys.exit(3)\n")
        with self.assertRaises(SystemExit) as ctx:
            replay.ask_agent("codex", self.REQS, None, binary)
        self.assertIn("no key configured", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
