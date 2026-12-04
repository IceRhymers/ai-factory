"""Making a factory real: `aif plan` and `aif apply`.

Each provider reads its resources' live state, plans their changes, and
applies one change at a time. `run` puts them in order, shows the plan, asks,
and turns the result into an exit code.
"""
