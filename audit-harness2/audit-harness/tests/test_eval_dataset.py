from eval.runner.common import ROOT, load_dataset, load_experiment, validate_experiment


def test_review_dataset_is_frozen_and_separated():
    problems = validate_experiment(ROOT / "eval" / "experiments" / "review_current.json")
    assert problems == []
    dataset = load_dataset(load_experiment(ROOT / "eval" / "experiments" / "review_current.json"))
    counts = {}
    for case in dataset["cases"]:
        if case["source"] == "owasp_python" and case["split"] == "test":
            counts[case["label_scope"][0]] = counts.get(case["label_scope"][0], 0) + 1
    assert counts == {"codeinj": 53, "cmdi": 20, "sqli": 16}
    assert dataset["uncovered_categories"]["xss"] == 89
    families = {}
    for case in dataset["cases"]:
        families.setdefault(case["family_id"], set()).add(case["split"])
    assert all(len(splits) == 1 for splits in families.values())


def test_delivery_submits_only_session_versions():
    dataset = load_dataset(load_experiment(ROOT / "eval" / "experiments" / "delivery_fixed.json"))
    submitted = [case["case_id"] for case in dataset["cases"] if case["submit_to_audit"]]
    assert submitted == [
        "session_api_correct",
        "session_api_save_not_persisted",
        "session_api_update_ignored",
        "session_api_delete_still_visible",
    ]
    assert sum(case["oracle"] == "oracle_not_expressible" for case in dataset["cases"]) == 8
    assert len(dataset["cases"]) == 12


def test_labels_are_outside_scanned_sources():
    scanned = ROOT / "eval" / "sources"
    assert not list(scanned.rglob("review_v1.json"))
    assert (ROOT / "eval" / "labels" / "review_v1.json").exists()
