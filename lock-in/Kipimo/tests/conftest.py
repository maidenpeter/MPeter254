import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kipimo import synth  # noqa: E402
from kipimo.db import connect  # noqa: E402
from kipimo.ingest.csv_import import import_folder  # noqa: E402


@pytest.fixture(scope="session")
def demo_conn(tmp_path_factory):
    d = tmp_path_factory.mktemp("demo")
    synth.generate(d / "csv")
    conn = connect(d / "demo.db")
    import_folder(conn, d / "csv")
    return conn


@pytest.fixture()
def empty_conn(tmp_path):
    return connect(tmp_path / "k.db")
