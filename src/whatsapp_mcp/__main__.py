import argparse
import sys
from importlib.metadata import PackageNotFoundError, version

from .config import CONFIG_ENV_VAR, Config, load_config, resolve_config_path
from .db import ENV_VAR, check_schema, resolve_db_path
from .errors import ConfigError, WhatsAppDBError
from .server import create_server


def _version() -> str:
    try:
        return version("whatsapp-mcp")
    except PackageNotFoundError:
        return "unknown"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whatsapp-mcp",
        description="Read-only MCP server (stdio) over the local WhatsApp desktop database.",
    )
    parser.add_argument(
        "--db", help=f"path to ChatStorage.sqlite (default: ${ENV_VAR} or the standard location)"
    )
    parser.add_argument(
        "--config", help=f"path to config.toml (default: ${CONFIG_ENV_VAR} or standard location)"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate database and config, print a pass/fail summary and exit",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    failures: list[str] = []
    db_path = None
    try:
        db_path = resolve_db_path(args.db)
    except Exception:
        failures.append("database: invalid database path")
    if db_path is not None:
        try:
            check_schema(db_path)
        except WhatsAppDBError as exc:
            failures.append(f"database: {exc}")
        except Exception:
            failures.append("database: unexpected error")
    config = Config()
    try:
        config_path, explicit = resolve_config_path(args.config)
        config = load_config(config_path, required=explicit)
    except ConfigError as exc:
        failures.append(f"config: {exc}")
    except RuntimeError:
        failures.append("config: invalid config path")
    except Exception:
        failures.append("config: unexpected error")

    if args.check:
        if failures:
            print("whatsapp-mcp check: FAIL")
            for line in failures:
                print(f"  {line}")
            raise SystemExit(1)
        print("whatsapp-mcp check: PASS (database and config OK)")
        return
    if failures:
        for line in failures:
            print(f"whatsapp-mcp: startup failed: {line}", file=sys.stderr)
        raise SystemExit(1)
    assert db_path is not None
    create_server(db_path, config, _version()).run("stdio")


if __name__ == "__main__":
    main()
