"""Multi-broker profiles: isolation, unique bridge folders/terminals, activation."""
from __future__ import annotations

import json
import os

import pytest

from core import profiles


@pytest.fixture()
def root(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "models").mkdir()
    (tmp_path / "config" / "settings.json").write_text(json.dumps({"environment": {"mt5_terminal_path": "AUTO_DETECT"}}))
    (tmp_path / "config" / "ftmo_rules.json").write_text("{}")
    (tmp_path / "config" / "autopilot.json").write_text('{"enabled": true}')
    (tmp_path / "models" / "model_registry.json").write_text("{}")
    term = tmp_path / "Exness" / "terminal64.exe"
    term.parent.mkdir()
    term.write_text("")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    cwd = os.getcwd()
    yield tmp_path, str(term)
    os.chdir(cwd)


def test_create_profile_is_isolated(root) -> None:
    r, term = root
    info = profiles.create_profile("exness", term, root=str(r))
    assert info["bridge_folder"] == "AI_Trading_Bridge_exness"
    pdir = r / "profiles" / "exness"
    assert (pdir / "config" / "ftmo_rules.json").exists() and (pdir / "models" / "model_registry.json").exists()
    assert not (pdir / "config" / "autopilot.json").exists()          # autopilot state never copied
    for sub in ("reports", "database", "logs"):
        assert (pdir / sub).is_dir()
    env = json.loads((pdir / "config" / "settings.json").read_text())["environment"]
    assert env["mt5_terminal_path"] == term
    names = [p["name"] for p in profiles.list_profiles(str(r))]
    assert names == ["default", "exness"]


@pytest.mark.parametrize("kw,msg", [
    ({"name": "default"}, "name"),
    ({"name": "bad name!"}, "name"),
    ({"bridge_folder": "AI_Trading_Bridge"}, "already used"),     # the default profile's folder
    ({"terminal_path": "AUTO_DETECT"}, "terminal64"),
])
def test_create_profile_rejects_unsafe_setups(root, kw, msg) -> None:
    r, term = root
    args = {"name": "exness", "terminal_path": term, "bridge_folder": None, **kw}
    with pytest.raises(ValueError, match=msg):
        profiles.create_profile(args["name"], args["terminal_path"], args["bridge_folder"], root=str(r))


def test_same_terminal_twice_rejected(root) -> None:
    r, term = root
    profiles.create_profile("exness", term, root=str(r))
    with pytest.raises(ValueError, match="Terminal is already used"):
        profiles.create_profile("exness2", term, root=str(r))
    with pytest.raises(ValueError, match="already exists"):
        profiles.create_profile("EXNESS", term, root=str(r))


def test_activate_switches_cwd_and_bridge_dir(root) -> None:
    r, term = root
    profiles.create_profile("exness", term, root=str(r))
    assert profiles.activate(["app.exe"], root=str(r)) == "default"
    assert profiles.current_bridge_dir().endswith(os.path.join("Common", "Files", "AI_Trading_Bridge"))
    assert profiles.activate(["app.exe", "--profile", "exness"], root=str(r)) == "exness"
    assert os.path.samefile(os.getcwd(), r / "profiles" / "exness")
    assert profiles.current_bridge_dir().endswith("AI_Trading_Bridge_exness")
    assert profiles.configured_terminal_path() == term
    with pytest.raises(SystemExit):
        profiles.activate(["app.exe", "--profile=nope"], root=str(r))
