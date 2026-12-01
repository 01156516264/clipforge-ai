import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["CLIPFORGE_DATA_DIR"] = tempfile.mkdtemp(prefix="clipforge-test-data-")
os.environ["CLIPFORGE_MEDIA_DIR"] = tempfile.mkdtemp(prefix="clipforge-test-media-")
os.environ["CLIPFORGE_DB"] = str(Path(os.environ["CLIPFORGE_DATA_DIR"]) / "test.sqlite3")

import app  # noqa: E402


class ClipForgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.init_db()

    def test_password_hashing(self):
        stored = app.hash_password("secret123")
        self.assertTrue(app.verify_password("secret123", stored))
        self.assertFalse(app.verify_password("wrong", stored))

    def test_plans_seeded_with_required_credits(self):
        credits = {p["slug"]: int(p["credits"]) for p in app.list_plans()}
        self.assertEqual(credits["essential"], 5000)
        self.assertEqual(credits["pro"], 12000)
        self.assertEqual(credits["advanced"], 30000)
        self.assertEqual(credits["enterprise"], 75000)
        self.assertEqual(credits["ultra"], 165000)

    def test_script_and_scenes(self):
        script = app.generate_script("سر المحيط", "ar", "faceless_story", "science")
        scenes = app.split_scenes(script)
        self.assertGreaterEqual(len(scenes), 3)
        self.assertIn("سر المحيط", script)

    def test_plan_gating(self):
        conn = app.db()
        conn.execute("INSERT INTO users(email,name,password_hash,role,plan_slug,credits,is_active,created_at) VALUES(?,?,?,?,?,?,?,?)", ("gate@test.local", "Gate", app.hash_password("password123"), "user", "free", 500, 1, app.iso()))
        user = conn.execute("SELECT * FROM users WHERE email='gate@test.local'").fetchone()
        conn.close()
        ok, _msg = app.validate_job(user, "3d_animation", 30)
        self.assertFalse(ok)
        ok, _msg = app.validate_job(user, "faceless_story", 180)
        self.assertFalse(ok)
        ok, _msg = app.validate_job(user, "faceless_story", 30)
        self.assertTrue(ok)

    def test_create_project_deducts_credits(self):
        conn = app.db()
        conn.execute("INSERT INTO users(email,name,password_hash,role,plan_slug,credits,is_active,created_at) VALUES(?,?,?,?,?,?,?,?)", ("job@test.local", "Job", app.hash_password("password123"), "user", "pro", 12000, 1, app.iso()))
        conn.commit()
        user = conn.execute("SELECT * FROM users WHERE email='job@test.local'").fetchone()
        conn.close()
        pid = app.create_project(user, {"title": "اختبار", "topic": "اختبار سريع", "language": "ar", "format": "faceless_story", "category": "science", "target_duration_sec": 15, "include_music": "1"})
        conn = app.db()
        after = conn.execute("SELECT credits FROM users WHERE id=?", (user["id"],)).fetchone()["credits"]
        project = conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        conn.close()
        self.assertLess(int(after), 12000)
        self.assertEqual(project["status"], "queued")


if __name__ == "__main__":
    unittest.main()
