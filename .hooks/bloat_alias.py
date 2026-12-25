"""Where an import by an alias points."""

import posixpath
from pathlib import Path, PurePosixPath

REPO_PREFIXES = ("src/", "")
MAX_EXTENDS = 8


class AtAliases:
    """Where an `@/` or `~/` import points: the importing file's own package first, by its tsconfig paths entry and then its `src` and its root, then the repo root."""

    def __init__(self, root: Path, tracked: list[str]) -> None:
        self.root = root
        self.tracked = tracked
        self.tsconfigs: set[str] = set()
        self.packages: set[str] = set()
        self.cache: dict[tuple[str, str], tuple[str, ...]] = {}
        self.read: dict[str, tuple[dict[str, object], str]] = {}
        self.listed = False

    def _list(self) -> None:
        self.listed = True
        names = [PurePosixPath(name) for name in self.tracked]
        self.tsconfigs = {
            "" if (folder := name.parent.as_posix()) == "." else folder
            for name in names
            if name.name == "tsconfig.json"
        }
        self.packages = self.tsconfigs | {
            "" if (folder := name.parent.as_posix()) == "." else folder
            for name in names
            if name.name == "package.json"
        }

    def _package(self, rel: str) -> str | None:
        if not self.listed:
            self._list()
        parent = PurePosixPath(rel).parent
        for folder in (parent, *parent.parents):
            key = "" if (name := folder.as_posix()) == "." else name
            if key in self.packages:
                return key
        return None

    def prefixes(self, rel: str, head: str) -> tuple[str, ...]:
        key = self._package(rel)
        if key is None:
            return REPO_PREFIXES
        found = self.cache.get((key, head))
        if found is None:
            found = self.cache[(key, head)] = self._prefixes(key, head)
        return found

    def paths(self, rel: str, spec: str) -> list[str]:
        """The paths that an import can name by the tsconfig `paths` of its package, or by the `$lib` folder of SvelteKit; empty for any other import."""
        key = self._package(rel) or ""
        found = []
        if spec.startswith("$lib/"):
            found.append(posixpath.join(key, "src", spec[1:]))
        entries, folder = self._entries(key)
        for pattern, targets in entries.items():
            head, star, tail = pattern.partition("*")
            if star:
                fits = spec.startswith(head) and spec.endswith(tail)
            else:
                fits = spec == head
            if not head or not fits or not isinstance(targets, list):
                continue
            part = spec[len(head) : len(spec) - len(tail)]
            found += [
                posixpath.normpath(posixpath.join(folder, target.replace("*", part)))
                for target in targets
                if isinstance(target, str)
            ]
        return found

    def _config(self, name: str) -> dict[str, object]:
        from untrusted_input import jsonc_config

        try:
            return jsonc_config(name, (self.root / name).read_text(errors="replace"))
        except (OSError, ValueError, TypeError):
            return {}

    def _effective(
        self, name: str, seen: tuple[str, ...]
    ) -> tuple[dict[str, object], str, str | None]:
        """The `paths` of a tsconfig and its `extends` chain, the folder that they read from, and the folder of its `baseUrl`; a later setting replaces an earlier one, as in TypeScript."""
        paths: dict[str, object] = {}
        paths_dir, base_dir = "", None
        folder = posixpath.dirname(name)
        config = self._config(name)
        extends = config.get("extends")
        parents = [extends] if isinstance(extends, str) else extends
        for parent in parents if isinstance(parents, list) else []:
            if not (isinstance(parent, str) and parent.startswith(".")):
                continue
            path = posixpath.normpath(posixpath.join(folder, parent))
            path = path if path.endswith(".json") else f"{path}.json"
            if path not in seen and len(seen) < MAX_EXTENDS:
                found, found_dir, found_base = self._effective(path, (*seen, path))
                if found:
                    paths, paths_dir = found, found_dir
                base_dir = found_base or base_dir
        options = config.get("compilerOptions")
        if isinstance(options, dict):
            if isinstance(own := options.get("paths"), dict):
                paths, paths_dir = own, folder
            if isinstance(url := options.get("baseUrl"), str):
                base_dir = posixpath.normpath(posixpath.join(folder, url))
        return paths, paths_dir, base_dir

    def _entries(self, key: str) -> tuple[dict[str, object], str]:
        """The tsconfig `paths` of a package and the folder that they start from, read once."""
        if key not in self.read:
            paths: dict[str, object] = {}
            folder = key
            if key in self.tsconfigs:
                name = f"{key}/tsconfig.json".removeprefix("/")
                paths, paths_dir, base_dir = self._effective(name, (name,))
                folder = paths_dir if base_dir is None else base_dir
            self.read[key] = paths, folder
        return self.read[key]

    def _prefixes(self, key: str, head: str) -> tuple[str, ...]:
        mapped: list[str] = []
        paths, folder = self._entries(key)
        targets = paths.get(f"{head}*")
        for target in targets if isinstance(targets, list) else []:
            if isinstance(target, str):
                joined = posixpath.normpath(
                    posixpath.join(folder, target.removesuffix("*"))
                )
                mapped.append("" if joined == "." else f"{joined}/")
        own = (f"{key}/src/", f"{key}/") if key else REPO_PREFIXES
        return tuple(dict.fromkeys((*mapped, *own, *REPO_PREFIXES)))
