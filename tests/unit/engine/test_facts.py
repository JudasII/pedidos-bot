"""Clear phrases read before the LLM. Customer wording is Spanish on purpose."""

import pytest

from pedidos_bot.engine.actions import Action, AskQuestion, SetAddress, SetName, SetPayment
from pedidos_bot.engine.facts import read_facts
from pedidos_bot.engine.resolver import MenuResolver
from tests.factories import sample_config

RESOLVER = MenuResolver(sample_config("burger_demo"))
TRANSFER = SetPayment(method="transferencia")
HOW = AskQuestion(topic="payment")


@pytest.mark.parametrize(
    ("text", "facts", "rest"),
    [
        ("te pago por transferencia", (TRANSFER,), ""),
        ("Y te pago con nequi porfa", (SetPayment(method="nequi"),), ""),
        ("una doble, pago en efectivo", (SetPayment(method="efectivo"),), "una doble"),
        ("a nombre de Ana Sofía Prueba", (SetName(name="Ana Sofía Prueba"),), ""),
        ("Me regalas la cuenta para transferirte", (TRANSFER, HOW), ""),
        ("En esta dirección: Cra 7 # 45-10", (SetAddress(address="Cra 7 # 45-10"),), ""),
        (
            "en esta direccion\nCra 7 # 45-10\n\nEn el centro\nMe mandas una doble\ny una coca",
            (SetAddress(address="Cra 7 # 45-10\nEn el centro"),),
            "Me mandas una doble\ny una coca",
        ),
    ],
)
def test_a_clear_phrase_is_taken_out_of_the_message(
    text: str, facts: tuple[Action, ...], rest: str
) -> None:
    assert read_facts(text, RESOLVER) == (facts, rest)


@pytest.mark.parametrize(
    "text",
    [
        "una doble, sin cebolla.",
        "te pago con 50 mil",  # an amount, not a method
        "te pago con bitcoin",  # unknown: the rest of the pipeline says so
        "la transferencia va a nombre de Beto",  # who pays, not who the order is for
        "me regalas unas papas",
        "ya no te pago por transferencia",
        "esta dirección",
        "a nombre de quién?",
    ],
)
def test_anything_else_is_left_untouched(text: str) -> None:
    assert read_facts(text, RESOLVER) == ((), text)
