"""Dry-run B1 catalog guards. No network, GPU, database or credentials."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "hub"))
import registration as gen


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.seed = Path(temp.name)
        image, = re.findall(r"^    image: (\S+)$", (HERE / "compose.wangp.yaml").read_text(), re.M)
        self.proof = dict(checked_utc=datetime.now(timezone.utc).isoformat(),
                          engine=gen.profile.ENGINE, aliases=gen.profile.ALIASES, image=image, sha256={})
        for mode in gen.profile.ALIASES:
            source = gen.profile.source_manifest("wan22", mode)
            source["installation_status"] = "installed"
            (self.seed / (source["id"] + ".manifest.json")).write_text(json.dumps(source))
            for row in source["files"]:
                self.proof["sha256"]["/weights/" + Path(row["path"]).name] = row["sha256"]

    def test_exact_profiles_and_rollback(self):
        self.assertEqual(len(self.proof["sha256"]), 10)
        for mode, alias in gen.profile.ALIASES.items():
            records = gen.records(self.seed, self.proof, mode)
            wf = records["workflow.json"]["workflow"]
            self.assertEqual(wf["model_alias"], alias)
            self.assertEqual("source_image" in wf["input_schema"]["required"], mode == "i2v")
            self.assertEqual(records["disable.json"], dict(records["policy.json"], enabled=False))
            target = self.seed / ("b1-" + alias + ".manifest.json")
            target.write_text("never overwrite")
            with self.assertRaises(SystemExit):
                gen.records(self.seed, self.proof, mode)
            self.assertEqual(target.read_text(), "never overwrite")

    def test_expired_future_retagged_and_wrong_mode(self):
        proof = self.seed / "proof"
        proof.write_text(json.dumps(self.proof))
        self.assertEqual(gen.read_proof(proof), self.proof)
        now = datetime.now(timezone.utc)
        for change in (dict(checked_utc=(now-timedelta(hours=25)).isoformat()),
                       dict(checked_utc=(now+timedelta(minutes=5)).isoformat()), dict(image="wrong"),
                       dict(engine="wrong"), dict(aliases={"t2v": "i2v"})):
            proof.write_text(json.dumps(dict(self.proof, **change)))
            with self.assertRaises(SystemExit):
                gen.read_proof(proof)

    def test_file_tamper_and_role_drift_stop_staging(self):
        for path in self.proof["sha256"]:
            altered = self.proof["sha256"].copy()
            altered[path] = "0"*64
            with self.assertRaises(SystemExit):
                gen.records(self.seed, dict(self.proof, sha256=altered), "i2v")
        path = self.seed / "b1-wan22-t2v-p40.manifest.json"
        source = json.loads(path.read_text())
        source["permissions"]["visible_to"].append("guest")
        path.write_text(json.dumps(source))
        with self.assertRaises(SystemExit):
            gen.records(self.seed, self.proof, "t2v")


if __name__ == "__main__":
    unittest.main()
