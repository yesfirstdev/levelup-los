"""Shared opaque-box E2E harness helpers."""

from helpers.config import (
    FEATURE_CODES,
    VALID_FEATURE_CODES,
    VALID_MODES,
    E2EConfig,
    assert_not_service_role_key,
    extract_feature_codes,
    extract_mode_kinds,
    load_config,
    resolve_repo_root,
)
from helpers.personas import (
    DEMO_PASSWORD,
    PERSONA_ALIASES,
    PERSONAS,
    SEEDED_FIXTURES,
    SEEDED_SECRET_IDS,
    UPLINE_CHAIN,
    WORKSPACE_ID,
    WORKSPACE_NAME,
    Persona,
    get_persona,
)

__all__ = [
    "DEMO_PASSWORD",
    "FEATURE_CODES",
    "PERSONAS",
    "PERSONA_ALIASES",
    "SEEDED_FIXTURES",
    "SEEDED_SECRET_IDS",
    "UPLINE_CHAIN",
    "VALID_FEATURE_CODES",
    "VALID_MODES",
    "WORKSPACE_ID",
    "WORKSPACE_NAME",
    "E2EConfig",
    "Persona",
    "assert_not_service_role_key",
    "extract_feature_codes",
    "extract_mode_kinds",
    "get_persona",
    "load_config",
    "resolve_repo_root",
]
