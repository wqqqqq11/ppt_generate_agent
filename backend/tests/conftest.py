import logging

import pytest
from fastapi.testclient import TestClient

from app.core.logging import TaskContextFilter
from app.core.settings import Settings
from app.main import create_app
from app.repositories.database import Base
from app.repositories.models import Workspace


@pytest.fixture
def application_logs(caplog):
    logger = logging.getLogger("ppt_agent")
    context_filter = TaskContextFilter()
    caplog.set_level(logging.INFO, logger="ppt_agent")
    caplog.handler.addFilter(context_filter)
    logger.addHandler(caplog.handler)
    try:
        yield caplog
    finally:
        logger.removeHandler(caplog.handler)
        caplog.handler.removeFilter(context_filter)


@pytest.fixture
def environment(tmp_path):
    settings = Settings(
        _env_file=None,
        app_profile="test",
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        data_root=tmp_path / "data",
    )
    app = create_app(settings)
    Base.metadata.create_all(app.state.engine)
    with app.state.sessions() as db:
        db.add(Workspace(id=1))
        db.commit()
    yield app, settings
    app.state.engine.dispose()


@pytest.fixture
def client(environment):
    app, _ = environment
    with TestClient(app) as client:
        yield client


@pytest.fixture
def doc(client):
    response = client.post("/api/decks", json={"idempotencyKey": "create-sample-1"})
    assert response.status_code == 201, response.text
    return response.json()
