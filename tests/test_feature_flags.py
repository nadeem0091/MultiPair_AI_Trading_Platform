"""Tests for core.feature_flags."""
from __future__ import annotations

from core.feature_flags import DEFAULT_FLAGS, is_enabled, load_flags


def test_missing_file_returns_defaults(tmp_path) -> None:
    assert load_flags(str(tmp_path / "absent.yaml"), reload=True) == DEFAULT_FLAGS


def test_file_overrides_and_unknown_keys_ignored(tmp_path) -> None:
    p = tmp_path / "features.yaml"
    p.write_text("bridge_prune_expired: false\nnot_a_flag: true\n", encoding="utf-8")
    flags = load_flags(str(p), reload=True)
    assert flags["bridge_prune_expired"] is False
    assert flags["bridge_v2_schema"] is True
    assert "not_a_flag" not in flags


def test_malformed_file_falls_back_to_defaults(tmp_path) -> None:
    p = tmp_path / "features.yaml"
    p.write_text("- just\n- a list\n", encoding="utf-8")
    assert load_flags(str(p), reload=True) == DEFAULT_FLAGS


def test_unknown_flag_is_off(tmp_path) -> None:
    load_flags(str(tmp_path / "absent.yaml"), reload=True)
    assert is_enabled("does_not_exist", str(tmp_path / "absent.yaml")) is False


def test_repo_features_yaml_matches_defaults() -> None:
    # The shipped config must list every flag and keep the Phase 0-A defaults.
    assert load_flags("config/features.yaml", reload=True) == DEFAULT_FLAGS
