import pytest
from pydantic import ValidationError

from app.core.settings import Settings
from app.core.storage import LocalStorage
from app.schemas.document import Doc
from app.services.sample import make_sample


@pytest.mark.parametrize(
    "key", ["../secret", "/etc/passwd", "C:/secret", "x\\..\\secret", "//server/share", "a/../b"]
)
def test_storage_rejects_escape(tmp_path, key):
    storage = LocalStorage(tmp_path)
    with pytest.raises(ValueError):
        storage.publish(key, b"data")


def test_immutable_storage(tmp_path):
    storage = LocalStorage(tmp_path)
    digest = storage.publish("data/assets/id/original.png", b"first")
    assert storage.publish("data/assets/id/original.png", b"first") == digest
    with pytest.raises(ValueError):
        storage.publish("data/assets/id/original.png", b"second")
    assert storage.path("data/assets/id/original.png").read_bytes() == b"first"


def test_contract_rejects_duplicates_and_bad_table():
    document, _ = make_sample()
    data = document.model_dump()
    data["pages"][1]["elements"][0]["id"] = data["pages"][0]["elements"][0]["id"]
    with pytest.raises(ValidationError):
        Doc.model_validate(data)
    data = document.model_dump()
    data["pages"][3]["elements"][1]["rows"][0].pop()
    with pytest.raises(ValidationError):
        Doc.model_validate(data)


def test_production_settings_fail_closed(tmp_path):
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_profile="production",
            database_url="sqlite:///local.db",
            data_root=tmp_path,
        )
