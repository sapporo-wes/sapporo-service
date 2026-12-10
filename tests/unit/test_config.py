import os
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sapporo.config import PKG_DIR, AppConfig, drop_null_types, get_config

# === AppConfig defaults ===


def test_app_config_default_host() -> None:
    config = AppConfig()
    # Inside docker or not, it should be a valid host
    assert config.host in ("0.0.0.0", "127.0.0.1")


def test_app_config_default_port() -> None:
    assert AppConfig().port == 1122


def test_app_config_default_debug_is_false() -> None:
    assert AppConfig().debug is False


def test_app_config_default_run_dir() -> None:
    assert AppConfig().run_dir == Path.cwd().joinpath("runs")


def test_app_config_default_service_info() -> None:
    assert AppConfig().service_info == PKG_DIR.joinpath("service_info.json")


def test_app_config_default_executable_workflows() -> None:
    assert AppConfig().executable_workflows == PKG_DIR.joinpath("executable_workflows.json")


def test_app_config_default_run_sh() -> None:
    assert AppConfig().run_sh == PKG_DIR.joinpath("run.sh")


def test_app_config_default_url_prefix_is_wes_base_path() -> None:
    assert AppConfig().url_prefix == "/ga4gh/wes/v1"


def test_app_config_default_allow_origin_is_star() -> None:
    assert AppConfig().allow_origin == "*"


def test_app_config_default_auth_config() -> None:
    assert AppConfig().auth_config == PKG_DIR.joinpath("auth_config.json")


def test_app_config_default_run_remove_older_than_days_is_none() -> None:
    assert AppConfig().run_remove_older_than_days is None


def test_app_config_default_snapshot_interval() -> None:
    assert AppConfig().snapshot_interval == 30


def test_app_config_default_cancel_grace_seconds() -> None:
    assert AppConfig().cancel_grace_seconds == 30


def test_app_config_cancel_grace_seconds_zero_is_allowed() -> None:
    assert AppConfig(cancel_grace_seconds=0).cancel_grace_seconds == 0


def test_app_config_cancel_grace_seconds_negative_raises() -> None:
    with pytest.raises(ValueError, match="cancel-grace-seconds"):
        AppConfig(cancel_grace_seconds=-1)


def test_app_config_default_base_url() -> None:
    config = AppConfig()
    assert config.base_url == f"http://{config.host}:1122/ga4gh/wes/v1"


@pytest.mark.parametrize(
    ("url_prefix", "expected"),
    [
        ("", ""),
        ("/", ""),
        ("  ", ""),
        ("/sapporo/api", "/sapporo/api"),
        ("/sapporo/api/", "/sapporo/api"),
        ("sapporo/api", "/sapporo/api"),
        ("//sapporo//", "/sapporo"),
    ],
)
def test_app_config_url_prefix_is_normalized(url_prefix: str, expected: str) -> None:
    assert AppConfig(url_prefix=url_prefix).url_prefix == expected


def test_app_config_empty_url_prefix_gives_base_url_without_path() -> None:
    config = AppConfig(url_prefix="")
    assert config.base_url == f"http://{config.host}:1122"


# === get_config priority: CLI > env > default ===


@pytest.mark.parametrize(
    ("arg_name", "arg_value", "attr_name", "expected"),
    [
        ("--host", "0.0.0.0", "host", "0.0.0.0"),
        ("--port", "8080", "port", 8080),
        ("--run-dir", "/tmp/runs", "run_dir", Path("/tmp/runs")),
        ("--service-info", "/tmp/si.json", "service_info", Path("/tmp/si.json")),
        ("--executable-workflows", "/tmp/ew.json", "executable_workflows", Path("/tmp/ew.json")),
        ("--run-sh", "/tmp/run.sh", "run_sh", Path("/tmp/run.sh")),
        ("--url-prefix", "/api", "url_prefix", "/api"),
        ("--base-url", "http://example.com", "base_url", "http://example.com"),
        ("--allow-origin", "http://example.com", "allow_origin", "http://example.com"),
        ("--auth-config", "/tmp/ac.json", "auth_config", Path("/tmp/ac.json")),
        ("--run-remove-older-than-days", "30", "run_remove_older_than_days", 30),
        ("--snapshot-interval", "60", "snapshot_interval", 60),
        ("--cancel-grace-seconds", "5", "cancel_grace_seconds", 5),
    ],
)
def test_get_config_with_cli_args(arg_name: str, arg_value: str, attr_name: str, expected: object) -> None:
    if arg_value is not None:
        sys.argv = ["sapporo", arg_name, arg_value]
    else:
        sys.argv = ["sapporo", arg_name]
    config = get_config()
    assert getattr(config, attr_name) == expected


def test_get_config_with_debug_flag() -> None:
    sys.argv = ["sapporo", "--debug"]
    config = get_config()
    assert config.debug is True


@pytest.mark.parametrize(
    ("env_var", "value", "attr_name", "expected"),
    [
        ("SAPPORO_HOST", "0.0.0.0", "host", "0.0.0.0"),
        ("SAPPORO_PORT", "8080", "port", 8080),
        ("SAPPORO_DEBUG", "true", "debug", True),
        ("SAPPORO_RUN_DIR", "/tmp/runs", "run_dir", Path("/tmp/runs")),
        ("SAPPORO_SERVICE_INFO", "/tmp/si.json", "service_info", Path("/tmp/si.json")),
        ("SAPPORO_EXECUTABLE_WORKFLOWS", "/tmp/ew.json", "executable_workflows", Path("/tmp/ew.json")),
        ("SAPPORO_RUN_SH", "/tmp/run.sh", "run_sh", Path("/tmp/run.sh")),
        ("SAPPORO_URL_PREFIX", "/api", "url_prefix", "/api"),
        ("SAPPORO_BASE_URL", "http://example.com", "base_url", "http://example.com"),
        ("SAPPORO_ALLOW_ORIGIN", "http://example.com", "allow_origin", "http://example.com"),
        ("SAPPORO_AUTH_CONFIG", "/tmp/ac.json", "auth_config", Path("/tmp/ac.json")),
        ("SAPPORO_RUN_REMOVE_OLDER_THAN_DAYS", "30", "run_remove_older_than_days", 30),
        ("SAPPORO_SNAPSHOT_INTERVAL", "60", "snapshot_interval", 60),
        ("SAPPORO_CANCEL_GRACE_SECONDS", "5", "cancel_grace_seconds", 5),
    ],
)
def test_get_config_with_env_vars(env_var: str, value: str, attr_name: str, expected: object) -> None:
    os.environ[env_var] = value
    config = get_config()
    assert getattr(config, attr_name) == expected


# === run_remove_older_than_days boundary values ===


def test_get_config_run_remove_older_than_days_zero_raises_value_error() -> None:
    sys.argv = ["sapporo", "--run-remove-older-than-days", "0"]
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        get_config()


def test_get_config_run_remove_older_than_days_negative_raises_value_error() -> None:
    sys.argv = ["sapporo", "--run-remove-older-than-days", "-1"]
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        get_config()


def test_get_config_run_remove_older_than_days_one_succeeds() -> None:
    sys.argv = ["sapporo", "--run-remove-older-than-days", "1"]
    config = get_config()
    assert config.run_remove_older_than_days == 1


@given(st.integers(min_value=1, max_value=10000))
def test_get_config_run_remove_older_than_days_positive_int_accepted(days: int) -> None:
    get_config.cache_clear()
    sys.argv = ["sapporo", "--run-remove-older-than-days", str(days)]
    config = get_config()
    assert config.run_remove_older_than_days == days


# === snapshot_interval boundary values ===


def test_get_config_snapshot_interval_zero_raises_value_error() -> None:
    sys.argv = ["sapporo", "--snapshot-interval", "0"]
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        get_config()


def test_get_config_snapshot_interval_negative_raises_value_error() -> None:
    sys.argv = ["sapporo", "--snapshot-interval", "-1"]
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        get_config()


def test_get_config_snapshot_interval_one_succeeds() -> None:
    sys.argv = ["sapporo", "--snapshot-interval", "1"]
    config = get_config()
    assert config.snapshot_interval == 1


@given(st.integers(min_value=1, max_value=10000))
def test_get_config_snapshot_interval_positive_int_accepted(interval: int) -> None:
    get_config.cache_clear()
    sys.argv = ["sapporo", "--snapshot-interval", str(interval)]
    config = get_config()
    assert config.snapshot_interval == interval


# === drop_null_types ===


def test_drop_null_types_inlines_the_only_other_alternative() -> None:
    schema = {"anyOf": [{"type": "string"}, {"type": "null"}], "description": "A name", "title": "Name"}

    assert drop_null_types(schema) == {"type": "string", "description": "A name", "title": "Name"}


def test_drop_null_types_removes_null_default() -> None:
    schema = {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None}

    assert drop_null_types(schema) == {"type": "integer"}


def test_drop_null_types_keeps_a_default_that_is_not_null() -> None:
    schema = {"anyOf": [{"type": "boolean"}, {"type": "null"}], "default": False}

    assert drop_null_types(schema) == {"type": "boolean", "default": False}


def test_drop_null_types_keeps_the_other_alternatives_as_any_of() -> None:
    schema = {"anyOf": [{"type": "object"}, {"type": "string"}, {"type": "null"}]}

    assert drop_null_types(schema) == {"anyOf": [{"type": "object"}, {"type": "string"}]}


def test_drop_null_types_keeps_a_reference_next_to_its_description() -> None:
    schema = {"anyOf": [{"$ref": "#/components/schemas/State"}, {"type": "null"}], "description": "The state"}

    assert drop_null_types(schema) == {"$ref": "#/components/schemas/State", "description": "The state"}


def test_drop_null_types_reaches_nested_schemas() -> None:
    document = {
        "paths": {"/runs": {"get": {"parameters": [{"schema": {"anyOf": [{"type": "string"}, {"type": "null"}]}}]}}},
        "components": {
            "schemas": {
                "Log": {
                    "properties": {
                        "cmd": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]},
                        "inner": {"items": {"anyOf": [{"type": "integer"}, {"type": "null"}]}, "type": "array"},
                    }
                }
            }
        },
    }

    assert drop_null_types(document) == {
        "paths": {"/runs": {"get": {"parameters": [{"schema": {"type": "string"}}]}}},
        "components": {
            "schemas": {
                "Log": {
                    "properties": {
                        "cmd": {"type": "array", "items": {"type": "string"}},
                        "inner": {"items": {"type": "integer"}, "type": "array"},
                    }
                }
            }
        },
    }


def test_drop_null_types_leaves_a_schema_without_null_alternative_unchanged() -> None:
    schema = {"anyOf": [{"type": "object"}, {"type": "string"}], "default": None, "example": {"a": None}}

    assert drop_null_types(schema) == schema


_json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=8),
    lambda children: (
        st.lists(children, max_size=4)
        | st.dictionaries(
            st.sampled_from(["anyOf", "type", "default", "items", "properties", "x"]), children, max_size=4
        )
    ),
    max_leaves=20,
)


def _has_null_alternative(node: object) -> bool:
    if isinstance(node, list):
        return any(_has_null_alternative(item) for item in node)
    if isinstance(node, dict):
        any_of = node.get("anyOf")
        if isinstance(any_of, list) and {"type": "null"} in any_of:
            return True
        return any(_has_null_alternative(value) for value in node.values())
    return False


@given(document=_json_values)
def test_drop_null_types_pbt_leaves_no_null_alternative_and_is_idempotent(document: object) -> None:
    result = drop_null_types(document)

    assert not _has_null_alternative(result)
    assert drop_null_types(result) == result
