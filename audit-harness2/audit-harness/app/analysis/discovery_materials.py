"""Select short, related source excerpts for the first interface analysis turn."""

import json
import re

_MOUNT = re.compile(r"\b(?:include_router|register_blueprint|MapGroup|use)\s*\(")
_READ = re.compile(r"^\s*@\w+(?:\.\w+)*\.(?:get|route)\s*\(")
_HTTP_EVIDENCE = re.compile(
    r"(?:@(?:GetMapping|RequestMapping|HttpGet)|\b(?:MapGet|fetch|requestJson|HandleFunc)\s*\("
    r"|\.(?:get|Get|route)\s*\(\s*[\x27\x22\x60]/|^GET /)"
)
_MODEL = re.compile(r"^class \w+\([^)]*BaseModel[^)]*\)")


def source_group(files, *, has_contract):
    entries, routes, models = {}, {}, {}
    sources = {}
    for path, text in sorted(files.items()):
        if path.endswith((".json", ".yaml", ".yml", ".md", ".txt")):
            continue
        lines = sources[path] = text.splitlines()
        declarations = []
        bodies = []
        for i, line in enumerate(lines):
            if _MOUNT.search(line):
                entries.setdefault(path, []).extend(range(max(0, i - 1), min(i + 3, len(lines))))
            elif (
                re.search(r"\b(?:APIRouter|Blueprint)\s*\(", line)
                or _READ.match(line)
                or _HTTP_EVIDENCE.search(line)
            ):
                declarations.append(i)
                bodies.extend(range(i + 1, min(i + 9, len(lines))))
            elif _MODEL.match(line):
                models.setdefault(path, []).extend(range(i, min(i + 6, len(lines))))

        if declarations:
            routes[path] = declarations + bodies
        if path in entries:
            imports = [
                i
                for i, line in enumerate(lines)
                if line.startswith(("import ", "from ")) and "router" in line
            ]
            entries[path] = imports + entries[path]

    group = {}
    # Round-robin across files so one large router cannot consume the whole group.
    for candidates, budget in (
        (entries, 900 if has_contract else 1600),
        (routes, 4200),
        (models, 1600),
    ):
        windows = {path: iter(dict.fromkeys(indices)) for path, indices in candidates.items()}
        while windows and budget > 0:
            for path, indices in list(windows.items()):
                line = next(indices, None)
                if line is None:
                    del windows[path]
                    continue
                lines = sources[path]
                excerpt = f"{line + 1}|{lines[line][:220]}"
                cost = len(json.dumps(excerpt, ensure_ascii=False)) + len(path) + 8
                if cost <= budget:
                    group.setdefault(path, []).append(excerpt)
                    budget -= cost
                if budget < 60:
                    break
            if budget < 60:
                break
    return {
        path: "\n".join(sorted(lines, key=lambda line: int(line.split("|", 1)[0])))
        for path, lines in group.items()
    }
