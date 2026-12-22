import pytest
from pydantic import ValidationError

from app.core.settings import Settings
from app.core.storage import LocalStorage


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


def test_production_settings_fail_closed(tmp_path):
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_profile="production",
            database_url="sqlite:///local.db",
            data_root=tmp_path,
        )
