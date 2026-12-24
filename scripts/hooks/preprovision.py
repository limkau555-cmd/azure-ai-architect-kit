"""azd preprovision hook: check the settings and say what will be created and what it costs.

It never changes anything. It stops early with a clear message when a setting is wrong.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from _azd import banner, env_values, profile

PROFILES = {
    "free": (
        "Defaults: AI Search Free, Log Analytics, Application Insights.",
        "No models in Azure. Run the API on your machine with Ollama or Foundry Local.",
    ),
    "payg": (
        "Defaults: Foundry (gpt-5.4-mini + text-embedding-3-small), Container Registry",
        "Basic and Container Apps. Needs a subscription with model quota, or your own endpoint.",
    ),
    "secure": (
        "payg plus a VNet and private endpoints; Search defaults to Basic; public access off.",
        "Deploy, test and tear down on the same day.",
    ),
    "full": (
        "payg with production-sized defaults: AI Search Basic with 2 replicas, 1 app",
        "replica (no cold start), up to 10 replicas, no log cap, budget alert at 1000.",
    ),
}
REGIONS = ("eastus", "swedencentral")
PROVISIONED = ("GlobalProvisionedManaged", "DataZoneProvisionedManaged", "ProvisionedManaged")
PRICES = json.loads((Path(__file__).with_name("cost_prices.json")).read_text(encoding="utf-8"))


def cost_estimate(values: dict[str, str], name: str) -> list[str]:
    """Estimate documented monthly idle costs; explicitly flag unpriced components."""

    def integer(key: str, default: int, minimum: int) -> int:
        raw = values.get(key) or str(default)
        try:
            result = int(raw)
        except ValueError as exc:
            raise ValueError(f"{key} must be an integer (got '{raw}').") from exc
        if result < minimum:
            raise ValueError(f"{key} must be at least {minimum} (got {result}).")
        return result

    sku = values.get("AZURE_SEARCH_SKU") or ("basic" if name in ("secure", "full") else "free")
    if sku not in ("free", "basic", "standard", "standard2", "standard3"):
        raise ValueError(f"Unknown AZURE_SEARCH_SKU '{sku}'.")
    if name == "secure" and sku == "free":
        sku = "basic"
    replicas = integer("AZURE_SEARCH_REPLICAS", 0, 0) or (
        2 if name == "full" and sku != "free" else 1
    )
    partitions = integer("AZURE_SEARCH_PARTITIONS", 0, 0) or 1
    app_min = integer("APP_MIN_REPLICAS", -1, -1)
    if app_min == -1:
        app_min = 1 if name == "full" else 0

    existing_search = bool(values.get("AZURE_EXISTING_SEARCH_ENDPOINT"))
    existing_ai = bool(values.get("AZURE_EXISTING_OPENAI_ENDPOINT"))
    low = high = 0.0
    unknown = []
    rows = []

    if name != "free":
        low += PRICES["registry_monthly"]
        high += PRICES["registry_monthly"]
        rows.append(("Container Registry Basic", f"${PRICES['registry_monthly']:.2f}"))

    if existing_search:
        rows.append(("Existing Search", "owner's charges, not included"))
    elif sku == "free":
        rows.append(("Search Free", "$0.00 (free-tier limits apply)"))
    elif sku == "basic":
        search_cost = PRICES["search_basic_monthly_per_unit"] * replicas * partitions
        low += search_cost
        high += search_cost
        rows.append(
            (f"Search Basic ({replicas} replicas x {partitions} partitions)", f"${search_cost:.2f}")
        )
    else:
        rows.append((f"Search {sku} ({replicas} replicas x {partitions} partitions)", "unknown"))
        unknown.append("Search tier")

    if name == "secure":
        endpoints = int(not existing_search) + int(not existing_ai)
        endpoint_cost = endpoints * PRICES["private_endpoint_monthly"]
        low += endpoint_cost
        high += endpoint_cost + PRICES["secure_environment_monthly_max"]
        rows.append((f"Private endpoints ({endpoints})", f"${endpoint_cost:.2f}"))
        rows.append(
            (
                "VNet environment management",
                f"$0.00-${PRICES['secure_environment_monthly_max']:.2f} (unconfirmed)",
            )
        )

    if name != "free" and app_min:
        cpu = values.get("APP_CPU") or ("1.0" if name == "full" else "0.5")
        memory = values.get("APP_MEMORY") or ("2Gi" if name == "full" else "1Gi")
        if cpu in ("1", "1.0") and memory == "2Gi":
            app_low = app_min * PRICES["warm_app_default_monthly_min"]
            app_high = app_min * PRICES["warm_app_default_monthly_max"]
            low += app_low
            high += app_high
            rows.append(
                (f"Warm app ({app_min} x {cpu} CPU / {memory})", f"${app_low:.2f}-${app_high:.2f}")
            )
        else:
            rows.append((f"Warm app ({app_min} x {cpu} CPU / {memory})", "unknown"))
            unknown.append("warm app")
    elif name != "free":
        rows.append(("Container Apps, scaled to zero", "$0.00"))

    model = values.get("AZURE_AI_CHAT_MODEL") or "gpt-5.4-mini"
    capacity = values.get("AZURE_AI_CHAT_CAPACITY") or "30"
    deployment_type = values.get("AZURE_AI_CHAT_DEPLOYMENT_TYPE") or "GlobalStandard"
    embedding = values.get("AZURE_AI_EMBEDDING_MODEL") or "text-embedding-3-small"
    embedding_capacity = values.get("AZURE_AI_EMBEDDING_CAPACITY") or "30"
    if name != "free" and not existing_ai and deployment_type in PROVISIONED:
        unknown.append("provisioned throughput")
    lines = ["", f"Estimated monthly idle costs in USD (prices checked {PRICES['checked']}):"]
    lines += [f"  {label:<48} {amount}" for label, amount in rows]
    total = f"${low:.2f}" if low == high else f"${low:.2f}-${high:.2f}"
    lines.append(f"  {'Estimated subtotal':<48} {total}" + (" + unknown costs" if unknown else ""))
    if existing_ai:
        lines.append("  Existing models: owner's charges are not included.")
    elif name == "free":
        lines.append("  Models run locally; no Azure model deployment.")
    else:
        unit = "PTUs" if deployment_type in PROVISIONED else "thousand tokens/min"
        lines.append(f"  Chat: {model}, {deployment_type}, capacity {capacity} {unit}.")
        lines.append(
            f"  Embedding: {embedding}, capacity {embedding_capacity} thousand tokens/min."
        )
        if deployment_type in PROVISIONED:
            lines.append("  PTU idle charges are unknown and NOT included in the subtotal.")
        else:
            lines.append("  Standard model usage is billed per token, not included in idle cost.")
        for selected in (model, embedding):
            rates = PRICES["model_per_million_tokens"].get(selected)
            if rates:
                details = ", ".join(f"{kind} ${rate:.2f}" for kind, rate in rates.items())
                lines.append(f"  {selected}: {details} per 1M tokens.")
            else:
                lines.append(
                    f"  {selected}: token pricing unknown; check the Azure pricing calculator."
                )
    lines += [
        "  Estimate excludes usage, existing-resource charges and unlisted costs;",
        "  prices vary by region and agreement. Verify with the Azure pricing calculator.",
        "  Budget alerts do not stop spending; tear down after each session.",
    ]
    return lines


def review(values: dict[str, str]) -> tuple[bool, list[str]]:
    """Return (ok, lines to print). Pure function, so it is easy to test."""
    name = profile(values)
    location = (values.get("AZURE_LOCATION") or "").lower()
    if name not in PROFILES:
        return False, [
            f"DEPLOYMENT_PROFILE must be one of {', '.join(PROFILES)} (got '{name}').",
            "Fix it with:  azd env set DEPLOYMENT_PROFILE payg",
        ]
    if location and location not in REGIONS:
        return False, [
            f"Region '{location}' is not supported by this kit. Use one of: {', '.join(REGIONS)}.",
            "East US 2 cannot take new AI Search services right now (checked 2026-12-03).",
        ]

    try:
        estimate = cost_estimate(values, name)
    except ValueError as exc:
        return False, [str(exc)]
    lines = [f"Profile '{name}' in {location or '(region not set)'}", *PROFILES[name], *estimate]
    if name == "free":
        lines += ["", "Tip: run 'azd provision' (not 'azd up'), then run the API locally."]

    existing_ai = values.get("AZURE_EXISTING_OPENAI_ENDPOINT", "")
    existing_search = values.get("AZURE_EXISTING_SEARCH_ENDPOINT", "")
    if existing_ai:
        lines += ["", f"Bring your own models: {existing_ai} (no models will be deployed)."]
        chat = values.get("AZURE_AI_CHAT_DEPLOYMENT", "chat")
        emb = values.get("AZURE_AI_EMBEDDING_DEPLOYMENT", "embedding")
        lines.append(f"  Deployment names used: chat='{chat}', embedding='{emb}'.")
        if not values.get("AZURE_EXISTING_AI_RESOURCE_ID"):
            lines.append("  No resource ID given: ask the owner to grant your app identity")
            lines.append(
                "  'Foundry User' and 'Cognitive Services OpenAI User' (ID printed later)."
            )
    if existing_search:
        lines += ["", f"Bring your own search: {existing_search} (no search service created)."]
        if not values.get("AZURE_EXISTING_SEARCH_RESOURCE_ID"):
            lines.append("  No resource ID given: ask the owner to grant you 'Search Index Data")
            lines.append("  Contributor' + 'Search Service Contributor', and the app 'Reader'.")
    if name == "secure" and (existing_ai or existing_search):
        lines += [
            "",
            "Note: private endpoints are created only for NEW resources. Existing resources",
            "keep their own network settings; make sure the app can reach them.",
        ]
    if values.get("AZURE_AI_CHAT_DEPLOYMENT_TYPE", "") in PROVISIONED:
        lines += [
            "",
            "WARNING: provisioned throughput (PTU) is billed per hour whether you use it or not.",
            "Check the minimum PTUs and the hourly price for your model before you continue.",
        ]
    if values.get("ENABLE_BUDGET", "true").lower() == "false":
        lines += ["", "Budget alerts are OFF. Watch costs in Cost Management yourself."]
    lines += ["", "Remove everything later with:  azd down --force --purge"]
    return True, lines


def main() -> int:
    ok, lines = review(env_values())
    if not ok:
        for line in lines:
            print(line)
        return 1
    banner(f"Fernhollow Assist: {lines[0]}")
    for line in lines[1:]:
        print(f"  {line}" if line else "")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
