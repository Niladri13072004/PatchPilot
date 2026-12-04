"""Select tests from trusted policy and static repository facts. Never run discovery commands."""

from collections import defaultdict, deque


def select_tests(inventory, files, changed_paths, approved_cases, *, limit=32, coverage=None):
    available = {item["path"] for item in inventory["files"] if not item.get("skipped")}
    changed = set(changed_paths)
    if not changed or not changed <= available:
        raise ValueError("Changed files are outside the approved inventory")
    unresolved = {"dynamic_unresolved", "commonjs_unresolved", "unresolved_relative",
                  "outside_workspace", "escaped_specifier_unresolved", "ambiguous", "shadowed",
                  "alias_unresolved", "target_unparsed"}
    incomplete = (coverage is not None and coverage.get("status") != "complete" or any(
        file.get("parse_status") != "ok" or any(
            edge.get("resolution") in unresolved for edge in file.get("imports", []) + file.get("exports", []))
        for file in files))
    reverse = defaultdict(set)
    for file in files:
        if file.get("parse_status") != "ok" or file["path"] not in available:
            continue
        for edge in file.get("imports", []) + file.get("exports", []):
            target = edge.get("resolved_path")
            if edge.get("resolution") == "resolved" and target in available:
                reverse[target].add(file["path"])
    impacted = set(changed)
    pending = deque(changed)
    while pending:
        for dependent in reverse[pending.popleft()] - impacted:
            impacted.add(dependent)
            pending.append(dependent)

    selected, seen = [], set()
    for case in approved_cases:
        if case["id"] in seen or case["path"] not in available or not set(case["covers"]) <= available:
            raise ValueError("Test policy is duplicated or differs from the approved inventory")
        seen.add(case["id"])
        direct = sorted(impacted & ({case["path"]} | set(case["covers"])))
        if case["required"] or direct or incomplete:
            selected.append({"id": case["id"], "path": case["path"],
                             "reason": ("required" if case["required"] else "change_impact" if direct else
                                        "incomplete_analysis"),
                             "matched_paths": direct})
    if not selected or len(selected) > limit:
        raise ValueError("No complete test selection fits the authorized limit")
    return {"changed_paths": sorted(changed), "impacted_paths": sorted(impacted), "selected": selected}
