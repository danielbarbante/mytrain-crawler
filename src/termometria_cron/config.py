import re
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

RAIZ = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- MyTrain (seção 2 dos requisitos) ---------------------------------------------------------------------
    mytrain_url: str = "https://www.mytrain.com.br/mytrain2/mytrain/"
    mytrain_id: int = 204
    mytrain_usuario: SecretStr
    mytrain_senha: SecretStr
    # CAs + intermediário que o servidor não envia (ferramentas/montar_bundle.py). Nunca desligar a verificação.
    mytrain_ca_bundle: str = str(RAIZ / "certs" / "mytrain-bundle.pem")

    # Hashes de política e permutação: mudam a cada versão do site (V:2.0-105 em 04/12/2026). Ficam em
    # configuração para trocar sem novo build quando a Frontech publicar outra versão (risco 9).
    gwt_permutation: str = "0FE60D530D946604B01A8180F2813004"
    politica_usuario: str = "0C1D5DFF08FEFE6D820407BED89D10C6"
    politica_local: str = "888AA30BD59B1B2AFD63C9E9BCAE1AD2"
    politica_multimetro: str = "072DB96BD9388E997EA9DC90C4E7C761"

    # R7: carga no servidor de origem.
    min_pausa_s: float = 1.0
    timeout_s: float = 60.0
    tentativas: int = 3
    backoff_base_s: float = 2.0

    # --- Banco ------------------------------------------------------------------------------------------------
    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "quasar_infra_db"
    db_user: str
    db_password: SecretStr
    db_schema: str = "mrs"
    # Tabela (no mesmo schema) que já tem os termômetros com a localização. O job só LÊ dela.
    pontos_tabela: str = "pontos_termometros"
    # Coluna de pontos_termometros que identifica o termômetro e qual dado do MyTrain casa com ela:
    # id_local (10685) | sigla ("FDE", última palavra do nome) | nome | controladora ("20197") | codigo_local.
    # PONTOS_COLUNA vazio = usa a coluna id_local se ela existir; senão só registra um aviso (não liga).
    pontos_coluna: str = ""
    pontos_chave_sensor: str = "id_local"
    ambiente: str = "local"  # dimensão das métricas

    # --- Regras do job ----------------------------------------------------------------------------------------
    fuso: str = "America/Sao_Paulo"
    historico_desde: str = "2026-09"  # R6: primeiro mês com dados no MyTrain
    qtde_locais: int = 2000  # seção 4.2
    temp_min_c: float = -10.0  # R11
    temp_max_c: float = 80.0
    tolerancia_futuro_min: int = 10  # R11: margem para relógio da controladora
    horas_sem_leitura_alerta: float = 3.0  # R9b

    @field_validator("db_schema", "pontos_tabela")
    @classmethod
    def _identificador(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", v):
            raise ValueError("identificador SQL inválido")
        return v

    @field_validator("pontos_coluna")
    @classmethod
    def _coluna(cls, v: str) -> str:
        if v and not re.fullmatch(r"[a-z_][a-z0-9_]*", v):
            raise ValueError("PONTOS_COLUNA inválido")
        return v

    @field_validator("pontos_chave_sensor")
    @classmethod
    def _chave(cls, v: str) -> str:
        if v not in {"id_local", "sigla", "nome", "controladora", "codigo_local"}:
            raise ValueError("PONTOS_CHAVE_SENSOR deve ser id_local, sigla, nome, controladora ou codigo_local")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
