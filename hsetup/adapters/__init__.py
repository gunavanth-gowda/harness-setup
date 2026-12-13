"""One module per harness. Adding a harness = adding a module with the same functions."""
from . import claude, codex

ADAPTERS = {m.NAME: m for m in (claude, codex)}


def get(name):
    try:
        return ADAPTERS[name]
    except KeyError:
        raise SystemExit("unknown harness %r (known: %s)" % (name, ", ".join(ADAPTERS)))
