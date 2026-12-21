from __future__ import annotations

import logging
import time
from datetime import datetime

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import RAIZ, Settings
from .leituras import Leitura
from .locais import Sensor

log = logging.getLogger(__name__)

LOCK_KEY = 727_002  # pg_advisory_lock: uma rodada por vez (R1). 727_001 é do webtrack-cron.


def sigla(nome: str) -> str:
    """"Termômetro FDE" → "FDE"."""
    partes = (nome or "").split()
    return partes[-1].upper() if partes else ""


def valor_chave(sensor: Sensor, chave: str) -> str | None:
    if chave == "id_local":
        return str(sensor.id_local)
    if chave == "sigla":
        return sigla(sensor.nome) or None
    return getattr(sensor, chave)


class Database:
    def __init__(self, settings: Settings):
        self.s = settings
        self.schema = settings.db_schema
        # autocommit=True é o modo em que `with conn.transaction()` é uma transação de verdade (lição do
        # webtrack-cron: sem isso tudo vira SAVEPOINT de uma transação implícita que o close() desfaz).
        self.conn = psycopg.connect(
            host=settings.db_host, port=settings.db_port, dbname=settings.db_name, user=settings.db_user,
            password=settings.db_password.get_secret_value(), row_factory=dict_row, autocommit=True,
            connect_timeout=30, application_name="termometria-cron",
        )

    def close(self) -> None:
        self.conn.close()

    # -- infra ----------------------------------------------------------------------------------------------------

    def init_schema(self) -> None:
        sql = (RAIZ / "sql" / "001_schema.sql").read_text(encoding="utf-8")
        with self.conn.transaction():
            self.conn.execute(sql.replace("{schema}", self.schema))

    def try_lock(self) -> bool:
        return bool(self.conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_KEY,)).fetchone()["ok"])

    def lock(self, espera_max_s: float, intervalo_s: float = 10.0) -> bool:
        fim = time.monotonic() + espera_max_s
        while True:
            if self.try_lock():
                return True
            if time.monotonic() >= fim:
                return False
            time.sleep(intervalo_s)

    # -- execuções (R8) ---------------------------------------------------------------------------------------

    def abrir_execucao(self, comando: str, iniciado_em: datetime, status: str = "rodando") -> int:
        return self.conn.execute(
            f"INSERT INTO {self.schema}.termometria_execucoes (comando, iniciado_em, status) "
            f"VALUES (%s, %s, %s) RETURNING id",
            (comando, iniciado_em, status),
        ).fetchone()["id"]

    def fechar_execucao(self, id_: int, *, status: str, sensores: int | None, leituras_novas: int | None,
                        descartadas: int | None, chamadas: int | None, erro: str | None, detalhes) -> None:
        self.conn.execute(
            f"""UPDATE {self.schema}.termometria_execucoes
                SET finalizado_em = now(), status = %s, sensores = %s, leituras_novas = %s, descartadas = %s,
                    chamadas = %s, erro = %s, detalhes = %s
                WHERE id = %s""",
            (status, sensores, leituras_novas, descartadas, chamadas, erro, Jsonb(detalhes), id_),
        )

    def falhas_seguidas(self) -> int:
        """Quantas rodadas do ciclo seguidas, das mais recentes para trás, terminaram em erro (R9a)."""
        linhas = self.conn.execute(
            f"""SELECT status FROM {self.schema}.termometria_execucoes
                WHERE comando = 'ciclo' AND status IN ('ok', 'parcial', 'erro')
                ORDER BY iniciado_em DESC LIMIT 20"""
        ).fetchall()
        n = 0
        for r in linhas:
            if r["status"] != "erro":
                break
            n += 1
        return n

    # -- sensores (R3) ----------------------------------------------------------------------------------------

    def sensores_atualizados_desde(self, desde: datetime) -> bool:
        r = self.conn.execute(
            f"SELECT count(*) AS n FROM {self.schema}.termometria_sensores WHERE visto_em >= %s", (desde,)
        ).fetchone()
        return r["n"] > 0

    def sensores_ativos(self) -> list[dict]:
        return self.conn.execute(
            f"SELECT id_local, nome, ramal, km FROM {self.schema}.termometria_sensores WHERE ativo ORDER BY id_local"
        ).fetchall()

    def gravar_sensores(self, sensores: list[Sensor], visto_em: datetime) -> dict:
        """Upsert dos termômetros listados; quem sumiu fica ativo = false (não é apagado)."""
        coluna, chave = self._coluna_pontos()
        ids = [s.id_local for s in sensores]
        with self.conn.transaction():
            for s in sensores:
                ponto = valor_chave(s, chave) if coluna else None
                self.conn.execute(
                    f"""INSERT INTO {self.schema}.termometria_sensores
                            (id_local, nome, codigo_local, controladora, gerencia, ramal, km, ponto_chave, ativo,
                             visto_em, atualizado_em)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, true, %s, now())
                        ON CONFLICT (id_local) DO UPDATE SET
                            nome = EXCLUDED.nome, codigo_local = EXCLUDED.codigo_local,
                            controladora = EXCLUDED.controladora, gerencia = EXCLUDED.gerencia,
                            ramal = EXCLUDED.ramal, km = EXCLUDED.km,
                            ponto_chave = COALESCE(EXCLUDED.ponto_chave, {self.schema}.termometria_sensores.ponto_chave),
                            ativo = true, visto_em = EXCLUDED.visto_em, atualizado_em = now()""",
                    (s.id_local, s.nome, s.codigo_local, s.controladora, s.gerencia, s.ramal, s.km, ponto, visto_em),
                )
            desativados = self.conn.execute(
                f"""UPDATE {self.schema}.termometria_sensores SET ativo = false, atualizado_em = now()
                    WHERE ativo AND NOT (id_local = ANY(%s)) RETURNING id_local""",
                (ids,),
            ).fetchall()
        sem_ponto = self._sem_ponto(coluna, chave) if coluna else None
        if desativados:
            log.warning("sensores que sumiram do MyTrain (ativo=false): %s", [r["id_local"] for r in desativados])
        if sem_ponto:
            log.warning("sensores sem correspondente em %s.%s (%s = %s): %s", self.schema, self.s.pontos_tabela,
                        coluna, chave, sem_ponto)
        return {"listados": len(ids), "desativados": [r["id_local"] for r in desativados],
                "sem_ponto": sem_ponto}

    def _colunas(self, tabela: str) -> list[str]:
        return [r["column_name"] for r in self.conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position", (self.schema, tabela)
        ).fetchall()]

    def _coluna_pontos(self) -> tuple[str | None, str]:
        """Descobre como ligar o sensor do MyTrain à linha de pontos_termometros (que já tem a localização)."""
        colunas = self._colunas(self.s.pontos_tabela)
        if not colunas:
            log.warning("tabela %s.%s não encontrada: sensores ficam sem ligação com a localização",
                        self.schema, self.s.pontos_tabela)
            return None, self.s.pontos_chave_sensor
        if self.s.pontos_coluna:
            if self.s.pontos_coluna not in colunas:
                raise ValueError(f"PONTOS_COLUNA={self.s.pontos_coluna} não existe em "
                                 f"{self.schema}.{self.s.pontos_tabela} (colunas: {colunas})")
            return self.s.pontos_coluna, self.s.pontos_chave_sensor
        if "id_local" in colunas:
            return "id_local", "id_local"
        log.warning("defina PONTOS_COLUNA/PONTOS_CHAVE_SENSOR para ligar os sensores a %s.%s (colunas: %s)",
                    self.schema, self.s.pontos_tabela, colunas)
        return None, self.s.pontos_chave_sensor

    def _sem_ponto(self, coluna: str, chave: str) -> list[str]:
        cond = (f"upper(trim(p.{coluna}::text)) = upper(trim(s.ponto_chave))" if chave in ("sigla", "nome")
                else f"p.{coluna}::text = s.ponto_chave")
        linhas = self.conn.execute(
            f"""SELECT s.nome FROM {self.schema}.termometria_sensores s
                WHERE s.ativo AND NOT EXISTS (SELECT 1 FROM {self.schema}.{self.s.pontos_tabela} p WHERE {cond})
                ORDER BY s.id_local"""
        ).fetchall()
        return [r["nome"] for r in linhas]

    # -- leituras (R5) ----------------------------------------------------------------------------------------

    def gravar_leituras(self, id_local: int, leituras: list[Leitura]) -> int:
        """Upsert numa transação; devolve quantas leituras eram inéditas."""
        if not leituras:
            return 0
        with self.conn.transaction():
            r = self.conn.execute(
                f"""WITH dados AS (
                        SELECT * FROM unnest(%s::timestamptz[], %s::timestamptz[], %s::numeric[], %s::numeric[],
                                             %s::jsonb[])
                            AS d(lido_em, recebido_em, temp_trilho_c, temp_mcu_c, bruto)
                    ), gravadas AS (
                        INSERT INTO {self.schema}.termometria_leituras AS t
                            (id_local, lido_em, recebido_em, temp_trilho_c, temp_mcu_c, bruto, coletado_em)
                        SELECT %s, lido_em, recebido_em, temp_trilho_c, temp_mcu_c, bruto, now() FROM dados
                        ON CONFLICT (id_local, lido_em) DO UPDATE SET
                            recebido_em = EXCLUDED.recebido_em, temp_trilho_c = EXCLUDED.temp_trilho_c,
                            temp_mcu_c = EXCLUDED.temp_mcu_c, bruto = EXCLUDED.bruto, coletado_em = now()
                        WHERE (t.recebido_em, t.temp_trilho_c, t.temp_mcu_c, t.bruto)
                              IS DISTINCT FROM (EXCLUDED.recebido_em, EXCLUDED.temp_trilho_c, EXCLUDED.temp_mcu_c,
                                                EXCLUDED.bruto)
                        RETURNING (xmax = 0) AS inserida
                    )
                    SELECT count(*) FILTER (WHERE inserida) AS novas FROM gravadas""",
                (
                    [lt.lido_em for lt in leituras],
                    [lt.recebido_em for lt in leituras],
                    [lt.temp_trilho_c for lt in leituras],
                    [lt.temp_mcu_c for lt in leituras],
                    [Jsonb(lt.bruto) for lt in leituras],
                    id_local,
                ),
            ).fetchone()
        return int(r["novas"])

    def frescor(self) -> list[dict]:
        """Última leitura de cada sensor ativo (R9b, critério 4)."""
        return self.conn.execute(
            f"""SELECT s.id_local, s.nome, max(l.lido_em) AS ultima
                FROM {self.schema}.termometria_sensores s
                LEFT JOIN {self.schema}.termometria_leituras l USING (id_local)
                WHERE s.ativo GROUP BY s.id_local, s.nome ORDER BY s.id_local"""
        ).fetchall()

    def contar_leituras(self) -> int:
        return self.conn.execute(f"SELECT count(*) AS n FROM {self.schema}.termometria_leituras").fetchone()["n"]
