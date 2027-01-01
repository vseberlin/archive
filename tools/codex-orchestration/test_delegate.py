import json
from pathlib import Path
import tempfile
import unittest
import subprocess
import uuid
from unittest.mock import patch
import delegate as d

class TestWorker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        def g(*args):
            return subprocess.check_output(["git", "-C", str(self.repo), *args], stderr=subprocess.DEVNULL)
        g("init")
        g("config", "user.email", "test@example.invalid")
        g("config", "user.name", "test")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "a.py").write_text("one = 1\n")
        g("add", ".")
        g("commit", "-m", "base")
        self.base = g("rev-parse", "HEAD").decode().strip()
        instructions = self.root / "instructions"
        instructions.write_text("No edit except assigned paths.")
        fake = self.root / "fake-codex"
        fake.write_text("""#!/usr/bin/env python3
import json,sys,os
from pathlib import Path
sys.stdin.read()
if os.getenv('EDIT'):
    Path(os.getenv('EDIT')).write_text('one = 2')
obj = {'verdict':'done','findings':['found'],'evidence':['src/a.py:1'],'checks':[],'limitations':[]}
Path(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps(obj))
for e in [{'type':'thread.started','thread_id':'mock'},
          {'type':'item.completed','item':{'type':'agent_message','text':json.dumps(obj)}},
          {'type':'turn.completed','usage':{'input_tokens':100,'output_tokens':20}}]:
    print(json.dumps(e))
""")
        fake.chmod(0o700)
        self.cfg = {"host": "home", "repo": str(self.repo), "root": str(self.root / "jobs"),
                    "instructions": str(instructions), "codex": str(fake),
                    "models": {r:["mock","low"] for r in ("scout","developer")},
                    "soft_tokens": {"scout": 1000, "developer": 1000},
                    "recipes": {"ok":["python3","-c","print('ok')"],"bad":["false"]}}
    def task(self, role="scout", **kw):
        return dict(id=uuid.uuid4().hex, host="home", role=role, base=self.base,
                    prompt="bounded task", timeout=5, **kw)
    def test_scout(self):
        r = d.worker(self.task(), self.cfg)
        self.assertEqual(r["status"], "completed", r)
        self.assertEqual(r["usage"]["input_tokens"], 100)
    def test_developer_patch(self):
        with patch.dict("os.environ", {"EDIT":"src/a.py"}):
            r = d.worker(self.task("developer", paths=["src/a.py"]), self.cfg)
        self.assertEqual(r["status"], "completed", r)
        self.assertTrue(r["patch"])
        self.assertEqual((self.repo / "src/a.py").read_text(), "one = 1\n")
        self.assertTrue((Path(self.cfg["root"]) / r["id"] / "changes.patch").exists())
    def test_scope_violation(self):
        with patch.dict("os.environ", {"EDIT":"src/a.py"}):
            r = d.worker(self.task("developer", paths=["src/b.py"]), self.cfg)
        self.assertEqual(r["status"], "failed")
        self.assertFalse(r["patch"])
    def test_runner(self):
        self.assertEqual(d.worker(self.task("runner", recipe="ok"), self.cfg)["status"], "completed")
        self.assertEqual(d.worker(self.task("runner", recipe="bad"), self.cfg)["status"], "failed")
    def test_invalid_path(self):
        with self.assertRaises(ValueError):
            d.validate_task(self.task("developer", paths=["src/../other"]))
    def test_bad_trace(self):
        p = self.root / "events"
        p.write_text(json.dumps({"type":"turn.failed"})+"\n")
        with self.assertRaises(ValueError):
            d.usage_from(p)
    def test_timeout(self):
        code = d.run_logged(["python3","-c","import time; time.sleep(10)"], self.root,
                            self.root/"out", self.root/"err", 0.1)
        self.assertEqual(code,124)
if __name__ == "__main__":
    unittest.main()
