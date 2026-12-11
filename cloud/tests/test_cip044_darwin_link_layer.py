"""CIP-044: a scripts-only gateway rebuild must not extract the Darwin payload.

Run 48671480989 job 149599342063 marked
`COPY --from=vendor-clis-darwin` CACHED, then spent 41s extracting that
parent (23:23:14.198Z to 23:23:55.228Z) so the uncached `COPY scripts`
could run. The Linux smokes do not read `/opt/radon-darwin`. A linked
copy after those smokes keeps the same path in the image and lets the
scripts layer parent on the Linux CLI snapshot instead.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "docker" / "app" / "Dockerfile.python"
DARWIN_COPY = (
    "COPY --link --from=vendor-clis-darwin /opt/radon-darwin /opt/radon-darwin"
)


def _gateway_stage() -> str:
    text = DOCKERFILE.read_text(encoding="utf-8")
    return text.split("FROM runtime-deps AS model-gateway", 1)[1].split(
        "FROM runtime AS python", 1
    )[0]


def test_darwin_payload_is_linked_after_scripts_smokes() -> None:
    gateway = _gateway_stage()
    scripts = gateway.index("COPY scripts ./scripts")
    transport = gateway.index("check_model_cli_transport.py")
    forecast = gateway.index("PY_FORECAST")
    darwin = gateway.index(DARWIN_COPY)
    assert scripts < transport < forecast < darwin
    copies = [
        line.strip()
        for line in gateway.splitlines()
        if "vendor-clis-darwin" in line and not line.strip().startswith("#")
    ]
    assert copies == [DARWIN_COPY]
    # COPY is root; the published image still defaults to the runtime user.
    before = gateway[:darwin].rstrip().splitlines()[-1].strip()
    assert before == "USER root"
    assert gateway.rfind("USER radon") > darwin
    assert "COPY --from=vendor-clis /opt/radon-clis /opt/radon-clis" in gateway
    assert gateway.index("COPY --from=vendor-clis /opt/radon-clis /opt/radon-clis") < scripts
