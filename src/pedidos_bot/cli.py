"""Command-line entry point."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from dotenv import dotenv_values
from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from pedidos_bot import __version__
from pedidos_bot.app import run_chat, run_telegram
from pedidos_bot.channels.base import ChannelError
from pedidos_bot.chats.transcripts import ChatImportError, import_exports
from pedidos_bot.config.loader import (
    ConfigError,
    config_json_schema_text,
    load_config,
    load_restaurant,
    resolve_staff_chat_id,
)
from pedidos_bot.engine.actions import actions_json_schema
from pedidos_bot.engine.resolver import MenuResolver
from pedidos_bot.observability.logging import configure_logging
from pedidos_bot.settings import Settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pedidos-bot",
        description="Conversational ordering assistant for restaurants.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    config = sub.add_parser("config", help="restaurant configuration tools")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    validate = config_sub.add_parser("validate", help="validate restaurant YAML files")
    validate.add_argument("paths", nargs="+", type=Path)
    schema = config_sub.add_parser("schema", help="print the configuration JSON Schema")
    schema.add_argument("--output", type=Path, help="write to a file instead of stdout")

    chat = sub.add_parser("chat", help="chat with the bot in the terminal, with the fake LLM")
    chat.add_argument("--restaurant", required=True)
    chat.add_argument("--config-dir", type=Path, default=Path("config/restaurants"))

    run = sub.add_parser("run", help="answer customers on Telegram (settings come from .env)")
    run.add_argument("--restaurant", required=True)
    run.add_argument("--config-dir", type=Path, default=Path("config/restaurants"))

    nlu = sub.add_parser("nlu", help="LLM contract tools")
    nlu_sub = nlu.add_subparsers(dest="nlu_command", required=True)
    nlu_schema = nlu_sub.add_parser("schema", help="print the actions JSON Schema")
    nlu_schema.add_argument("--output", type=Path, help="write to a file instead of stdout")

    chats = sub.add_parser("chats", help="tools for real chats (private data)")
    chats_sub = chats.add_subparsers(dest="chats_command", required=True)
    chats_import = chats_sub.add_parser(
        "import", help="store WhatsApp exports and write their masked transcripts"
    )
    chats_import.add_argument(
        "paths", nargs="+", type=Path, help=".txt or .zip exports, or folders"
    )
    chats_import.add_argument("--out", type=Path, default=Path("data/private/chats"))
    chats_import.add_argument(
        "--restaurant",
        action="append",
        default=[],
        help="the restaurant's name as it appears in the chats (repeatable)",
    )
    chats_import.add_argument(
        "--customer",
        action="append",
        default=[],
        help="the customer's name, when a customer exported their chats with restaurants "
        "(repeatable)",
    )
    chats_import.add_argument(
        "--exporter",
        default="",
        help='real name of whoever exported the chats, when they only say "Tú"',
    )
    chats_import.add_argument(
        "--month-first", action="store_true", help="dates are month/day, not day/month"
    )

    resolve = sub.add_parser("resolve", help="debug the menu resolver with customer wording")
    resolve.add_argument("--restaurant", required=True)
    resolve.add_argument("--config-dir", type=Path, default=Path("config/restaurants"))
    resolve.add_argument("--payment", action="store_true", help="resolve a payment method")
    resolve.add_argument("text")
    resolve.add_argument("modifiers", nargs="*")
    return parser


def _validate(paths: Sequence[Path]) -> int:
    failed = 0
    for path in paths:
        try:
            config = load_config(path)
        except ConfigError as exc:
            failed += 1
            print(exc, file=sys.stderr)
        else:
            products = sum(1 for _ in config.menu.products())
            print(f"{path}: OK ({config.restaurant.id}, {products} products)")
    return 1 if failed else 0


def _schema(text: str, output: Path | None) -> int:
    if output is None:
        sys.stdout.write(text)
    else:
        output.write_text(text, encoding="utf-8")
        print(f"wrote {output}")
    return 0


def _resolve(args: argparse.Namespace) -> int:
    try:
        resolver = MenuResolver(load_restaurant(args.restaurant, args.config_dir))
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.payment:
        match = resolver.resolve_payment(args.text)
        print(f"payment: {match.status} {[(c.id, c.score) for c in match.candidates]}")
        return 0
    item = resolver.resolve_item(args.text, args.modifiers)
    product = item.product
    print(
        f"product: {product.status} via {product.method} "
        f"{[(c.id, c.score) for c in product.candidates]}"
    )
    for match in item.modifiers:
        print(
            f"modifier {match.query!r}: {match.status} "
            f"{[(c.group_id, c.id, c.score) for c in match.candidates]}"
        )
    return 0


class _Salt(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    pii_hash_salt: str = ""


def _chats_import(args: argparse.Namespace) -> int:
    out: Path = args.out.resolve()
    if ("data", "private") not in zip(out.parts, out.parts[1:], strict=False):
        print("--out must be inside data/private/: real chats live nowhere else", file=sys.stderr)
        return 1
    salt = _Salt().pii_hash_salt
    if not salt:
        print("PII_HASH_SALT is not set (see .env.example)", file=sys.stderr)
        return 1
    try:
        results = import_exports(
            args.paths,
            out,
            salt=salt,
            restaurant=args.restaurant,
            customer=args.customer,
            exporter=args.exporter,
            month_first=args.month_first,
        )
    except ChatImportError as exc:
        print(exc, file=sys.stderr)
        return 1
    for result in results:
        if result.chat_id is None:
            print(
                f"{result.export.name}: NOT READ, {result.stray_lines} lines in an unknown format"
            )
            continue
        kinds = ", ".join(f"{count} {kind}" for kind, count in result.kinds)
        new = f"{result.added} new" if result.added else "nothing new"
        print(
            f"{result.export.name}: {result.chat_id}, {result.messages} messages, {new} ({kinds})"
        )
    unread = sum(1 for result in results if result.chat_id is None)
    print(f"{len(results) - unread} transcripts in {out / 'masked'}; originals in {out / 'raw'}")
    print("Masking is best effort: read the transcripts before using them, and keep them private.")
    return 1 if unread else 0


def _chat(args: argparse.Namespace) -> int:
    try:
        config = load_restaurant(args.restaurant, args.config_dir)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    configure_logging("ERROR")  # turn logs would get in the way of the chat
    asyncio.run(run_chat(config))
    return 0


def _run(args: argparse.Namespace) -> int:
    try:
        config = load_restaurant(args.restaurant, args.config_dir)
        settings = Settings()  # type: ignore[call-arg]  # values come from the environment
        # The staff chat's variable is named by the config, so it is read apart from Settings.
        dotenv = {name: value for name, value in dotenv_values(".env").items() if value}
        staff_chat = resolve_staff_chat_id(config, {**dotenv, **os.environ})
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    except ValidationError as exc:
        # Names only: the values are secrets.
        missing = ", ".join(str(error["loc"][0]).upper() for error in exc.errors())
        print(f"missing or invalid settings: {missing} (see .env.example)", file=sys.stderr)
        return 1
    try:
        asyncio.run(run_telegram(config, settings, staff_chat))
    except ChannelError as exc:
        print(f"telegram: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "config":
        if args.config_command == "validate":
            return _validate(args.paths)
        return _schema(config_json_schema_text(), args.output)
    if args.command == "nlu":
        text = json.dumps(actions_json_schema(), indent=2, ensure_ascii=False) + "\n"
        return _schema(text, args.output)
    if args.command == "chat":
        return _chat(args)
    if args.command == "run":
        return _run(args)
    if args.command == "chats":
        return _chats_import(args)
    if args.command == "resolve":
        return _resolve(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
