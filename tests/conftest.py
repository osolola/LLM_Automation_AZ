from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FHX = ROOT / "data" / "input" / "_EM-CIPDRN-CL.fhx"
CLASS = "_EM-CIPDRN-CL"

needs_fhx = pytest.mark.skipif(not FHX.exists(), reason="data/input/_EM-CIPDRN-CL.fhx not present (NDA data, gitignored)")


@pytest.fixture(scope="session")
def chunk_run(tmp_path_factory):
    from src.ingest.chunk import run_chunker

    return run_chunker(FHX, CLASS, tmp_path_factory.mktemp("chunks"))


@pytest.fixture(scope="session")
def chunk_dir(chunk_run):
    return chunk_run.out_dir
