"""Bring-your-own and profile settings: .env loading and the preprovision review."""

import os
import sys
from pathlib import Path

from fernhollow.config import Settings, load_env_file

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "hooks"))
from preprovision import review  # noqa: E402


def test_env_file_loads_without_overriding(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "# my own resources\n"
        "LLM_PROVIDER=azure\n"
        'AZURE_OPENAI_ENDPOINT="https://mine.openai.azure.com"\n'
        "export SEARCH_PROVIDER=qdrant\n"
        "AZURE_AI_CHAT_DEPLOYMENT=my-gpt\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AZURE_AI_CHAT_DEPLOYMENT", "from-shell")
    for key in ("LLM_PROVIDER", "AZURE_OPENAI_ENDPOINT", "SEARCH_PROVIDER"):
        # setenv first so monkeypatch restores the original state after the test
        monkeypatch.setenv(key, "x")
        monkeypatch.delenv(key)
    loaded = load_env_file(env)
    assert set(loaded) == {"LLM_PROVIDER", "AZURE_OPENAI_ENDPOINT", "SEARCH_PROVIDER"}
    assert os.environ["AZURE_OPENAI_ENDPOINT"] == "https://mine.openai.azure.com"
    assert os.environ["AZURE_AI_CHAT_DEPLOYMENT"] == "from-shell"  # the shell wins
    settings = Settings.from_env()
    assert settings.llm_provider == "azure" and settings.search_provider == "qdrant"
    assert settings.chat_deployment == "from-shell"
    assert settings.embedding_dimensions == 1536


def test_missing_env_file_is_fine(tmp_path):
    assert load_env_file(tmp_path / "nope.env") == []


def test_review_accepts_every_profile():
    for name in ("free", "payg", "secure", "full"):
        ok, lines = review({"DEPLOYMENT_PROFILE": name, "AZURE_LOCATION": "eastus"})
        assert ok, lines


def test_review_rejects_bad_profile_and_region():
    assert review({"DEPLOYMENT_PROFILE": "cheap"})[0] is False
    assert review({"DEPLOYMENT_PROFILE": "payg", "AZURE_LOCATION": "eastus2"})[0] is False


def test_review_explains_bring_your_own_and_ptu():
    ok, lines = review(
        {
            "DEPLOYMENT_PROFILE": "secure",
            "AZURE_LOCATION": "swedencentral",
            "AZURE_EXISTING_OPENAI_ENDPOINT": "https://shared.openai.azure.com",
            "AZURE_AI_CHAT_DEPLOYMENT": "gpt-team",
            "AZURE_AI_CHAT_DEPLOYMENT_TYPE": "GlobalProvisionedManaged",
            "ENABLE_BUDGET": "false",
        }
    )
    text = "\n".join(lines)
    assert ok
    assert "no models will be deployed" in text
    assert "chat='gpt-team'" in text
    assert "private endpoints are created only for NEW resources" in text
    assert "PTU" in text
    assert "Budget alerts are OFF" in text


def test_cost_estimates_follow_profile_defaults():
    _, payg = review({"DEPLOYMENT_PROFILE": "payg"})
    _, secure = review({"DEPLOYMENT_PROFILE": "secure"})
    _, full = review({"DEPLOYMENT_PROFILE": "full"})
    assert "Estimated subtotal                               $5.00" in "\n".join(payg)
    assert "Estimated subtotal                               $93.33-$166.33" in "\n".join(secure)
    assert "Estimated subtotal                               $202.46-$232.46" in "\n".join(full)


def test_cost_estimate_uses_overrides_and_existing_resources():
    ok, lines = review(
        {
            "DEPLOYMENT_PROFILE": "secure",
            "AZURE_SEARCH_SKU": "free",
            "AZURE_SEARCH_REPLICAS": "2",
            "AZURE_SEARCH_PARTITIONS": "3",
            "AZURE_EXISTING_OPENAI_ENDPOINT": "https://example.openai.azure.com",
            "APP_MIN_REPLICAS": "1",
        }
    )
    text = "\n".join(lines)
    assert ok
    assert "Search Basic (2 replicas x 3 partitions)" in text
    assert "$442.38" in text
    assert "Private endpoints (1)" in text
    assert "$454.68-$527.68 + unknown costs" in text
    assert "Existing models: owner's charges are not included" in text
    assert "Warm app (1 x 0.5 CPU / 1Gi)" in text


def test_cost_estimate_discloses_unknown_pricing_and_invalid_settings():
    ok, lines = review(
        {
            "DEPLOYMENT_PROFILE": "payg",
            "AZURE_SEARCH_SKU": "standard",
            "AZURE_AI_CHAT_MODEL": "other-model",
            "AZURE_AI_CHAT_DEPLOYMENT_TYPE": "GlobalProvisionedManaged",
        }
    )
    text = "\n".join(lines)
    assert ok
    assert "Search standard" in text and "+ unknown costs" in text
    assert "PTU idle charges are unknown" in text
    assert "other-model: token pricing unknown" in text
    ok, lines = review({"AZURE_SEARCH_REPLICAS": "bad"})
    assert not ok
    assert "AZURE_SEARCH_REPLICAS must be an integer" in lines[0]
