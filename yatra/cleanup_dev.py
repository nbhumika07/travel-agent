"""One-shot reset of the approved 34 development trips. Stop the app first."""
import sqlite3
from pathlib import Path
import sys

IDS = """cc4c5ed59736 8891b6ab92a6 be2054a5eaf2 1257818ef42b 57fcbba1f7bc b871a42454dc 3cec97833006 57dfb2713908 30f0318dc1f6 82c936da0c04 f53dedff57c4 04f3c7284c55 e397c7e74d1c 903e22de1cf8 4fdceea4a4d6 ec265d4a600a a1125aa96524 d3e35ea7769c 4dc725aac70d d3e9acb46369 087d926e1f6c 2e5e85bad129 52289fb54297 6b234f8fd46a 4163af2888c9 43c4fc0748ec 0f160469ec0d a249bc54d998 4c4875360689 f1eeb1eaafb6 e8c35f282134 c2f264bea038 ac6dba7091d3 458f28f285e3""".split()


def reset(path, apply=False):
    backup = path.with_name("before-reset-20261213.sqlite")
    with sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        found = dict(db.execute("SELECT id,current_version FROM trips"))
        selected = set(found).intersection(IDS)
        print("Approved trips present", len(selected))
        if not apply or not selected:
            return
        if len(selected) != 34 or sum(found[i] for i in selected) != 36:
            raise RuntimeError("Snapshot changed, review before proceeding")
        backup.touch(exist_ok=False)
        with sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True) as src, sqlite3.connect(backup) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone() != ("ok",) or dict(
                    dst.execute("SELECT id,current_version FROM trips")) != found:
                raise RuntimeError("Backup verification failed")
        db.executemany("DELETE FROM trips WHERE id=?", [(i,) for i in selected])
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Foreign key check failed")
        print("Verified backup", backup, "Remaining trips", db.execute("SELECT count(*) FROM trips").fetchone())


if __name__ == "__main__":
    reset(Path(__file__).parent / "instance/yatra.db", sys.argv[1:] == ["--apply"])
