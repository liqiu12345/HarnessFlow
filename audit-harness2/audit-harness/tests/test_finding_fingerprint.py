from app.code_review.fingerprint import fingerprint


def test_line_and_source_do_not_change_the_fingerprint():
    left = fingerprint(
        rule_id="audit.python.code-injection",
        file="app.py",
        evidence="eval(param)",
        corresponds_to="PY-SEC-002",
    )
    right = fingerprint(
        rule_id="PY-SEC-002",
        file="app.py",
        evidence="eval(param)  \n",
    )
    assert left == right


def test_unrelated_rules_stay_apart_when_the_evidence_matches():
    left = fingerprint(rule_id="PY-SEC-002", file="app.py", evidence="eval(param)")
    right = fingerprint(rule_id="PY-REL-001", file="app.py", evidence="eval(param)")
    assert left != right


def test_empty_evidence_still_depends_on_the_file():
    left = fingerprint(rule_id="PY-SEC-002", file="a.py", evidence=None)
    right = fingerprint(rule_id="PY-SEC-002", file="b.py", evidence="")
    assert left != right
