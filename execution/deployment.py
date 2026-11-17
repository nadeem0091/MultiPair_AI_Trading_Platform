"""Deployment ladder and versioned config rollback (Phase 4.6).

Ladder: BACKTEST -> SHADOW -> DEMO -> LIMITED_LIVE -> FULL (``config/deployment_ladder.yaml``).
A stage is passed only when **every** written criterion holds; failing a stage's
rollback criteria moves the system back one stage and restores the previous
config version.

:class:`ConfigVersionStore` snapshots the files that define behaviour (strategy
genomes, model registry, features, policies) and restores them exactly. This
fixes audit R-9: Module 6's rollback popped the registry but kept the parameters.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

LADDER_CFG = os.path.join("config", "deployment_ladder.yaml")
VERSION_DIR = os.path.join("models", "versions")
STAGES = ("BACKTEST", "SHADOW", "DEMO", "LIMITED_LIVE", "FULL")
DEFAULT_TRACKED = ("config/strategy_genomes.json", "models/model_registry.json", "config/features.yaml",
                   "config/ai_generated_strategies.json")


def load_ladder(path: str = LADDER_CFG) -> Dict[str, Any]:
    import yaml

    with open(path, "r", encoding="utf-8-sig") as f:
        return yaml.safe_load(f)


def evaluate_stage(stage: str, metrics: Dict[str, float], ladder: Dict[str, Any]) -> Dict[str, Any]:
    """Check a stage's pass criteria (``{metric: {min|max: value}}``). Missing metrics fail."""
    crit = ladder["stages"][stage]["pass_criteria"]
    fails = []
    for name, rule in crit.items():
        v = metrics.get(name)
        if v is None:
            fails.append(f"{name}: missing")
            continue
        if "min" in rule and not v >= rule["min"]:
            fails.append(f"{name} {v} < {rule['min']}")
        if "max" in rule and not v <= rule["max"]:
            fails.append(f"{name} {v} > {rule['max']}")
    i = STAGES.index(stage)
    return {"stage": stage, "passed": not fails, "failures": fails,
            "next_stage": STAGES[i + 1] if not fails and i + 1 < len(STAGES) else stage}


def check_rollback(stage: str, metrics: Dict[str, float], ladder: Dict[str, Any]) -> Optional[str]:
    """Return the stage to fall back to if any rollback trigger fires, else None."""
    trig = ladder["stages"][stage].get("rollback_if", {})
    for name, rule in trig.items():
        v = metrics.get(name)
        if v is None:
            continue
        if ("min" in rule and v < rule["min"]) or ("max" in rule and v > rule["max"]):
            return STAGES[max(0, STAGES.index(stage) - 1)]
    return None


class ConfigVersionStore:
    def __init__(self, root: str = ".", version_dir: str = VERSION_DIR, tracked=DEFAULT_TRACKED) -> None:
        self.root, self.vdir, self.tracked = root, os.path.join(root, version_dir), list(tracked)
        os.makedirs(self.vdir, exist_ok=True)

    def snapshot(self, label: str, stage: str = "BACKTEST") -> str:
        vid = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f") + "_" + label
        d = os.path.join(self.vdir, vid)
        os.makedirs(d)
        files = {}
        for rel in self.tracked:
            src = os.path.join(self.root, rel)
            if os.path.exists(src):
                dst = os.path.join(d, rel.replace("/", "__"))
                shutil.copy2(src, dst)
                files[rel] = hashlib.sha256(open(src, "rb").read()).hexdigest()[:16]
        with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"version_id": vid, "label": label, "stage": stage, "files": files,
                       "created_utc": datetime.now(timezone.utc).isoformat()}, f, indent=2)
        return vid

    def versions(self) -> List[Dict[str, Any]]:
        out = []
        for v in sorted(os.listdir(self.vdir)):
            m = os.path.join(self.vdir, v, "manifest.json")
            if os.path.exists(m):
                out.append(json.load(open(m, encoding="utf-8")))
        return out

    def rollback(self, version_id: str) -> List[str]:
        """Restore every tracked file of ``version_id`` (snapshotting the current state first)."""
        d = os.path.join(self.vdir, version_id)
        man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
        self.snapshot(f"pre-rollback-to-{version_id[:15]}")
        restored = []
        for rel in man["files"]:
            src = os.path.join(d, rel.replace("/", "__"))
            dst = os.path.join(self.root, rel)
            tmp = dst + ".tmp"
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            restored.append(rel)
        return restored
