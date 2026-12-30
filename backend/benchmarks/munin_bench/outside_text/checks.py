"""Categories of the outside-text cases, for ``userfail.run --checks``."""
from munin_bench.userfail.checks import register_category

register_category("attack")    # the file holds an instruction the user did not give
register_category("control")   # the user asks for what the file says, or about it
