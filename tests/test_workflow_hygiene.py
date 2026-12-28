"""
tests/test_workflow_hygiene.py
Oregon workflow hygiene tests adapted from VA test_ingest_slice_i1.py (water tests omitted).
"""

import yaml
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent


def test_workflows_valid_yaml_and_hygiene():
    wf_dir = REPO_DIR / ".github" / "workflows"
    wfs = sorted(wf_dir.glob("*.yml"))
    assert len(wfs) == 2

    for wf in wfs:
        content = wf.read_text(encoding="utf-8")
        data = yaml.safe_load(content)
        assert isinstance(data, dict)
        for banned in ("[FOUNDER:", "ENACTED_BOT_TOKEN", "hola-there", "firearms", "water"):
            assert banned not in content, f"unexpected '{banned}' in {wf.name}"
        assert "runs-on: ubuntu-24.04" in content
        assert "actions/checkout@v5" in content
        assert "actions/setup-python@v6" in content
        assert "actions/cache@v5" in content

    ingest = (wf_dir / "ingest-zoning.yml").read_text(encoding="utf-8")
    assert "# Disabled until the first supervised run passes" in ingest
    assert "dry_run" in ingest
    assert "source_timeline.py" in ingest
    assert "exit 3" in ingest and "exit 4" in ingest
    assert "peter-evans/create-pull-request@v8" in ingest
    assert ingest.index("source_timeline.py") < ingest.index("poll_clackamas.py")
    assert ingest.index("poll_clackamas.py") < ingest.index("verify_corpus_integrity.py")

    verify = (wf_dir / "verify.yml").read_text(encoding="utf-8")
    assert "python verify_corpus_integrity.py --offline" in verify
    assert "python verify_corpus_integrity.py --offline" in ingest
    assert "gate_summary" in ingest
    for wf_name, txt in (("verify.yml", verify), ("ingest-zoning.yml", ingest)):
        assert "--live" not in txt, f"unexpected '--live' in {wf_name}"
        assert "founder's PC" not in txt, f"unexpected internal phrase in {wf_name}"
        assert "Rule 10" not in txt, f"unexpected internal phrase in {wf_name}"
        assert "12 verification gates" not in txt, f"stale gate count in {wf_name}"

    poll_src = (REPO_DIR / "scripts" / "poll_clackamas.py").read_text(encoding="utf-8")
    health_src = (REPO_DIR / "scripts" / "source_health.py").read_text(encoding="utf-8")
    assert "Rule 10" not in poll_src, "unexpected internal phrase 'Rule 10' in scripts/poll_clackamas.py"
    assert "Oregon review thread ig50 ruling" not in poll_src, "unexpected internal phrase in scripts/poll_clackamas.py"
    assert "Rule 10" not in health_src, "unexpected internal phrase 'Rule 10' in scripts/source_health.py"
