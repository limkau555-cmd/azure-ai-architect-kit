"""azd postprovision hook: build the search index from the sample documents.

- payg:   runs on your machine with your own Entra ID sign-in (roles come from Bicep).
- free:   skipped here; the index is built when you start the API locally (it needs
          your local model for embeddings). See docs/deployment-guide.md.
- secure: skipped here; Search is private, so the app builds the index on startup.
- full:   same as payg.
Bring-your-own endpoints work the same way: it uses whatever endpoints the azd env holds.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from _azd import banner, env_values, profile

ROOT = Path(__file__).resolve().parents[2]


def ensure_dependencies() -> None:
    try:
        import azure.identity  # noqa: F401
        import httpx  # noqa: F401
    except ImportError:
        print("Installing httpx and azure-identity for the ingestion step...")
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "httpx", "azure-identity"],
            check=True,
        )


def main() -> int:
    values = env_values()
    name = profile(values)
    banner(f"Post-provision: profile '{name}'")

    if values.get("SERVICE_API_IDENTITY_PRINCIPAL_ID") and values.get(
        "AZURE_EXISTING_OPENAI_ENDPOINT"
    ):
        print("If you did not give AZURE_EXISTING_AI_RESOURCE_ID, send this app identity ID")
        print("to the owner of the existing model endpoint so they can grant it access:")
        print(f"  {values['SERVICE_API_IDENTITY_PRINCIPAL_ID']}")

    if name == "free":
        print("Free profile: start your local model, then run the API locally.")
        print("It builds the index on first start. See docs/deployment-guide.md, step 'free'.")
        return 0
    if name == "secure":
        print("Secure profile: Search is private, so the app builds the index on startup.")
        return 0

    ensure_dependencies()
    sys.path.insert(0, str(ROOT / "src"))
    for key in (
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_AI_CHAT_DEPLOYMENT",
        "AZURE_AI_EMBEDDING_DEPLOYMENT",
        "AZURE_SEARCH_ENDPOINT",
        "AZURE_SEARCH_INDEX",
        "EMBEDDING_DIMENSIONS",
        "MAX_RETRIES",
        "RETRY_MAX_WAIT_SECONDS",
    ):
        if values.get(key):
            os.environ[key] = values[key]
    os.environ.update(LLM_PROVIDER="azure", SEARCH_PROVIDER="azure")
    os.environ.setdefault("EMBEDDING_DIMENSIONS", "1536")

    from fernhollow.config import Settings
    from fernhollow.factory import build_models, build_retriever
    from fernhollow.ingest import ingest

    settings = Settings.from_env()
    _, embedder = build_models(settings)
    retriever = build_retriever(settings)

    # New role assignments can take a few minutes to apply. Retry instead of failing.
    for attempt in range(1, 7):
        try:
            report = ingest(str(ROOT / "data" / "docs"), embedder, retriever)
            print(f"Indexed {report.documents} documents as {report.chunks} chunks.")
            break
        except Exception as err:  # noqa: BLE001 - show any error to the learner
            if attempt == 6:
                print(f"Ingestion failed: {err}")
                print("Run it again later with:  azd hooks run postprovision")
                return 1
            print(f"Attempt {attempt} failed ({err}). Roles may still be applying; waiting 30s.")
            time.sleep(30)

    if values.get("SERVICE_API_URI"):
        print(f"\nAfter 'azd deploy' finishes, open: {values['SERVICE_API_URI']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
