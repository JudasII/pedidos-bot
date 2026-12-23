"""Facts said in a fixed phrase, read before the LLM and taken out of the message.

Customers often send the address, the payment and the name together, or with the order:

    En esta dirección
    Calle 10 # 20-30

    Te pago por transferencia
    A nombre de Ana

Only phrases that can't mean anything else are read here. The rest of the message goes on
through the pipeline, so free wording is still the model's job.
"""

from __future__ import annotations

import re

from pedidos_bot.engine.actions import Action, AskQuestion, SetAddress, SetName, SetPayment
from pedidos_bot.engine.resolver import MatchMethod, MenuResolver

_START = r"(?:^|(?<=[\n,.]))[ \t]*(?:y[ \t]+)?"
_END = r"[ \t]*(?=[\n,.]|$)[,.]?"
_POLITE = r"(?:[ \t]+(?:por[ \t]?fa(?:vor|s)?))?"
_GIVE_ME = (
    r"(?:me[ \t]+(?:regalas|pasas|das|env[ií]as|mandas)"
    r"|reg[aá]lame|p[aá]same|env[ií]ame|m[aá]ndame)"
)
_PAYMENT = re.compile(
    rf"{_START}(?:te |les |le )?(?:pago|pagar[ií]a)[ \t]+(?:por|con|en)[ \t]+"
    rf"(?P<method>[^\n,.]+?){_POLITE}{_END}",
    re.IGNORECASE,
)
_NAME = re.compile(
    rf"{_START}(?:es |va |ser[ií]a )?a nombre de[ \t]+"
    rf"(?P<name>[^\W\d_]+(?:[ \t]+[^\W\d_]+){{0,4}}){_END}",
    re.IGNORECASE,
)
_ACCOUNT = re.compile(
    rf"{_START}{_GIVE_ME}"
    r"[ \t]+(?:la cuenta|el n[uú]mero de(?: la)? cuenta|el qr|la llave|los datos de la cuenta)"
    r"(?:[ \t]+para[ \t]+(?:transferir(?:te|les)?|pagar(?:te|les)?|la transferencia))?"
    rf"{_POLITE}\??{_END}",
    re.IGNORECASE,
)
_ADDRESS = re.compile(
    rf"{_START}(?:(?:en|a|para)[ \t]+)?esta direcci[oó]n[ \t]*:?\s*(?P<address>\S.*?)"
    rf"(?=\n[ \t]*(?:{_GIVE_ME}|quiero|quisiera)\b|$)",
    re.IGNORECASE | re.DOTALL,
)
"""Announced, an address runs until an order starts or the message ends: its lines have no
fixed form."""
_TRANSFER = "transferencia"


def read_facts(text: str, resolver: MenuResolver) -> tuple[tuple[Action, ...], str]:
    """The facts in `text`, and the text without them ("" if nothing else was said)."""
    facts: list[Action] = []

    def is_payment(method: str) -> bool:
        return resolver.resolve_payment(method).method is MatchMethod.EXACT

    def payment(match: re.Match[str]) -> str:
        if not is_payment(match["method"]):
            return match[0]  # "con 50 mil": not a method, so not for here
        facts.append(SetPayment(method=match["method"]))
        return "\n"

    def account(match: re.Match[str]) -> str:
        if is_payment(_TRANSFER):
            facts.append(SetPayment(method=_TRANSFER))
        facts.append(AskQuestion(topic="payment"))
        return "\n"

    def name(match: re.Match[str]) -> str:
        facts.append(SetName(name=match["name"]))
        return "\n"

    def address(match: re.Match[str]) -> str:
        facts.append(SetAddress(address=re.sub(r"\n{2,}", "\n", match["address"].strip())))
        return "\n"

    rest = _PAYMENT.sub(payment, text)
    rest = _ACCOUNT.sub(account, rest)
    rest = _NAME.sub(name, rest)
    rest = _ADDRESS.sub(address, rest)
    return (tuple(facts), rest.strip(" \t\n,.")) if facts else ((), text)
