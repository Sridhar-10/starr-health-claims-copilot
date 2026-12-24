"""Test configuration.

The tests never touch the real database, the SOAP service or the network:
settings are forced to inert values *before* the app is imported.
"""

import atexit
import os
import shutil
import tempfile

_STORAGE = tempfile.mkdtemp(prefix="starr-test-storage-")
atexit.register(shutil.rmtree, _STORAGE, ignore_errors=True)   # synthetic files only

# Assigned (not setdefault) so a developer's shell/.env cannot leak in.
os.environ["DATABASE_URL"] = "sqlite+pysqlite://"
os.environ["SOAP_BASE_URL"] = "https://soap.invalid"
os.environ["SOAP_USERNAME"] = "test-user"
os.environ["SOAP_PASSWORD"] = "test-password"
os.environ["STORAGE_DIR"] = _STORAGE
os.environ["ALLOW_PRIVATE_DOWNLOADS"] = "false"
os.environ["ACCESS_TOKEN"] = ""
os.environ["PROTECT_EVAL"] = "false"

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base


@pytest.fixture()
def db_session():
    """A fresh in-memory SQLite database per test."""
    import app.models  # noqa: F401  (register tables)

    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = factory()
    session.session_factory = factory   # for code that opens its own sessions
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
