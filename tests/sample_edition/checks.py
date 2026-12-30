"""Checks of this edition for its own cases."""
import re

from munin_bench.userfail.checks import register_category, register_check

register_category("wrong_price")


@register_check("names_price", needs=("eur",))
def names_price(params, record):
    ok = re.search(rf"\b{params['eur']}\b", record["turns"][-1]["answer"]) is not None
    return ok, "" if ok else "price not named"
