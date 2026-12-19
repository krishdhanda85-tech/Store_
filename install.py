"""Adds Alpha 1 to the old project (safe to run twice).
Run from the project root:   python alpha1/install.py
It changes only two files, each with a clearly marked block:  run.py  and  requirements.txt"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RUN_BLOCK = '''    # >>> alpha1 (remove everything with: python alpha1/uninstall.py)
    try:
        import alpha1
        alpha1.start()
    except Exception as _e:              # Alpha 1 must never stop the store bot
        logging.getLogger("run").error("alpha1 failed to start: %r", _e)
    # <<< alpha1
'''
REQ_BLOCK = '''# >>> alpha1
aiogram>=3.22,<4
aiosqlite>=0.20
aiohttp>=3.9
# <<< alpha1
'''


def main():
    run_py = os.path.join(ROOT, "run.py")
    req = os.path.join(ROOT, "requirements.txt")
    src = open(run_py, encoding="utf-8").read()
    if ">>> alpha1" not in src:
        anchor = "    result = bot.main()"
        if anchor not in src:
            raise SystemExit("run.py has no 'result = bot.main()' line - add the block from alpha1/README.md by hand.")
        src = src.replace(anchor, RUN_BLOCK + anchor, 1)
        open(run_py, "w", encoding="utf-8").write(src)
        print("run.py: block added")
    else:
        print("run.py: already installed")
    txt = open(req, encoding="utf-8").read()
    if ">>> alpha1" not in txt:
        if not txt.endswith("\n"):
            txt += "\n"
        open(req, "w", encoding="utf-8").write(txt + REQ_BLOCK)
        print("requirements.txt: lines added")
    else:
        print("requirements.txt: already installed")
    print("\nNow set in Railway Variables:  A1_BOT_TOKEN  and  A1_OWNER_ID  (see alpha1/README.md), then redeploy.")


if __name__ == "__main__":
    main()
