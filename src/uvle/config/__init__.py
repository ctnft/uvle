"""Local configuration: schema, defaults, and loading."""

from .loader import CONFIG_FILENAME, ConfigError, LoadedConfig, load
from .schema import SCHEMA_VERSION, SPEC, defaults, json_schema, validate

__all__ = ["CONFIG_FILENAME", "ConfigError", "LoadedConfig", "load", "SCHEMA_VERSION", "SPEC",
           "defaults", "json_schema", "validate"]
