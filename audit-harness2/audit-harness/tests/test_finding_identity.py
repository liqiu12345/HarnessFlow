from app.code_review.identity import finding_id
from app.code_review.merge import merge_findings
from app.code_review.models import ReviewFinding


def _finding(**overrides):
    payload = {
        "source": "semgrep",
        "rule_id": "audit.python.code-injection",
        "severity": "high",
        "category": "codeinj",
        "file": "app.py",
        "line": 4,
        "message": "eval",
        "suggestion": "check",
        "evidence": "eval(param)",
        "corresponds_to": "PY-SEC-002",
    }
    payload.update(overrides)
    return ReviewFinding(**payload)


def test_same_evidence_keeps_the_same_id_when_the_line_changes():
    left = finding_id(source="semgrep", rule_id="audit.python.code-injection", file="app.py", evidence="eval(param)")
    right = finding_id(source="semgrep", rule_id="audit.python.code-injection", file="app.py", evidence="eval(param)")
    assert left == right


def test_different_evidence_is_a_different_finding():
    left = finding_id(source="semgrep", rule_id="audit.python.code-injection", file="app.py", evidence="eval(param)")
    right = finding_id(source="semgrep", rule_id="audit.python.code-injection", file="app.py", evidence="exec(param)")
    assert left != right


def test_matching_rule_and_snippet_merge():
    semgrep = _finding()
    ast = _finding(source="deterministic", rule_id="PY-SEC-002", corresponds_to=None, line=9)
    merged = merge_findings([ast], [semgrep], {"audit.python.code-injection": "PY-SEC-002"})
    assert len(merged) == 1
    assert merged[0].source == "semgrep"
    assert "deterministic" in merged[0].also_detected_by


def test_unrelated_rules_stay_separate():
    semgrep = _finding()
    other = _finding(source="deterministic", rule_id="PY-REL-001", corresponds_to=None, evidence="requests.get(url)")
    merged = merge_findings([other], [semgrep], {"audit.python.code-injection": "PY-SEC-002"})
    assert len(merged) == 2
