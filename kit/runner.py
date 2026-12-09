"""A failing provider/feature never stops the rest of the run."""
import re
import tomllib
import warnings
from pathlib import Path

from kit.adapters import ADAPTERS
from kit.core import Planner
from kit.features import FEATURES


def load_profile(path, home, override=None):
    path = Path(path).absolute()
    def expand(value, directory, key=""):
        if isinstance(value, dict):
            return {(expand_path(k, directory) if key == "projects" else k):
                    expand(v, directory, k if key != "paths" else "source_path")
                    for k, v in value.items()}
        if isinstance(value, list):
            return [expand(v, directory, key) for v in value]
        if isinstance(value, str):
            value = value.replace("${HOME}", str(home))
            if value.startswith("~/"):
                value = str(Path(home) / value[2:])
            if key in {"bin_dir", "project_dir", "user_source", "project_source", "addition",
                       "rc_file", "mcp_definitions", "paths", "source_path",
                       "plugin_skill_roots", "bundled_skill_roots"}:
                value = expand_path(value, directory)
        return value

    def expand_path(value, directory):
        value = value.replace("${HOME}", str(home))
        if value.startswith("~/"):
            value = str(Path(home) / value[2:])
        return value if Path(value).is_absolute() else str(directory / value)

    def read(file):
        return expand(tomllib.loads(file.read_text(encoding="utf-8")), file.parent)

    def merge(base, local):
        for key, value in local.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                merge(base[key], value)
            else:
                base[key] = value
        return base

    data = read(path)
    override_path = Path(override).absolute() if override is not None else path.parent / "profile.local.toml"
    if override is not None or override_path.exists():
        data = merge(data, read(override_path))
    if "instruction_migration" in data:
        warnings.warn("instruction_migration is ignored; use instruction-files and retired-files instead", stacklevel=2)
        data.pop("instruction_migration")
    if "install_command" in data.get("features", {}).get("fleet", {}):
        raise ValueError("fleet install_command is no longer supported; missing integrations only warn")
    return data


def _version(value):
    match = re.search(r"\d+(?:\.\d+)*", value or "")
    return tuple(int(part) for part in match.group().split(".")) if match else ()


class Runner:
    def __init__(self, home, profile, dry_run=True, force=False):
        self.home = Path(home)
        self.profile = profile
        self.planner = Planner(home, dry_run, force)
        self.results = []

    def adapters(self):
        for name, options in self.profile.get("providers", {}).items():
            if options.get("enabled", True):
                adapter = ADAPTERS.get(name)
                yield name, adapter(self.home, self.profile.get("project_dir"), options) if adapter else None

    def run(self, action="plan"):
        if action in {"plan", "apply"}:
            retired = {(r["feature"], r["provider"]) for r in self.planner.state["changes"]
                       if r.get("reconcile_profile", True) and (
                       not self.profile.get("features", {}).get(r["feature"], {}).get("enabled", False)
                       or not self.profile.get("providers", {}).get(r["provider"], {}).get("enabled", True)
                       or r["provider"] not in self.profile.get("providers", {}))}
            for feature_name, provider in sorted(retired):
                statuses = self.planner.remove(feature_name, provider)
                self.results.extend({"provider": name, "feature": feature_name, "status": status,
                                     "detail": "profile no longer enables this feature/provider; restore owned values"}
                                    for name, status in statuses.items())
        for name, adapter in self.adapters():
            for feature_name, feature in FEATURES.items():
                options = self.profile.get("features", {}).get(feature_name, {})
                result = {"provider": name, "feature": feature_name, "status": "disabled"}
                try:
                    if not options.get("enabled", False):
                        self.results.append(result)
                        continue
                    if adapter is None or not feature.requires()["capabilities"].issubset(adapter.capabilities()) or (not adapter.capabilities()):
                        result.update(status="unsupported", detail="provider lacks required capabilities")
                    else:
                        adapter.ownership = self.planner.state["changes"]
                        detection = adapter.detect()
                        missing = not detection["installed"] and "provider" in feature.requires()["binaries"]
                        minimum = adapter.options.get("min_version")
                        if minimum and _version(detection["version"]) < _version(minimum):
                            missing = True
                        if missing:
                            result.update(status="pending", detail="provider binary or required version unavailable")
                        elif feature.needed(adapter, options) is False:
                            result.update(status="obsolete", detail=feature.obsolete_detail)
                        else:
                            merged = {**options, "bin_dir": self.profile.get("bin_dir", str(self.home / ".local/bin")),
                                      **adapter.options.get(feature_name, {})}
                            prerequisite = feature.pending(adapter, merged)
                            if prerequisite:
                                result.update(status="pending", detail=prerequisite)
                                self.results.append(result)
                                continue
                            adapter.warnings = []
                            adapter.missing_skills = False
                            changes = feature.changes(adapter, merged)
                            if action == "verify":
                                drift = any(self.planner.inspect(c) == "drifted" for c in changes)
                                okay = not drift and feature.verify(adapter, merged, self.planner, changes)
                                result.update(status="drifted" if drift else "applied" if okay else "error",
                                              detail="verification passed" if okay else "verification failed")
                            elif action == "status":
                                checks = [self.planner.inspect(c) for c in changes]
                                result.update(status="drifted" if "drifted" in checks else "pending" if "change" in checks else "applied")
                            else:
                                checks = [self.planner.apply(feature_name, name, c) for c in changes]
                                if feature.retire_unplanned:
                                    adapter.warnings += self.planner.retire_stale(
                                        feature_name, name, [c.identity for c in changes])
                                result.update(status="drifted" if "drifted" in checks else "applied",
                                              changes=checks.count("change"))
                            warnings = [*adapter.warnings, *feature.warnings(adapter, merged)]
                            if warnings:
                                result["warnings"] = warnings
                                result["detail"] = "; ".join(warnings)
                            if adapter.missing_skills and result["status"] != "drifted":
                                result["status"] = "pending"
                except FileNotFoundError as error:
                    result.update(status="pending", detail=str(error))
                except Exception as error:
                    result.update(status="error", detail=str(error))
                self.results.append(result)
        if not self.planner.dry_run:
            self.planner.state["statuses"] = {f'{r["provider"]}:{r["feature"]}': r for r in self.results}
            self.planner.save()
        return self.results

    def doctor(self):
        return [{"provider": name, **(adapter.detect() if adapter else {"installed": False, "version": None}),
                 "capabilities": sorted(adapter.capabilities()) if adapter else [],
                 "mcp_native_subagent_scope": bool(adapter and "mcp_native_subagent_scope" in adapter.capabilities()),
                 "auto_compact_ceiling": bool(adapter and "auto_compact_ceiling" in adapter.capabilities()),
                 "skill_visibility_states": sorted(adapter.skill_visibility_states()) if adapter else []}
                for name, adapter in self.adapters()]

    def inventory(self):
        results = []
        options = self.profile.get("features", {}).get("skill-visibility", {})
        for name, adapter in self.adapters():
            if adapter is None:
                results.append({"provider": name, "skills": [], "warnings": ["provider inventory unsupported"]})
                continue
            skills = adapter.skill_inventory()
            for scope in ("user", "project"):
                for skill in options.get(scope, {}):
                    adapter.find_skill(skill, scope, options.get("paths", {}))
            results.append({"provider": name, "skills": skills,
                            "supported_states": sorted(adapter.skill_visibility_states()),
                            "warnings": adapter.warnings})
        return results
