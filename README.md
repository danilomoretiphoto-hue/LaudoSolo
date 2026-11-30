# LaudoSolo

Aplicação fullstack que lê **laudos de análise de solo** (PDF nativo, digitalizado ou foto de telemóvel), faz a
triagem documental, extrai os dados com **Gemini 2.5 Flash** ou **Ollama + qwen2.5vl:3b**, normaliza as unidades, recalcula o
complexo de troca, infere a textura e prescreve **calagem, gessagem e adubação por talhão**, associando cada
princípio ativo a produtos comerciais equivalentes do mercado brasileiro.

```
laudosolo/
├── backend/            FastAPI + serviços de domínio + testes
├── frontend/           SPA responsiva (Tailwind CDN + JS puro) e nginx.conf
├── storage/            entrada/ · processados/ · ignorados/ · erros/ · resultados/
├── docker-compose.yml
└── .env.example
```

> `storage/resultados/` guarda o JSON de cada diagnóstico (usado por `GET /api/v1/laudos/{report_id}`).

## 1. Motores de extração

```bash
cp .env.example .env        # Windows: copy .env.example .env
```

* **API Vision (nuvem):** defina `GEMINI_API_KEY` no `.env` (obtenha a chave em <https://aistudio.google.com/apikey>).
* **Ollama (local):** instale o Ollama e execute `ollama pull qwen2.5vl:3b`. Configure `OLLAMA_BASE_URL` e `OLLAMA_MODEL`
  se os valores padrão não forem adequados.
  Em CPU, a inferência pode levar vários minutos; o timeout padrão é 360 segundos (`OLLAMA_TIMEOUT_SECONDS`).

## 2. Execução local (venv)

**Windows (PowerShell)**

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

**Linux / macOS**

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Abra **<http://localhost:8000>** — o backend serve o frontend automaticamente quando a pasta `frontend/` existe.
Documentação interativa da API: <http://localhost:8000/docs>.

> **Testar no telemóvel (mesma rede Wi-Fi):** abra `http://<IP-do-computador>:8000`. O botão
> *Fotografar laudo* usa `<input type="file" accept="image/*" capture="environment">` e abre a câmara traseira
> num só toque.

### Testes unitários

```bash
cd backend
pytest
```

## 3. Execução com Docker

```bash
docker compose up --build -d      # sobe Ollama (11434), backend (8000) e frontend/nginx (8080)
docker compose exec ollama ollama pull qwen2.5vl:3b  # primeira execução
docker compose logs -f backend    # acompanhar logs
docker compose down               # parar
```

* Frontend: <http://localhost:8080> (nginx faz proxy de `/api/` e `/health` para o backend)
* API direta: <http://localhost:8000/docs>
* O backend usa `http://ollama:11434` dentro do Compose; `OLLAMA_BASE_URL_DOCKER` pode sobrescrever esse endereço.
* No primeiro uso, descarregue o modelo local com `docker compose exec ollama ollama pull qwen2.5vl:3b`.
* `./storage` é montado como volume em `/storage`; o watcher usa *polling* no Docker, pois bind mounts
  (Windows/macOS) não propagam eventos de sistema de ficheiros.

## 4. Processamento em lote (watchdog)

Copie PDFs/imagens para `storage/entrada/`. O watcher aguarda a transferência terminar (tamanho/mtime estáveis e
ficheiro desbloqueado) e move cada ficheiro para:

| Destino | Quando |
|---|---|
| `storage/processados/` | laudo analítico processado (resultado em `storage/resultados/<id>.json`) |
| `storage/ignorados/` | certificados (ex.: PAQLF/Embrapa) e ensaios geoquímicos/mineiros |
| `storage/erros/` | ficheiro corrompido, formato inválido ou falha de extração — acompanhado de `.log` |

O watcher só é iniciado se `GEMINI_API_KEY` estiver definida (`WATCHER_ENABLED=false` desativa).

## 5. API

| Método | Rota | Descrição |
|---|---|---|
| `POST` | `/api/v1/laudos/upload` | `multipart/form-data`: `arquivo` (PDF/imagem), `provider` (`gemini` ou `ollama`, padrão `gemini`), opcionais `v2` (padrão 70) e `prnt` (padrão 85) |
| `GET` | `/api/v1/laudos/{report_id}` | Recupera um diagnóstico calculado |
| `GET` | `/api/v1/catalogo` | Princípios ativos e produtos equivalentes |
| `GET` | `/health` | Estado do sistema e disponibilidade dos dois motores |

```bash
curl -X POST http://localhost:8000/api/v1/laudos/upload -F "arquivo=@laudo.pdf"
curl -X POST http://localhost:8000/api/v1/laudos/upload -F "arquivo=@laudo.pdf" -F "provider=ollama"
```

Erros seguem sempre o formato `{"sucesso": false, "erro": {"codigo", "mensagem", "detalhes"}}`:

| HTTP | Código | Situação |
|---|---|---|
| 413 | `ARQUIVO_MUITO_GRANDE` | acima de `MAX_UPLOAD_MB` (20 MB) |
| 415 | `ARQUIVO_INVALIDO` | formato não suportado / vazio |
| 422 | `ARQUIVO_CORROMPIDO` · `DOCUMENTO_NAO_AGRONOMICO` · `PARAMETROS_INVALIDOS` | PDF/imagem ilegível, documento descartado, V₂/PRNT fora de (0, 100] |
| 404 | `LAUDO_NAO_ENCONTRADO` | `report_id` inexistente |
| 502 | `FALHA_NA_EXTRACAO` | erro/resposta inválida do motor selecionado |
| 503 | `CONFIGURACAO_AUSENTE` · `EXTRATOR_INDISPONIVEL` | chave Gemini ausente ou Ollama/modelo indisponível |

### Receituário e estimativa de compra

Após processar o laudo, informe a área em hectares de cada talhão. O sistema multiplica as doses prescritas
(t/ha ou kg/ha) pelas áreas informadas e consolida as quantidades por insumo, com detalhamento por talhão e camada.
O botão **Exportar receituário (PDF)** abre a janela de impressão do navegador; escolha **Salvar como PDF**.
Produtos comerciais equivalentes são alternativas: selecione apenas uma opção para cada insumo. As estimativas
devem ser validadas por um Engenheiro Agrônomo.

## 6. Decisões agronómicas relevantes

* **Normalização:** mmolc/dm³ ÷ 10; K, Ca, Mg em mg/dm³ ou ppm ÷ 391 / 200 / 121,5 (Al ÷ 90); M.O. em dag/kg ou % × 10.
  Quando a unidade não consta no laudo, é inferida pela magnitude dos valores e **um aviso é emitido**.
* **Método de P preservado:** resina → tabela IAC; Mehlich-1 → tabela Embrapa Cerrados por classe textural;
  Bray/Olsen e “desconhecido” **não** são classificados. A média de P é calculada por método.
* **Inconsistência de cálculo:** SB/CTC divergem > 5% (e > 0,05 cmolc/dm³ para absorver arredondamentos);
  V%/m% divergem > 5 p.p. do impresso.
* **Calagem** (`NC = (V₂−V₁)·CTC/PRNT`) é prescrita para camadas com início < 20 cm; abaixo disso aplica-se a
  **gessagem** (Al³⁺ > 0,5, m% > 20 ou Ca²⁺ < 0,4 → `NG = 50 × %argila`, ou 1,0–1,5 t/ha sem granulometria).
* **Tipo de calcário:** calcítico quando Mg ≥ 0,8 cmolc/dm³ e Ca/Mg < 3; caso contrário dolomítico.
* **K:** se %K < 3% calcula-se o K₂O necessário para atingir 3% da CTC (×391 → mg/dm³, ×2 → kg/ha, ×1,2046 → K₂O);
  SOP em vez de KCl quando S < 10 mg/dm³. **P:** doses de referência (100/60 kg P₂O₅/ha para P muito baixo/baixo);
  SSP em solos arenosos ou com S baixo, TSP nos demais.
* O catálogo (`catalog_service.py`) é extensível via `CatalogService.registrar(...)`.

> As recomendações são orientativas e devem ser validadas por um Engenheiro Agrônomo.
