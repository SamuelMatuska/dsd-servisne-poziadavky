"""NODE_ID je povinný: uzol bez identity nesmie nabehnúť (inak by vytváral záznamy s nesprávnym pôvodom)."""
import os
import subprocess
import sys

import pytest


def _import_config(node_id):
    env = {k: v for k, v in os.environ.items() if k != "NODE_ID"}
    if node_id is not None:
        env["NODE_ID"] = node_id
    return subprocess.run([sys.executable, "-c", "import app.config"], env=env, capture_output=True, text=True)


@pytest.mark.parametrize("node_id", [None, "", "X", "a"])
def test_invalid_node_id_fails_fast(node_id):
    r = _import_config(node_id)
    assert r.returncode != 0
    assert "NODE_ID" in r.stderr


@pytest.mark.parametrize("node_id", ["A", "B", "C"])
def test_valid_node_id_accepted(node_id):
    assert _import_config(node_id).returncode == 0
