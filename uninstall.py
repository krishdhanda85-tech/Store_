"""Removes EVERY trace of Alpha 1 from the project.
Run from the project root:   python alpha1/uninstall.py          (asks for confirmation)
                             python alpha1/uninstall.py --yes    (no question)
                             python alpha1/uninstall.py --keep-data   (keep alpha1.db)
What it does: 1) deletes alpha1.db (+ -wal/-shm)  2) removes the marked blocks from run.py and requirements.txt
3) deletes the alpha1/ folder  4) lists the Railway variables you must delete by hand."""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


def strip_blocks(path):
    if not os.path.exists(path):
        return False
    out, skip, changed = [], False, False
    for line in open(path, encoding="utf-8").read().splitlines(keepends=True):
        if ">>> alpha1" in line:
            skip = changed = True
            continue
        if "<<< alpha1" in line:
            skip = False
            continue
        if not skip:
            out.append(line)
    if changed:
        open(path, "w", encoding="utf-8").write("".join(out))
    return changed


def main():
    yes = "--yes" in sys.argv
    keep = "--keep-data" in sys.argv
    if not yes and input("Remove Alpha 1 completely? type YES: ").strip() != "YES":
        raise SystemExit("Cancelled.")
    from alpha1 import config
    names = list(config.ENV_NAMES)
    if not keep:
        for suffix in ("", "-wal", "-shm"):
            f = config.DB_PATH + suffix
            if os.path.exists(f):
                os.remove(f)
                print("deleted", f)
    for f in ("run.py", "requirements.txt"):
        print(f"{f}: block removed" if strip_blocks(os.path.join(ROOT, f)) else f"{f}: nothing to remove")
    shutil.rmtree(HERE, ignore_errors=True)
    print("deleted folder", HERE)
    print("\nNow delete these variables in Railway (Variables tab):\n  " + "\n  ".join(names))
    print("\nAlso: delete the Alpha 1 bot in @BotFather (/deletebot) and remove it from Git history if you want 0 traces.")


if __name__ == "__main__":
    main()
