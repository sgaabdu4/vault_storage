"""The Semgrep registry packs that scans name, pinned to one commit of the public rules repository. The pin file holds each pack's rule ids and a hash of its rules, never rule text, as the rules license forbids distribution. A machine fetches the commit once, builds each pack and keeps it in its temp folder."""

import hashlib
import http.client
import io
import itertools
import json
import os
import sys
import tarfile
import tempfile
import threading
from pathlib import Path
from typing import TypedDict, cast

from gate_cache import CONFIG_FLAGS
from hot_paths import PACK_FOLDER as FOLDER
from hot_paths import RULES
from scan_findings import SEMGREP_NO_SUMMARY

PINS = RULES.with_name("packs.json")
ARCHIVE = "https://codeload.github.com/{repository}/tar.gz/{commit}"
REPOSITORY = "semgrep/semgrep-rules"
VALUE_FLAGS = frozenset({*CONFIG_FLAGS, "--exclude-rule"})
RULE_SUFFIXES = frozenset({".yaml", ".yml"})
BUILDING = threading.Lock()
FETCH_FAILED: dict[str, "PackError"] = {}

Rule = dict[str, object]


class PackError(ValueError):
    """A pinned pack that could not be fetched or built: Semgrep never ran, so the debt judge reads the text as a scan it cannot judge and the gate fails."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"{SEMGREP_NO_SUMMARY}: {reason}")


class Pack(TypedDict):
    sha256: str
    rules: list[str]


class Pins(TypedDict):
    repository: str
    commit: str
    packs: dict[str, Pack]


def pins() -> Pins:
    return cast(Pins, json.loads(PINS.read_text()))


def rules_hash(rules: list[Rule]) -> str:
    return hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()


def archive(repository: str, commit: str) -> bytes:
    """The source archive of one commit; GitHub may change its bytes, so the pin hashes the rules instead."""
    import urllib.request

    import https_open

    url = ARCHIVE.format(repository=repository, commit=commit)
    request = urllib.request.Request(url, headers={"User-Agent": "hard-eng"})
    with https_open.open_https(request, timeout=120) as response:
        return response.read()


def commit_rules(repository: str, commit: str, wanted: set[str]) -> dict[str, Rule]:
    """The rules of the commit that the wanted registry ids name, by registry id: the registry names a rule by its file's path, dotted and in lower case, then the rule's own id."""
    keys = {name.rpartition(".")[0] for name in wanted}
    try:
        return archive_rules(archive(repository, commit), keys)
    except (OSError, http.client.HTTPException, tarfile.TarError, EOFError) as error:
        raise PackError(
            f"Semgrep packs at {repository}@{commit} could not be read: {error!r}"
        ) from error


def archive_rules(body: bytes, keys: set[str]) -> dict[str, Rule]:
    import yaml

    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    found: dict[str, Rule] = {}
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as bundle:
        for member in bundle.getmembers():
            path = Path(member.name)
            if path.suffix not in RULE_SUFFIXES or ".test." in path.name:
                continue
            key = ".".join(path.with_suffix("").parts[1:]).lower()
            handle = bundle.extractfile(member) if key in keys else None
            if handle is None:
                continue
            for rule in yaml.load(handle.read(), Loader=loader).get("rules", []):
                name = f"{key}.{rule['id']}"
                found[name] = {**rule, "id": name}
    return found


def written(path: Path, text: str) -> Path:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, partial = tempfile.mkstemp(dir=path.parent, suffix=".partial")
        with os.fdopen(descriptor, "w") as handle:
            handle.write(text)
        os.replace(partial, path)
    return path


def kept_rules(path: Path, pack: Pack) -> list[Rule] | None:
    try:
        rules = json.loads(path.read_text())["rules"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return rules if rules_hash(rules) == pack["sha256"] else None


def pack_folder(commit: str) -> Path:
    return Path(tempfile.gettempdir()) / FOLDER / commit


def kept_packs(names: list[str], pinned: Pins) -> dict[str, list[Rule]]:
    folder, packs = pack_folder(pinned["commit"]), pinned["packs"]
    kept: dict[str, list[Rule]] = {}
    for name in names:
        rules = kept_rules(folder / pack_file(name, packs[name]), packs[name])
        if rules is not None:
            kept[name] = rules
    return kept


def built_packs(names: list[str], pinned: Pins) -> dict[str, list[Rule]]:
    """Each named pack's rules, read from the kept build or built from one fetch of the commit, which builds every pinned pack so a later gate fetches nothing; gates that run at once wait for one build. Rules that differ from the pin fail, with no fall back to the registry."""
    kept = kept_packs(names, pinned)
    if len(kept) < len(names):
        with BUILDING:
            every = sorted(pinned["packs"])
            kept = kept_packs(every, pinned)
            if any(name not in kept for name in names):
                missing = [name for name in every if name not in kept]
                kept |= fetched_packs(missing, names, pinned)
    return kept


def fetched_packs(
    missing: list[str], names: list[str], pinned: Pins
) -> dict[str, list[Rule]]:
    repository, commit, packs = pinned["repository"], pinned["commit"], pinned["packs"]
    wanted = {rule for name in missing for rule in packs[name]["rules"]}
    if failed := FETCH_FAILED.get(f"{repository}@{commit}"):
        raise failed
    try:
        found = commit_rules(repository, commit, wanted)
    except PackError as error:
        FETCH_FAILED[f"{repository}@{commit}"] = error
        raise
    built: dict[str, list[Rule]] = {}
    for name in missing:
        rules = [found[rule] for rule in packs[name]["rules"] if rule in found]
        if len(rules) == len(packs[name]["rules"]) and (
            rules_hash(rules) == packs[name]["sha256"]
        ):
            path = pack_folder(commit) / pack_file(name, packs[name])
            written(path, json.dumps({"rules": rules}))
            built[name] = rules
        elif name in names:
            raise PackError(
                f"Semgrep pack {name} at {repository}@{commit} has rules that differ from the pin in {PINS.name}"
            )
    return built


def pack_file(name: str, pack: Pack) -> str:
    """Named by the pinned hash, so a pin moved at the same commit never meets an older build."""
    return f"{name.replace('/', '-')}-{pack['sha256'][:16]}.json"


def split_values(command: list[str]) -> list[str]:
    """`--config=p/python` as two words, as Semgrep reads both forms."""
    parts: list[str] = []
    for part in command:
        flag, equals, value = part.partition("=")
        parts += [flag, value] if equals and flag in VALUE_FLAGS else [part]
    return parts


def pinned_packs(command: list[str]) -> list[str]:
    """The scan command with each pinned registry pack replaced by its built rules file. Semgrep prefixes the id of a rule from a file, so a pack rule that `--exclude-rule` names is left out of the file instead."""
    pinned = pins()
    packs = pinned["packs"]
    parts = split_values(command)
    pairs = list(itertools.pairwise(parts))
    named = {value for flag, value in pairs if flag in CONFIG_FLAGS and value in packs}
    if not named:
        return command
    ids = {rule for name in named for rule in packs[name]["rules"]}
    excluded = {
        value for flag, value in pairs if flag == "--exclude-rule" and value in ids
    }
    built = built_packs(sorted(named), pinned)
    folder = pack_folder(pinned["commit"])
    result: list[str] = []
    index = 0
    while index < len(parts):
        flag, value = parts[index], parts[index + 1] if index + 1 < len(parts) else ""
        if flag in CONFIG_FLAGS and value in packs:
            rules = [rule for rule in built[value] if rule["id"] not in excluded]
            text = json.dumps({"rules": rules})
            name = hashlib.sha256(text.encode()).hexdigest()[:16] + ".yaml"
            if rules and (path := str(written(folder / name, text))) not in result:
                result += [flag, path]
            index += 2
        elif flag == "--exclude-rule" and value in excluded:
            index += 2
        else:
            result.append(flag)
            index += 1
    return result


def registry_ids(report: Path) -> None:
    """Semgrep prefixes the id of each rule from a file with the file's folder; the report gets back the registry id that debt records and inline rule comments name."""
    try:
        data = json.loads(report.read_text())
        results = data["results"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    known = {rule for pack in pins()["packs"].values() for rule in pack["rules"]}
    changed = False
    for result in results:
        name = result.get("check_id") if isinstance(result, dict) else None
        if not isinstance(name, str) or name in known:
            continue
        parts = name.split(".")
        tails = (".".join(parts[index:]) for index in range(1, len(parts)))
        if (found := next((tail for tail in tails if tail in known), None)) is not None:
            result["check_id"], changed = found, True
    if changed:
        report.write_text(json.dumps(data))


def registry_ids_of(body: bytes) -> list[str]:
    """The rule ids of a registry pack, which the registry serves as JSON or YAML."""
    try:
        pack = json.loads(body)
    except ValueError:
        import yaml

        pack = yaml.load(body, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    return [rule["id"] for rule in pack["rules"]]


def refreshed(commit: str, names: list[str]) -> Pins:
    """New pins for the named packs: the registry's rule ids, each found at the commit, and the hash of their rules."""
    from gate_cache import registry_pack
    from tool_setup import TOOL_VERSIONS

    version = TOOL_VERSIONS["semgrep"]
    lists = {name: registry_ids_of(registry_pack(name, version)) for name in names}
    wanted = {rule for rules in lists.values() for rule in rules}
    found = commit_rules(REPOSITORY, commit, wanted)
    packs: dict[str, Pack] = {}
    for name, rules in lists.items():
        if missing := [rule for rule in rules if rule not in found]:
            raise ValueError(
                f"{name}: {len(missing)} rules are not at the commit: {missing[:5]}"
            )
        packs[name] = {
            "sha256": rules_hash([found[rule] for rule in rules]),
            "rules": rules,
        }
    return {"repository": REPOSITORY, "commit": commit, "packs": packs}


if __name__ == "__main__":
    chosen = sys.argv[2:] or sorted(pins()["packs"])
    PINS.write_text(json.dumps(refreshed(sys.argv[1], chosen), indent=2) + "\n")
