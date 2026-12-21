# quasar-termometria-cron

Coleta automática da **termometria de trilho da MRS** no MyTrain (Frontech) para o PostGIS da plataforma
(schema `mrs`), a cada 30 minutos. Alimenta o monitoramento de risco de flambagem. Requisitos:
`Relatorios/Requisitos - Coleta de Termometria de Trilho (MyTrain).pdf` (v1.0, 04/12/2026).

```
EventBridge Scheduler (cron 5,35 * * * ? *, America/Sao_Paulo)
   └► ECS Fargate RunTask  termometria-cron-prod  (0,25 vCPU / 512 MB, imagem do ECR)
        ├ login no MyTrain (GWT-RPC, TLS verificado com certs/mytrain-bundle.pem)
        ├ 1x por dia: listarLocal  → mrs.termometria_sensores  (ligado a mrs.pontos_termometros, que já tem a localização)
        ├ por sensor: listarMultimetro (mês corrente; dias 1–2 também o anterior) → mrs.termometria_leituras
        ├ uma linha por rodada em mrs.termometria_execucoes
        └ log no CloudWatch /termometria-cron/prod  → métricas Quasar/TermometriaCron (EMF) → alertas no Grafana
```

**Cada execução é única e termina.** Não há loop nem daemon, e o `pg_try_advisory_lock` impede que duas rodadas
se sobreponham.

A localização dos sensores **não** é calculada aqui (seção 7 dos requisitos, fora de escopo): ela já existe em
`mrs.pontos_termometros`. O job só guarda em `termometria_sensores.ponto_chave` o valor que casa com aquela tabela.

## Tabelas (schema `mrs`)

| Tabela | Conteúdo |
| --- | --- |
| `termometria_sensores` | um termômetro por linha: `id_local` do MyTrain, nome, código do local, controladora, gerência, ramal, km, `ponto_chave` (ligação com `pontos_termometros`), `ativo`, `visto_em` |
| `termometria_leituras` | PK `(id_local, lido_em)`: `lido_em` (1º timestamp, arredondado ao minuto), `recebido_em`, `temp_trilho_c` (canal T°C), `temp_mcu_c` (M°C/10), `bruto` jsonb com todos os canais |
| `termometria_execucoes` | uma linha por rodada: `comando` (ciclo/backfill), status `ok \| parcial \| erro \| pulado`, sensores, leituras novas, descartadas, chamadas, erro, `detalhes` por sensor |

```sql
-- última leitura de cada sensor ativo
SELECT s.nome, s.ramal, s.km, max(l.lido_em) AS ultima, count(*) AS leituras
FROM mrs.termometria_sensores s LEFT JOIN mrs.termometria_leituras l USING (id_local)
WHERE s.ativo GROUP BY 1, 2, 3 ORDER BY 1;

-- últimas rodadas
SELECT id, comando, iniciado_em, status, sensores, leituras_novas, descartadas, erro
FROM mrs.termometria_execucoes ORDER BY id DESC LIMIT 10;
```

## Como funciona uma rodada

1. **Lock** (R1): se a rodada anterior ainda roda, grava `pulado` e sai.
2. **Login** (R2): `UsuarioSRV.login` com `MYTRAIN_ID/USUARIO/SENHA`. Uma chamada que volte `//EX` ou redirecione
   faz o login ser refeito **uma** vez, e a chamada é repetida.
3. **Sensores** (R3): na primeira rodada do dia (e sempre no backfill), `LocalSRV.listarLocal` → filtro "tipo
   `Sinal` e nome contém *termômetro*" → upsert. Quem sumiu fica `ativo = false` (nunca é apagado).
4. **Leituras** (R4/R5): para cada sensor ativo, `MultimetroSRV.listarMultimetro` do mês corrente (nos dias 1 e 2
   também o mês anterior). Decodifica, deduplica por (sensor, minuto) ficando com o maior `recebido_em`, aplica a R11
   (descarta e registra temperatura fora de −10..80 °C e timestamp no futuro) e grava com upsert numa transação por
   sensor. A falha de um sensor não interrompe os demais (status `parcial`).
5. **Registro** (R8) e **métricas** (R9).

Carga no MyTrain (R7): uma requisição por vez, pausa ≥ 1 s, timeout de 60 s e 3 tentativas com backoff de 2 s e 4 s.
Uma rodada normal faz 11 chamadas e leva cerca de 15 s.

Códigos de saída: `0` ok/parcial/pulado, `1` erro inesperado, `2` MyTrain (login recusado, versão mudou, fora do ar).

### Decodificação GWT-RPC (`gwt.py`)

Parser genérico, sem regex por posição: separa o vetor e a tabela de strings (juntando os pedaços de `.concat(`), lê
de trás para frente com tabela de objetos e referências negativas, e tem serializadores para `ArrayList`, `Integer`,
`Double`, `Boolean`, `String` e `Timestamp` (6 inteiros). As classes do MyTrain são lidas pela quantidade de campos
declarada em `ESQUEMAS` (`leituras.py`, `locais.py`), levantada na versão **V:2.0-105**:

| `EveMultimetroENT` (46 campos) | Significado |
| --- | --- |
| campo 5 (1º Timestamp) | `lido_em` |
| campo 6 (2º Timestamp) | `recebido_em` |
| campo 17 (9º Double) | `temp_mcu_c` |
| campo 23 (10º Double) | `temp_trilho_c` |

Classe desconhecida, valor fora do lugar, sobra no vetor ou campo de tipo inesperado viram `GwtLayoutError`. A rodada
termina em `erro` com a métrica `VersaoIncompativel = 1`, sem gravar nada errado.

## Monitoramento e alertas (R9)

Métricas no namespace `Quasar/TermometriaCron`, dimensão `Ambiente=prod`. Elas saem do log em EMF, então a task não
precisa de `PutMetricData`:

| Métrica | O que é |
| --- | --- |
| `Execucoes` (dimensão extra `Resultado=ok\|parcial\|erro\|pulado`) | 1 por rodada |
| `LeiturasNovas`, `Descartadas`, `Chamadas`, `DuracaoSegundos`, `SensoresComErro` | da rodada |
| `LoginFalhou`, `VersaoIncompativel` | 0/1 |
| `SensoresSemLeitura3h` | sensores ativos cuja última leitura tem mais de 3 h |
| `AtrasoMaxMinutos` | atraso da leitura mais antiga entre as "últimas" (critério 4: < 90 min) |
| `FalhasSeguidas` | rodadas seguidas com `erro` (inclui a atual) |

Regras a criar no Grafana (repositório `quasar-infra-monitor`, contato: Telegram da equipe):

| Alerta | Condição |
| --- | --- |
| `termometria_falhas_seguidas` (R9a) | `max(FalhasSeguidas) >= 3` em 2 h, **ou** nenhuma `Execucoes` em 75 min (agenda parada) |
| `termometria_sensor_sem_leitura` (R9b) | `max(SensoresSemLeitura3h) > 0` por 30 min. A linha `sem_leitura_3h` do log `resumo` diz quais |
| `termometria_login_falhou` (R9c) | `max(LoginFalhou) > 0`: provável troca de senha |
| `termometria_versao_mytrain` (risco 9) | `max(VersaoIncompativel) > 0`: atualizar hashes/esquemas (ver abaixo) |

> Situação em 14/12/2026: o **Termômetro FJT** (10701) manda 120,2 °C constante em todos os registros desde setembro
> (sonda com defeito ou desconectada). A R11 descarta tudo e ele aparece em `SensoresSemLeitura3h` até a MRS corrigir.

## Deploy na AWS

### 1. Infra (uma vez)

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars   # VPC, subnets, SG do RDS, banco do schema mrs
terraform init -backend-config=backend.hcl
terraform plan
terraform apply
```

O Terraform cria: ECR `quasar-termometria-cron`, log group `/termometria-cron/prod` (30 dias), parâmetros `String`
em `/termometria-cron/prod/*`, cluster `quasar-jobs-prod` (ou usa `ecs_cluster_arn`), task definition
`termometria-cron-prod`, security group só de saída (443, 5432, DNS) com entrada no SG do RDS, agenda do EventBridge
Scheduler e o papel OIDC `quasar-termometria-cron-github-actions` (só a `main`).

### 2. Segredos (uma vez por ambiente, fora do Terraform, para não passarem pelo estado)

```bash
for k in MYTRAIN_ID MYTRAIN_USUARIO MYTRAIN_SENHA DB_PASSWORD; do
  read -rsp "$k: " v; echo
  aws ssm put-parameter --region us-east-2 --type SecureString --overwrite --name "/termometria-cron/prod/$k" --value "$v"
done
```

> A senha atual do MyTrain circulou fora do cofre. **Troque-a antes de ligar a produção** e grave a nova só no SSM.

### 3. Primeiro deploy

Push na `main` → `deploy.yml`: testes → build `:sha` e `:latest` → revisão nova da task → `init-db` com ela.
Como a agenda aponta para a família da task, a próxima rodada já usa a revisão nova. **Rollback**: Actions → *deploy* →
*Run workflow* com `imagem_tag` = SHA anterior.

### 4. Carga inicial (R6)

```bash
REDE=$(aws scheduler get-schedule --name termometria-cron-prod --query Target.EcsParameters.NetworkConfiguration.awsvpcConfiguration \
  | jq -c '{awsvpcConfiguration:{subnets:.Subnets,securityGroups:.SecurityGroups,assignPublicIp:.AssignPublicIp}}')
aws ecs run-task --cluster quasar-jobs-prod --task-definition termometria-cron-prod --launch-type FARGATE \
  --network-configuration "$REDE" \
  --overrides '{"containerOverrides":[{"name":"termometria-cron","command":["backfill"]}]}'
```

O backfill espera até 15 min pelo lock de uma rodada em andamento, percorre de 09/2026 até o mês corrente (~40
chamadas, ~1 min) e pode ser repetido: a contagem não muda (critério 2).

### Operação

| O quê | Como |
| --- | --- |
| Pausar | `terraform apply -var agenda_ativa=false` (ou desabilitar a agenda no console) |
| Rodar agora | o `run-task` acima, sem `overrides` |
| Mudar config não sensível | `variables.tf` → `config` → `terraform apply` (vale na próxima rodada) |
| Trocar senha | `aws ssm put-parameter --overwrite --type SecureString --name /termometria-cron/prod/MYTRAIN_SENHA ...` |

## Quando o MyTrain mudar de versão

Sintoma: `VersaoIncompativel = 1`, com log `IncompatibleRemoteServiceException` ou `GwtLayoutError`.

1. Abra o MyTrain no navegador com o DevTools aberto e copie de uma chamada `servletMultimetroACT` (e de login e
   locais) o `X-GWT-Permutation` e o 2º campo do corpo (hash de política).
2. Atualize `GWT_PERMUTATION`, `POLITICA_USUARIO`, `POLITICA_LOCAL` e `POLITICA_MULTIMETRO` (no `config` do Terraform
   ou nos padrões em `config.py`).
3. Grave fixtures novas (`PYTHONPATH=src python ferramentas/gravar_fixture.py --mes AAAA-MM`) e rode `pytest`. Se o
   layout mudou, ajuste `ESQUEMAS` e as posições em `leituras.py`/`locais.py`.
4. Refaça a validação da seção 5: `python -m termometria_cron validar --sensores FDE,FJC,FBA --dias D1,D2` e compare
   com **Consultas → Diário Local → Temperatura Trilho** (diferença 0,0 °C).

Certificado TLS: o servidor não envia o intermediário (Let's Encrypt YE2 → Root YE → ISRG Root X2). Quando o
certificado do site for renovado e a conexão falhar com `CERTIFICATE_VERIFY_FAILED`, rode
`python ferramentas/montar_bundle.py`. Ele segue a cadeia "CA Issuers", confere cada assinatura e regrava
`certs/mytrain-bundle.pem`; depois faça o commit para gerar uma imagem nova.

## Rodando localmente

```bash
cp .env.example .env            # MYTRAIN_USUARIO / MYTRAIN_SENHA (nunca commitar)
python -m venv .venv && .venv/Scripts/activate      # Linux/mac: source .venv/bin/activate
pip install -r requirements-dev.txt
pytest

docker compose up -d db         # PostGIS em localhost:55433
export PYTHONPATH=src
python -m termometria_cron init-db
python -m termometria_cron sensores
python -m termometria_cron               # uma rodada
python -m termometria_cron backfill
python -m termometria_cron validar --sensores FDE,FJC,FBA --dias 2026-12-01,2026-12-10
```

Ou tudo em contêiner: `docker compose run --rm cron init-db`, depois `docker compose run --rm cron`.

## Configuração

| Variável | Padrão | Para que serve |
| --- | --- | --- |
| `MYTRAIN_ID` / `MYTRAIN_USUARIO` / `MYTRAIN_SENHA` | (SecureString) | conta de serviço no proprietário 204 |
| `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` / `DB_PASSWORD` | — | banco do schema `mrs` |
| `DB_SCHEMA` | `mrs` | schema das tabelas |
| `PONTOS_TABELA` | `pontos_termometros` | tabela que já tem a localização (só leitura) |
| `PONTOS_COLUNA` / `PONTOS_CHAVE_SENSOR` | vazio / `id_local` | coluna de ligação e qual dado do MyTrain casa com ela (`id_local`, `sigla`, `nome`, `controladora`, `codigo_local`). Vazio = usa a coluna `id_local` se existir; senão avisa no log |
| `HISTORICO_DESDE` | `2026-09` | início do backfill |
| `MIN_PAUSA_S` / `TIMEOUT_S` / `TENTATIVAS` | `1` / `60` / `3` | R7 |
| `TEMP_MIN_C` / `TEMP_MAX_C` | `-10` / `80` | R11 |
| `HORAS_SEM_LEITURA_ALERTA` | `3` | R9b |
| `GWT_PERMUTATION`, `POLITICA_*` | V:2.0-105 | hashes do site (mudam a cada versão) |
| `AMBIENTE` | `local` | dimensão das métricas (`prod` na AWS) |

## Pendências antes da produção

- [ ] Confirmar as colunas de `mrs.pontos_termometros` e definir `PONTOS_COLUNA` / `PONTOS_CHAVE_SENSOR`.
- [ ] Confirmar banco/host do schema `mrs` (`DB_HOST`, `DB_NAME`) e preencher a rede no `terraform.tfvars`.
- [ ] Trocar a senha do MyTrain e gravá-la no SSM.
- [ ] Validação da seção 5: 3 sensores × 2 dias contra o gráfico do MyTrain.
- [ ] Criar as 4 regras de alerta no Grafana.
- [ ] Pedir à MRS/Frontech confirmação formal do uso da interface web (integração não oficial) e avisar do FJT.
