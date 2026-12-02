"""Plugin loader for Command Center."""

import importlib
import os
import pkgutil

from cc_plugins.base import Plugin


def load_plugins():
    """Auto-discover and instantiate all Plugin subclasses in cc_plugins/."""
    pkg_dir = os.path.dirname(__file__)
    for _, mod_name, is_pkg in pkgutil.iter_modules([pkg_dir]):
        if is_pkg or mod_name == "base":
            continue
        importlib.import_module(f"cc_plugins.{mod_name}")

    instances = [cls() for cls in Plugin.__subclasses__()]
    instances.sort(key=lambda p: (p.order, p.id))
    return instances
