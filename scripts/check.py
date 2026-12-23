"""Run the same checks as CI, on your machine. Works on Windows, macOS and Linux.

  python scripts/check.py           # everything that needs only Python
  python scripts/check.py --quick   # skip the docs build

Bicep build, the .NET build and the docker build need tools you may not have; CI always
runs them. If the .NET 10 SDK is installed, the .NET build and tests run here too.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
STUB_ENV = {
    "LLM_PROVIDER": "stub",
    "SEARCH_PROVIDER": "memory",
    "MIN_RETRIEVAL_SCORE": "0.2",
    "DEPLOYMENT_PROFILE": "stub",
    "PYTHONPATH": "src",
}


def step(name: str, cmd: list[str], env: dict[str, str] | None = None, cwd: Path = ROOT) -> bool:
    print(f"\n--> {name}: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=cwd, env={**os.environ, **(env or {})}, check=False)
    print(f"    {'PASS' if result.returncode == 0 else 'FAIL'}")
    return result.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()

    checks = [
        ("ruff lint", [PY, "-m", "ruff", "check", "."]),
        ("ruff format", [PY, "-m", "ruff", "format", "--check", "."]),
        ("unit tests", [PY, "-m", "pytest"]),
        ("cost labels", [PY, "scripts/check_cost_labels.py"]),
        ("relative links", [PY, "scripts/check_links.py"]),
        ("no keys", [PY, "scripts/check_no_keys.py"]),
    ]
    results = [step(name, cmd) for name, cmd in checks]
    for starter in sorted(ROOT.glob("modules/*/starter")):
        results.append(
            step(
                f"starter solution ({starter.parent.name})",
                [PY, "-m", "pytest", str(starter.relative_to(ROOT)), "-p", "no:cacheprovider"],
                {"STARTER_IMPL": "solution"},
            )
        )
    results.append(
        step(
            "eval (stub model)",
            [PY, "-m", "fernhollow.evaluation", "--min-hit-rate", "0.9", "--min-ndcg", "0.9"],
            STUB_ENV,
        )
    )
    if not args.quick:
        results.append(step("docs build", [PY, "-m", "mkdocs", "build", "--strict", "-q"]))
    if shutil.which("dotnet"):
        solution = "src/dotnet/Fernhollow.slnx"
        results.append(step(".NET build", ["dotnet", "build", solution, "-c", "Release"]))
        results.append(
            step(
                ".NET tests",
                ["dotnet", "test", "--solution", "Fernhollow.slnx", "-c", "Release", "--no-build"],
                cwd=ROOT / "src" / "dotnet",
            )
        )
    else:
        print("\n--> .NET build and tests: skipped (dotnet not installed; CI runs them)")
    if shutil.which("bicep"):
        results.append(step("bicep build", ["bicep", "build", "infra/main.bicep", "--stdout"]))
    else:
        print("\n--> bicep build: skipped (bicep not installed; CI runs it)")

    failed = results.count(False)
    print(f"\n{len(results) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
