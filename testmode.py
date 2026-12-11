"""Test purchases: orders of the Telegram IDs in the TEST_USER_IDS variable never count as sales / revenue / profit.

Railway variable:  TEST_USER_IDS = 123456789            (your own Telegram ID; several IDs: 111,222)
The order itself is still created normally (so you can test the whole buy -> key -> redeem flow),
it is only left out of the profit / revenue numbers.  Leave the variable empty when you are done testing.
"""
import os
import re


def ids():
    return sorted({int(x) for x in re.findall(r"\d+", os.getenv("TEST_USER_IDS", "") or "")})


def not_in(col="user_id"):
    """SQL fragment ' AND <col> NOT IN (...)' (empty when no test IDs are set). IDs are integers only."""
    x = ids()
    return f" AND {col} NOT IN ({','.join(str(i) for i in x)})" if x else ""
