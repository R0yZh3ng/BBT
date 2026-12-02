import re
from pathlib import Path

SRC = Path(__file__).parents[1] / "src" / "dock"


def test_futu_module_is_read_only():
    code = (SRC / "futu_src.py").read_text()
    code = re.sub(r'""".*?"""', "", code, flags=re.S)  # ignore the docstring
    for banned in ("place_order", "modify_order", "unlock_trade", "cancel"):
        assert banned not in code
