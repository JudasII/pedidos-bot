"""From chat exports to masked transcripts, all inside one private folder.

    <out>/raw/      the exports as they arrived
    <out>/masked/   one JSON file per conversation, without names, phones or addresses

Usually the restaurant exports its chats with customers, and the one sender in every chat
is the restaurant. A customer can also export their own chats with several restaurants:
then the customer is named, everyone else in each chat is the restaurant, and the
restaurant's side names the transcript, since the customer is the same in all of them.

Exports of the same chat (a snapshot today, another next week) land in the same transcript.
They are joined in order and nothing is ever dropped: a message present in both appears
once, and one that differs between them (deleted or edited meanwhile) is kept both ways.

Masking is best effort. It removes what has a shape (phones, addresses, account numbers,
emails, links), the names of the people in the chat, and names introduced as such ("a
nombre de..."). It can't know a name someone just mentions, or an address given as "next
to the bakery". So masked transcripts stay private too: nothing
derived from them goes into the repository without a person rewriting it.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import unicodedata
import zipfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Literal

from pedidos_bot.chats.whatsapp import Kind, ParsedChat, parse
from pedidos_bot.models import FrozenModel
from pedidos_bot.observability.masking import hash_customer, mask_text

RESTAURANT = "restaurant"
CUSTOMER = "customer"
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_LINK = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_ACCOUNT = re.compile(r"(?<![\d.,$])\d(?:[ -]?\d){8,}(?![\d.,]\d)")
"""Nine digits or more: bank accounts and transfer keys. Prices never get that long."""
_COORDINATES = re.compile(r"-?\d{1,2}\.\d{3,},\s*-?\d{1,3}\.\d{3,}")
_ADDRESS_NUMBER = re.compile(
    r"\[address\](?:[ \t]*(?:#|-|[a-z]\b|\d+\b))*[ \t]*\d+\b", re.IGNORECASE
)
"""The rest of a street number ("# 45 a 10") that the street pattern leaves behind."""
_BUILDING = re.compile(
    r"(?:\[address\][ \t]*)?\b(?:edificio|urbanizaci[oó]n|conjunto|apto?|apartamento|torre|bloque"
    r"|frente (?:al?|a la))\b[^\n,]*",
    re.IGNORECASE,
)
_INTRODUCED = re.compile(
    r"\b(?i:a nombre de|titular:?|te atiende)[ \t]+"
    r"([A-ZÁÉÍÓÚÑ][^\W\d_]+(?:[ \t]+[A-ZÁÉÍÓÚÑ][^\W\d_]+)*)"
)
"""A name someone gives for an order or an account."""
_UNNAMED = {"tú", "you"}
"""How WhatsApp writes whoever exported the chat: the same word for everyone."""
_ACCENTS = {"a": "[aá]", "e": "[eé]", "i": "[ií]", "o": "[oó]", "u": "[uúü]", "n": "[nñ]"}
_MIN_NAME_PART = 3
"""Shorter parts of a name ("de", "la") are ordinary words."""


class ChatImportError(Exception):
    """The exports can't be imported as asked. The message is human-readable."""


class Line(FrozenModel):
    at: datetime
    role: str
    """`restaurant`, `customer`, or `customer_2`... when several people write in a group."""
    kind: Kind = "text"
    text: str = ""


class Transcript(FrozenModel):
    source: Literal["whatsapp"] = "whatsapp"
    chat_id: str
    """A hash of who the chat is with: the same chat imported twice gets the same id."""
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Imported:
    export: Path
    chat_id: str | None
    """None if nothing could be read from the export."""
    messages: int = 0
    """Lines in the transcript after this import."""
    added: int = 0
    """How many of them this export brought."""
    notices: int = 0
    stray_lines: int = 0
    kinds: tuple[tuple[str, int], ...] = ()


def mask(
    chat: ParsedChat,
    restaurant: Iterable[str],
    salt: str,
    export: str = "",
    *,
    by_customer: bool = False,
    exporter: str = "",
) -> Transcript:
    """Replace who wrote with a role, and what identifies a customer with a placeholder.

    The restaurant's own name stays in the text: it is often a word of the menu.
    The chat is named by its customers, or by its restaurant side when a customer exported
    it (`by_customer`), plus the `exporter`, whose name the export itself doesn't give.
    `export` names it when that side never wrote.
    """
    staff = set(restaurant)
    customers = sorted(chat.senders - staff)
    roles = {name: RESTAURANT for name in staff}
    for position, name in enumerate(customers, 1):
        roles[name] = CUSTOMER if position == 1 else f"{CUSTOMER}_{position}"
    introduced = [name for m in chat.messages for name in _INTRODUCED.findall(m.text)]
    people = [*customers, exporter, *introduced]
    parts = {part.lower() for name in people for part in re.findall(r"[^\W\d_]+", name)}
    long_parts = sorted((p for p in parts if len(p) >= _MIN_NAME_PART), key=len, reverse=True)
    names = re.compile(rf"\b(?:{'|'.join(map(_any_accent, long_parts))})\b", re.IGNORECASE)

    def clean(text: str) -> str:
        text = _EMAIL.sub("[email]", _LINK.sub("[link]", text))
        text = _COORDINATES.sub("[location]", text)
        text = _ADDRESS_NUMBER.sub("[address]", mask_text(text))
        text = _ACCOUNT.sub("[number]", _BUILDING.sub("[address]", text))
        return names.sub("[name]", text) if long_parts else text

    lines = tuple(
        Line(at=m.at, role=roles[m.sender], kind=m.kind, text=clean(m.text)) for m in chat.messages
    )
    side = sorted(staff & chat.senders) if by_customer else customers
    identity = "|".join(side) or export
    if exporter:
        identity = f"{exporter}|{identity}"
    return Transcript(chat_id=hash_customer(identity, salt), lines=lines)


def _any_accent(word: str) -> str:
    """A pattern for `word` with or without accents: people drop them when they type."""
    plain = "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c))
    return "".join(_ACCENTS.get(letter, re.escape(letter)) for letter in plain)


def find_exports(paths: Iterable[Path]) -> list[Path]:
    """The `.txt` and `.zip` files in `paths`, looking inside folders."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found += sorted(p for p in path.rglob("*") if p.suffix.lower() in (".txt", ".zip"))
        elif path.is_file():
            found.append(path)
        else:
            raise ChatImportError(f"{path}: not found")
    return found


def read_export(path: Path) -> str:
    """The chat text of an export. A `.zip` (chat with media) is read without unpacking it."""
    if path.suffix.lower() != ".zip":
        return path.read_bytes().decode("utf-8", errors="replace")
    try:
        with zipfile.ZipFile(path) as archive:
            texts = [name for name in archive.namelist() if name.lower().endswith(".txt")]
            if not texts:
                raise ChatImportError(f"{path}: no chat text inside")
            return archive.read(texts[0]).decode("utf-8", errors="replace")
    except zipfile.BadZipFile as error:
        raise ChatImportError(f"{path}: not a zip file") from error


def import_exports(
    paths: Iterable[Path],
    out: Path,
    *,
    salt: str,
    restaurant: Iterable[str] = (),
    customer: Iterable[str] = (),
    exporter: str = "",
    month_first: bool = False,
) -> list[Imported]:
    """Store each export under `out/raw` and write its masked transcript to `out/masked`.

    Name the `customer` when a customer exported their own chats with restaurants, and the
    `exporter` when the chats only call them "Tú".
    """
    restaurant, customer = set(restaurant), set(customer)
    if restaurant and customer:
        raise ChatImportError("name the --customer or --restaurant, not both")
    if exporter and not customer:
        raise ChatImportError("--exporter goes with --customer")
    if not exporter and any(name.lower() in _UNNAMED for name in customer):
        raise ChatImportError(
            "every phone calls its owner that: pass the owner's real name with --exporter, to "
            "mask it and to keep their chats apart from other people's"
        )
    exports = find_exports(paths)
    chats = [(path, parse(read_export(path), month_first=month_first)) for path in exports]
    if not customer:
        restaurant = restaurant or _in_every_chat([chat for _, chat in chats if chat.messages])
    raw, masked = out / "raw", out / "masked"
    raw.mkdir(parents=True, exist_ok=True)
    masked.mkdir(parents=True, exist_ok=True)
    results = []
    for path, chat in chats:
        _store(path, raw)
        if not chat.messages:
            results.append(Imported(path, None, stray_lines=chat.stray_lines))
            continue
        staff = chat.senders - customer if customer else restaurant
        transcript = mask(
            chat, staff, salt, export=path.name, by_customer=bool(customer), exporter=exporter
        )
        target = masked / f"{transcript.chat_id}.json"
        known: tuple[Line, ...] = ()
        if target.exists():
            known = Transcript.model_validate_json(target.read_text(encoding="utf-8")).lines
        transcript = transcript.model_copy(update={"lines": join(known, transcript.lines)})
        target.write_text(transcript.model_dump_json(indent=2) + "\n", encoding="utf-8")
        kinds = Counter(line.kind for line in transcript.lines)
        results.append(
            Imported(
                path,
                transcript.chat_id,
                messages=len(transcript.lines),
                added=len(transcript.lines) - len(known),
                notices=chat.notices,
                stray_lines=chat.stray_lines,
                kinds=tuple(sorted(kinds.items())),
            )
        )
    return results


def join(known: tuple[Line, ...], new: tuple[Line, ...]) -> tuple[Line, ...]:
    """Two snapshots of one chat as a single transcript, in order, dropping nothing."""
    joined: list[Line] = []
    matcher = SequenceMatcher(a=known, b=new, autojunk=False)
    for change, a_from, a_to, b_from, b_to in matcher.get_opcodes():
        if change == "equal":
            joined += known[a_from:a_to]
        else:  # only in one of them, or different in each: keep it all, by time
            joined += sorted(known[a_from:a_to] + new[b_from:b_to], key=lambda line: line.at)
    return tuple(joined)


def _in_every_chat(chats: list[ParsedChat]) -> set[str]:
    """The one sender who writes in all the chats is the restaurant. Never a guess."""
    shared = set.intersection(*(chat.senders for chat in chats)) if len(chats) > 1 else set()
    if len(shared) == 1:
        return shared
    if not shared:
        reason = "nobody writes in every chat" if len(chats) > 1 else "one chat alone can't tell"
    else:
        reason = f"{', '.join(sorted(shared))} all write in every chat"
    raise ChatImportError(
        f"can't tell who the restaurant is ({reason}): pass its name as it appears in the "
        "chats with --restaurant"
    )


def _store(export: Path, raw: Path) -> None:
    """Keep the export as it arrived. The content hash keeps equal names apart."""
    if raw in export.resolve().parents:
        return
    digest = hashlib.sha256(export.read_bytes()).hexdigest()[:8]
    shutil.copy2(export, raw / f"{digest}-{export.name}")
