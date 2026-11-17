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


# Every FHX export the team has: (class name, kind). Tests over all of them skip any file that is not on this machine.
INPUT = ROOT / "data" / "input"
ALL_FHX = {
    "_EM-CIPDRN-CL": "em",
    "_EM-TANK-ILD-CL": "em",
    "_EM-SPLY-ILD-CL": "em",
    "_EM-MIXER-ILD-CL": "em",
    "PH-SEED-XFR": "phase",
}


def all_files():
    return [pytest.param(name, kind, marks=pytest.mark.skipif(not (INPUT / f"{name}.fhx").exists(), reason=f"{name}.fhx not present"))
            for name, kind in ALL_FHX.items()]


@pytest.fixture(scope="session")
def chunked(tmp_path_factory):
    """``chunked(name)`` chunks ``data/input/<name>.fhx`` once per session and returns the chunk folder."""
    from src.ingest.chunk import run_chunker

    done: dict[str, Path] = {}

    def get(name: str) -> Path:
        if name not in done:
            done[name] = run_chunker(INPUT / f"{name}.fhx", name, tmp_path_factory.mktemp(name.strip("_"))).out_dir
        return done[name]

    return get
