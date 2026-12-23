# Profiles and settings

The same code runs everywhere. A **profile** decides what is deployed and where each part runs. Which one fits you: [choose-your-setup.md](choose-your-setup.md). Why we did it this way: [ADR 0004](architecture/adr/0004-profiles-and-local-models.md).

| Profile | How you start it | Models | Search | App |
|---|---|---|---|---|
| `stub` | `python scripts/run_local.py --mode stub` | fake (extractive) | in memory | your machine |
| `local` | `docker compose up -d --build` | Ollama | Qdrant | Docker on your machine |
| `env` | `python scripts/run_local.py --mode env` | whatever `.env` says | whatever `.env` says | your machine |
| `free` | `azd provision`, then `run_local.py --mode free` | Ollama or Foundry Local | AI Search Free | your machine |
| `payg` | `azd up` | Foundry (new or existing) | AI Search (new or existing) | Container Apps |
| `secure` | `azd up` | Foundry, private | AI Search Basic, private | Container Apps in a VNet |
| `full` | `azd up` | Foundry (new or existing) | AI Search Basic, 2 replicas | Container Apps, always warm |

## azd settings

Set these with `azd env set NAME value` **before** `azd up`. They map to Bicep parameters in `infra/main.parameters.json`.

### Basics

| Name | Default | What it does |
|---|---|---|
| `DEPLOYMENT_PROFILE` | `payg` | `free`, `payg`, `secure` or `full` |
| `AZURE_LOCATION` | asked by azd | `eastus` or `swedencentral` |

### Bring your own resources

Leave these empty to create new resources. Details and the roles you need: [choose-your-setup.md](choose-your-setup.md#bring-your-own-resources-step-by-step).

| Name | What it does |
|---|---|
| `AZURE_EXISTING_OPENAI_ENDPOINT` | Use an existing Foundry / Azure OpenAI endpoint (`https://<name>.openai.azure.com`). No models are deployed. |
| `AZURE_EXISTING_AI_RESOURCE_ID` | Optional. Its resource ID, so the template grants your app identity access (you need rights to assign roles there). |
| `AZURE_EXISTING_SEARCH_ENDPOINT` | Use an existing AI Search service (`https://<name>.search.windows.net`). No search service is created. |
| `AZURE_EXISTING_SEARCH_RESOURCE_ID` | Optional. Its resource ID, so the template grants roles on it. |
| `AZURE_AI_CHAT_DEPLOYMENT` | Chat deployment name. Default `chat`. Set it to your existing deployment's name. |
| `AZURE_AI_EMBEDDING_DEPLOYMENT` | Embedding deployment name. Default `embedding`. |
| `EMBEDDING_DIMENSIONS` | Default `1536`. Must match your embedding model (3072 for text-embedding-3-large). |

### Models

| Name | Default | What it does |
|---|---|---|
| `AZURE_AI_CHAT_MODEL` | `gpt-5.4-mini` | Chat model. `gpt-5.4-nano` is cheaper |
| `AZURE_AI_CHAT_MODEL_VERSION` | empty | Empty means the default version |
| `AZURE_AI_CHAT_DEPLOYMENT_TYPE` | `GlobalStandard` | Also `DataZoneStandard`, `Standard`, or provisioned throughput: `GlobalProvisionedManaged`, `DataZoneProvisionedManaged`, `ProvisionedManaged` |
| `AZURE_AI_CHAT_CAPACITY` | `30` | Thousands of tokens per minute (Standard types) or PTUs (provisioned types) |
| `AZURE_AI_EMBEDDING_MODEL` | `text-embedding-3-small` | Embedding model |
| `AZURE_AI_EMBEDDING_MODEL_VERSION` | `1` | Embedding model version |
| `AZURE_AI_EMBEDDING_DEPLOYMENT_TYPE` | `GlobalStandard` | `GlobalStandard`, `DataZoneStandard` or `Standard` |
| `AZURE_AI_EMBEDDING_CAPACITY` | `30` | Thousands of tokens per minute |

### API

| Name | Default | What it does |
|---|---|---|
| `API_STACK` | `python` | **Not wired yet; setting it does nothing today.** Planned: which API `azd deploy` builds and runs, `python` (`src/api`) or `dotnet` (`src/dotnet`), on the same Container App, port and settings. It lands after the live Python deploy check passes ([ADR 0009](architecture/adr/0009-dotnet-twin-of-the-reference-app.md)). |

### Sizes and caps

The small defaults in `free` and `payg` are there to keep a forgotten environment cheap. They are not limits. Raise or remove any of them; the `full` profile changes the defaults for you.

| Name | free / payg default | secure default | full default | What it does |
|---|---|---|---|---|
| `AZURE_SEARCH_SKU` | `free` | `basic` | `basic` | `free`, `basic`, `standard`, `standard2`, `standard3`. Only one Free service per subscription |
| `AZURE_SEARCH_REPLICAS` | 1 | 1 | 2 | Replicas. 2 or more gives a read SLA |
| `AZURE_SEARCH_PARTITIONS` | 1 | 1 | 1 | Partitions (storage and index size) |
| `APP_MIN_REPLICAS` | 0 | 0 | 1 | 0 scales to zero (cold starts); 1 or more stays warm |
| `APP_MAX_REPLICAS` | 2 | 2 | 10 | Upper limit for scale out |
| `APP_CPU` / `APP_MEMORY` | `0.5` / `1Gi` | same | `1.0` / `2Gi` | Size of each replica |
| `LOG_DAILY_CAP_GB` | 1 | 1 | no cap | Log Analytics daily cap; `-1` means no cap |
| `ENABLE_BUDGET` | `true` | `true` | `true` | `false` turns the budget off (for example if you manage cost elsewhere) |
| `BUDGET_AMOUNT` | 20 | 300 | 1000 | Monthly budget amount in your billing currency |
| `ALERT_EMAIL` | empty | | | Extra email for budget alerts; subscription Owners are always notified |

For the sizes, `0` or empty means "use the profile default", except `APP_MIN_REPLICAS`, where `-1` means the profile default (because 0 is a real choice).

## App settings (environment variables)

The API reads these. Bicep sets them in Azure; `run_local.py` and `run_eval.py` read your shell, then `.env`, then the azd environment. Full list in `src/fernhollow/config.py`.

| Name | Values | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `azure`, `openai_compatible`, `stub` | Where chat and embeddings come from |
| `SEARCH_PROVIDER` | `azure`, `qdrant`, `memory` | Where chunks are stored and searched |
| `SEARCH_MODE` | `hybrid`, `vector`, `keyword` | Azure AI Search query type |
| `TOP_K` | `4` | Chunks sent to the model |
| `MIN_RETRIEVAL_SCORE` | empty | Below this score, answer "I don't know" without calling the model |
| `MAX_RETRIES` | `3` | Retries after 429 or 5xx model and Search responses; `0` disables retries |
| `RETRY_MAX_WAIT_SECONDS` | `8` | Maximum wait per retry, in seconds |
| `LLM_BASE_URL` | `http://localhost:11434/v1` | Local model server |
| `LOCAL_CHAT_MODEL` / `LOCAL_EMBEDDING_MODEL` | `llama3.2:3b` / `nomic-embed-text` | Local model names |
| `EMBEDDING_DIMENSIONS` | 1536 (Azure), 768 (local) | Must match the embedding model and the index |
| `INGEST_ON_STARTUP` | `true` in `secure`, `local`, `free` | Build the index when the app starts if it is empty |
| `AZURE_AI_TOKEN_SCOPE` | `https://ai.azure.com/.default` | Entra ID scope for model calls |

Retries use exponential backoff with jitter. A valid `Retry-After` header takes precedence;
if it exceeds the maximum wait, the request fails instead of retrying too early. These
settings can also be set with `azd env set` before provisioning (the Azure template
requires whole seconds). Retrying a failed model
call can result in additional token charges if the provider processed the earlier request.
Network exceptions are not retried by this per-request policy.

With the defaults, one request can make four attempts and wait up to 24 seconds
between them, in addition to the time spent on each attempt. The model client's
60-second HTTP timeout applies to individual network operations, not the whole
question; a question also calls the embedding model and Search. Several slow
responses can therefore make a question take minutes. Set retry limits with your
application's latency needs in mind.

## Switching models locally

With Ollama: `ollama pull qwen2.5:3b`, then `LOCAL_CHAT_MODEL=qwen2.5:3b`. With Foundry Local (Windows or macOS): start it with `foundry server start --port 5273`, and set `LLM_BASE_URL=http://localhost:5273/v1` and the model names it lists. Foundry Local's embeddings over REST are not confirmed yet, so keep Ollama for embeddings if they fail.
