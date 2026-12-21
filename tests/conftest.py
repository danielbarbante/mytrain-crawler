import gzip
import json
from pathlib import Path

import pytest

from termometria_cron.config import Settings

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(nome: str) -> str:
    return gzip.decompress((FIXTURES / nome).read_bytes()).decode("utf-8")


def resposta_gwt(valores_em_ordem_de_leitura: list, strings: list[str]) -> str:
    """Monta um //OK GWT-RPC a partir dos valores na ordem em que o leitor os consome (de trás para frente)."""
    vetor = list(reversed(valores_em_ordem_de_leitura)) + [strings, 0, 7]
    return "//OK" + json.dumps(vetor, ensure_ascii=False, separators=(",", ":"))


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        mytrain_usuario="usuario-teste",
        mytrain_senha="senha-teste",
        db_user="x",
        db_password="x",
        min_pausa_s=0,
        backoff_base_s=0,
    )
