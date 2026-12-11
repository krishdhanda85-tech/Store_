"""Test purchases: orders of the Telegram IDs listed as TEST USER IDS never count as sales / revenue / profit.

Set them in the web admin: /cdk-admin -> Settings -> "Test user IDs" (no Railway needed).
The variable TEST_USER_IDS still works too; both lists are added together.
The order itself is created normally (so you can test buy -> key -> redeem), it is only left out of the numbers.
"""
import os
import re


def ids(c=None):
    found = set(int(x) for x in re.findall(r"\d+", os.getenv("TEST_USER_IDS", "") or ""))
    if c is not None:
        try:
            r = c.execute("SELECT value FROM settings WHERE key='test_user_ids'").fetchone()
            if r and r[0]:
                found |= set(int(x) for x in re.findall(r"\d+", str(r[0])))
        except Exception:
            pass
    return sorted(found)


def not_in(col="user_id", c=None):
    """SQL fragment ' AND <col> NOT IN (...)' (empty when there are no test IDs). IDs are integers only."""
    x = ids(c)
    return f" AND {col} NOT IN ({','.join(str(i) for i in x)})" if x else ""
