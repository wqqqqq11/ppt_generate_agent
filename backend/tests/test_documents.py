from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.repositories.models import Command, Deck, Outbox, Revision


def request_command(client, doc, operations, key="edit-1", base=None):
    return client.post(
        f"/api/decks/{doc['docId']}/commands",
        json={
            "baseRevision": base or doc["revision"],
            "idempotencyKey": key,
            "reason": "测试修改",
            "operations": operations,
        },
    )


def test_shared_workspace_access_and_cross_site_write_rejection(environment, client, doc):
    app, _ = environment
    with TestClient(app) as another_browser:
        assert another_browser.cookies == {}
        document_id = doc["docId"]
        assert another_browser.get(f"/api/decks/{document_id}").json() == doc
        assert another_browser.get(f"/api/decks/{document_id}/history").status_code == 200
        assert another_browser.get(f"/api/assets/{doc['assets'][0]['id']}").status_code == 200
        assert [deck["id"] for deck in another_browser.get("/api/decks").json()] == [document_id]
        assert another_browser.get("/api/auth/session").status_code == 404
    assert (
        client.post(
            "/api/decks",
            json={"idempotencyKey": "cross-site"},
            headers={"Origin": "https://unrelated.test"},
        ).status_code
        == 403
    )


def test_revision_idempotency_and_history(client, doc, environment):
    operations = [{"op": "renameDeck", "title": "新的课件名称"}]
    first = request_command(client, doc, operations)
    assert first.status_code == 200, first.text
    assert first.json()["revision"] == 2
    assert request_command(client, doc, operations).json() == first.json()
    assert (
        request_command(client, doc, [{"op": "renameDeck", "title": "different"}]).status_code
        == 409
    )
    stale = request_command(client, doc, operations, key="other")
    assert stale.status_code == 409
    assert stale.json()["code"] == "revision_conflict"
    original = client.get(f"/api/decks/{doc['docId']}?revision=1").json()
    assert original["title"] == doc["title"]
    restored = request_command(
        client, first.json(), [{"op": "restoreRevision", "revision": 1}], key="restore"
    )
    assert restored.status_code == 200
    assert restored.json()["revision"] == 3
    assert restored.json()["title"] == doc["title"]
    app, _ = environment
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Revision)) == 3
        assert db.scalar(select(func.count()).select_from(Command)) == 3


def test_atomic_failure_and_no_unknown_operations(client, doc):
    response = request_command(
        client,
        doc,
        [
            {"op": "renameDeck", "title": "must roll back"},
            {"op": "setNotes", "pageId": "missing", "notes": "x"},
        ],
    )
    assert response.status_code == 422
    current = client.get(f"/api/decks/{doc['docId']}").json()
    assert current["revision"] == 1 and current["title"] == doc["title"]
    invalid = request_command(client, doc, [{"op": "writePath", "path": "../../file"}])
    assert invalid.status_code == 422


def test_create_idempotency_and_export_outbox(client, doc, environment):
    again = client.post("/api/decks", json={"idempotencyKey": "create-sample-1"})
    assert again.json()["docId"] == doc["docId"]
    request = {"revision": 1, "idempotencyKey": "export-1", "acceptLossy": False}
    endpoint = f"/api/decks/{doc['docId']}/exports"
    assert client.post(endpoint, json=request).status_code == 422
    request["acceptLossy"] = True
    created = client.post(endpoint, json=request)
    assert created.status_code == 202
    assert client.post(endpoint, json=request).json()["id"] == created.json()["id"]
    with environment[0].state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Outbox)) == 1
        assert db.scalar(select(func.count()).select_from(Deck)) == 1
    assert client.get(f"/api/exports/{created.json()['id']}/download").status_code == 409
    assert (
        client.post(f"/api/exports/{created.json()['id']}/cancel", json={}).json()["status"]
        == "cancelled"
    )
