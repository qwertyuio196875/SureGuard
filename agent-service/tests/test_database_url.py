"""数据库连接串构造与 Alembic ini 插值的纯逻辑验证（不依赖 Docker/外部服务）。"""
import pytest
from alembic.config import Config
from sqlalchemy.engine import make_url

from app.core.config import DatabaseSettings

pytestmark = pytest.mark.unit

# 明显的测试专用占位口令，不是任何真实凭据
_TEST_PASSWORD = "p@ss:%/word#1"


def _settings_for(password: str) -> DatabaseSettings:
    return DatabaseSettings(
        **{
            "DB_HOST": "127.0.0.1",
            "DB_PORT": 5432,
            "DB_NAME": "insurance",
            "DB_USER": "ins@user",
            "DB_PASSWORD": password,
        }
    )


def test_build_url_includes_database_and_encodes_special_chars() -> None:
    """build_url 必须包含库名并正确转义凭据，url/checkpoint_url 共用同一实现。"""
    settings = _settings_for(_TEST_PASSWORD)
    url = settings.build_url("postgresql+psycopg")
    parsed = make_url(url)
    assert parsed.database == "insurance"
    assert parsed.username == "ins@user"
    assert parsed.password == _TEST_PASSWORD
    assert "%" in url
    assert settings.url.endswith("/insurance")
    assert settings.checkpoint_url.endswith("/insurance")


@pytest.mark.parametrize(
    "password", ["p@ss:%/word#1", "a:b/c@d%e#f", "plain"]
)
def test_alembic_main_option_roundtrip(password: str) -> None:
    """含 % 的编码连接串经 set_main_option 往返后必须与原串完全一致。"""
    url = _settings_for(password).build_url("postgresql+psycopg")
    cfg = Config()
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    assert cfg.get_main_option("sqlalchemy.url") == url
