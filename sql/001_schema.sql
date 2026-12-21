-- Termometria de trilho (MyTrain) — seção 6 dos requisitos, sem a geometria: a localização dos termômetros já
-- existe em {schema}.pontos_termometros (o job só lê dela). Idempotente: o comando init-db pode rodar a cada deploy.
-- {schema} é substituído pelo DB_SCHEMA (padrão mrs).

CREATE SCHEMA IF NOT EXISTS {schema};

CREATE TABLE IF NOT EXISTS {schema}.termometria_sensores (
    id_local      integer PRIMARY KEY,               -- id do local no MyTrain
    nome          text NOT NULL,                     -- "Termômetro FDE"
    codigo_local  text NOT NULL,                     -- "MRS;GEE;FA;FDE;0;0;212;"
    controladora  text,                              -- "20197"
    gerencia      text,                              -- FA / MG / RJ
    ramal         text,                              -- FDE, FJC, FOJ, ...
    km            numeric(9,3),                      -- 212.000, 292.456 ...
    ponto_chave   text,                              -- valor da coluna de ligação em pontos_termometros (PONTOS_COLUNA)
    ativo         boolean NOT NULL DEFAULT true,
    visto_em      timestamptz NOT NULL,              -- última vez listado no MyTrain
    atualizado_em timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS {schema}.termometria_leituras (
    id_local      integer NOT NULL REFERENCES {schema}.termometria_sensores (id_local),
    lido_em       timestamptz NOT NULL,              -- 1º timestamp, arredondado ao minuto (America/Sao_Paulo)
    recebido_em   timestamptz,                       -- 2º timestamp
    temp_trilho_c numeric(5,1),                      -- canal T°C
    temp_mcu_c    numeric(5,1),                      -- canal M°C/10
    bruto         jsonb,                             -- todos os campos escalares do registro, para auditoria
    coletado_em   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (id_local, lido_em)
);
CREATE INDEX IF NOT EXISTS termometria_leituras_lido_em_idx ON {schema}.termometria_leituras (lido_em);

CREATE TABLE IF NOT EXISTS {schema}.termometria_execucoes (       -- uma linha por rodada (R8)
    id             bigserial PRIMARY KEY,
    comando        text NOT NULL DEFAULT 'ciclo',    -- ciclo | backfill
    iniciado_em    timestamptz NOT NULL,
    finalizado_em  timestamptz,
    status         text NOT NULL,                    -- ok | parcial | erro | pulado
    sensores       integer,
    leituras_novas integer,
    descartadas    integer,
    chamadas       integer,
    erro           text,
    detalhes       jsonb                             -- por sensor: meses, registros, novas, descartes, erro
);
CREATE INDEX IF NOT EXISTS termometria_execucoes_iniciado_idx ON {schema}.termometria_execucoes (iniciado_em DESC);
