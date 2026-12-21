"""Entry point: ``python -m marquee --config config.yaml`` (or the ``marquee`` script)."""

from __future__ import annotations

import argparse
import logging
import os
import sys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="marquee", description="Home theater controller")
    parser.add_argument("-c", "--config", default=os.environ.get("MARQUEE_CONFIG", "config.yaml"))
    parser.add_argument("--host", default=None, help="bind address (overrides config)")
    parser.add_argument("--port", type=int, default=None, help="port (overrides config)")
    parser.add_argument("--check", action="store_true", help="validate the config and exit")
    parser.add_argument("--log-level", default=os.environ.get("MARQUEE_LOG_LEVEL", "info"))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    from pathlib import Path

    import yaml

    from .config import ConfigError, load_yaml
    from .config_store import ConfigStore

    try:
        if not Path(args.config).exists():
            raise ConfigError(f"config file not found: {args.config}")
        raw = load_yaml(Path(args.config).read_text(encoding="utf-8")) or {}
        data_dir = os.environ.get("MARQUEE_DATA_DIR") or (raw.get("server") or {}).get("data_dir") or "data"
        store = ConfigStore(args.config, data_dir)
        cfg = store.load()  # includes secrets saved from the UI
        try:
            store.doc()     # the stricter parser Settings uses: catches repeated keys
        except ConfigError as e:
            if args.check:
                raise
            logging.getLogger("marquee").warning("%s Until then, Settings can't be edited.", e)
    except (ConfigError, yaml.YAMLError) as e:
        print(f"Config error: {e}", file=sys.stderr)
        sys.exit(2)

    if args.check:
        from .drivers import get_driver_class

        problems = 0
        for d in cfg.devices:
            try:
                get_driver_class(d.type)(d)
            except Exception as e:
                problems += 1
                print(f"  device {d.id}: {e}", file=sys.stderr)
        print(f"{args.config}: {len(cfg.devices)} devices, {len(cfg.activities)} activities"
              + (f", {problems} device problem(s)" if problems else ", OK"))
        sys.exit(1 if problems else 0)

    import uvicorn

    from .api import create_app

    app = create_app(args.config)
    uvicorn.run(
        app,
        host=args.host or cfg.server.host,
        port=args.port or cfg.server.port,
        log_level=args.log_level.lower(),
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
