import os
print("FILES:", os.getcwd(), sorted(os.listdir(".")), flush=True)
import asyncio
import inspect
import logging
import os
import threading

from waitress import serve

logging.getLogger("httpx").setLevel(logging.WARNING)

from web import app
import bot
import marketing_bot
try:
    import cdk_bot
except Exception as _e:          # the CDK bot must never stop the store bot
    cdk_bot = None
    logging.getLogger("run").error("cdk_bot failed to load: %r", _e)


def run_web():
    serve(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))


if __name__ == "__main__":
    threading.Thread(target=run_web, daemon=True).start()
    marketing_bot.start()
    if cdk_bot:
        try:
            cdk_bot.start()
        except Exception as _e:
            logging.getLogger("run").error("cdk_bot failed to start: %r", _e)
    # >>> alpha1 (remove everything with: python alpha1/uninstall.py)
    try:
        import alpha1
        alpha1.start()
    except Exception as _e:              # Alpha 1 must never stop the store bot
        logging.getLogger("run").error("alpha1 failed to start: %r", _e)
    # <<< alpha1
    result = bot.main()
    if inspect.iscoroutine(result):
        asyncio.run(result)
