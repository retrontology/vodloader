import os
import tempfile

# vodloader.config reads the environment at import time, so point it at a
# throwaway directory before any test imports the package.
_tmp = tempfile.mkdtemp(prefix='vodloader-tests-')
os.environ['DOWNLOAD_DIR'] = os.path.join(_tmp, 'videos')
os.environ['DB_TYPE'] = 'sqlite'
os.environ['DB_PATH'] = os.path.join(_tmp, 'db.sqlite')

import pytest


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """A fresh, empty SQLite database for one test."""
    from vodloader import config
    path = tmp_path / 'db.sqlite'
    monkeypatch.setattr(config, 'DB_PATH', str(path))
    return path
