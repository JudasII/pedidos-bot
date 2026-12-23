"""Whole orders told in few messages, with several facts in each.

The shapes come from real chats; every order, name and address here is invented.
"""

import pytest

from pedidos_bot.engine.lifecycle import LifecycleState as S
from pedidos_bot.engine.policy import Step
from tests.e2e.harness import Chat
from tests.factories import sample_config

BURGER = sample_config("burger_demo")
MINIMAL = sample_config("minimal_demo")

DOBLE = ("hamburguesa_doble", 1, {"sin_cebolla"})
COCA = ("coca_cola", 1, {"gaseosa_personal"})


async def _order(chat: Chat, *said: str) -> None:
    for text in said:
        reply = await chat.say(text)
        assert "entendí" not in reply and "No pude" not in reply and "no vendemos" not in reply


def _facts(chat: Chat) -> tuple[str | None, str | None, str | None]:
    cart = chat.conversation.cart
    address = cart.address.text if cart.address else None
    return cart.customer_name, address, cart.payment.method_id if cart.payment else None


async def test_order_then_address_payment_and_name_together() -> None:
    chat = Chat(BURGER)
    await _order(
        chat,
        "Buenas noches\n\nPara pedir un domicilio por favor",
        "Me mandas una doble sin cebolla y una coca cola personal",
        "En esta dirección\nCalle 10 # 20-30\nEdificio Prueba\nApto 101\n\n"
        "Te pago por transferencia\n\nA nombre de Ana Prueba",
    )
    assert chat.lines == [DOBLE, COCA]
    address = "Calle 10 # 20-30\nEdificio Prueba\nApto 101"
    assert _facts(chat) == ("Ana Prueba", address, "transfer")
    assert chat.conversation.asked is Step.PHONE
    await _order(chat, "3001234567", "sí")
    assert chat.state is S.PENDING_STAFF_CONFIRMATION


async def test_everything_in_one_message() -> None:
    chat = Chat(BURGER)
    await _order(
        chat,
        "Buenas tardes\nPara pedir un domicilio por favor\n\n"
        "Me mandas una doble sin cebolla\nUna coca cola personal\n"
        "En esta dirección: Cra 7 # 45-10 barrio Prueba, frente al parque\n\n"
        "a nombre de Beto Prueba, te pago por transferencia",
    )
    assert chat.lines == [DOBLE, COCA]
    address = "Cra 7 # 45-10 barrio Prueba, frente al parque"
    assert _facts(chat) == ("Beto Prueba", address, "transfer")
    assert chat.conversation.asked is Step.PHONE


async def test_the_address_first_and_the_items_after() -> None:
    chat = Chat(BURGER)
    await _order(
        chat,
        "buenas, para un domicilio",
        "En esta dirección\nCalle 10 # 20-30\n\nY te pago en efectivo",
        "mándame una especial y un agua porfa",
    )
    assert chat.lines == [("hamburguesa_especial", 1, set()), ("agua", 1, set())]
    assert _facts(chat) == (None, "Calle 10 # 20-30", "cash")


async def test_facts_wait_for_an_open_question_about_an_item() -> None:
    chat = Chat(BURGER)
    await _order(chat, "me regalas unas papas", "A nombre de Ana Prueba\nTe pago por nequi")
    assert chat.conversation.asked is Step.REQUIRED_CHOICE  # still owed: which size
    await _order(chat, "familiar")
    assert chat.lines == [("papas_fritas", 1, {"papas_familiar"})]
    assert _facts(chat) == ("Ana Prueba", None, "transfer")


async def test_facts_given_when_the_bot_asked_something_else() -> None:
    chat = Chat(BURGER)
    await _order(chat, "una sencilla", "no", "Ana Prueba")
    assert chat.conversation.asked is Step.PHONE
    await _order(chat, "En esta dirección\nCalle 10 # 20-30 apto 101")  # its digits aren't a phone
    assert _facts(chat) == ("Ana Prueba", "Calle 10 # 20-30 apto 101", None)
    assert chat.conversation.asked is Step.PHONE


async def test_pickup_said_when_asked_for_the_name_is_not_the_name() -> None:
    chat = Chat(BURGER)
    await _order(chat, "una sencilla", "no", "para recoger", "A nombre de Ana Prueba")
    assert chat.conversation.cart.fulfillment == "pickup"
    assert _facts(chat)[0] == "Ana Prueba"
    assert chat.conversation.asked is Step.PHONE


@pytest.mark.parametrize(
    "ask",
    [
        "Me regalas la cuenta para transferir",
        "Te pago por transferencia, me regalas la llave por favor",
        "Regálame el QR porfa",
        "me pasas el número de cuenta?",
    ],
)
async def test_asking_for_the_account_is_not_an_order(ask: str) -> None:
    chat = Chat(BURGER)
    await _order(chat, "una sencilla", ask)
    assert "datos de la cuenta" in chat.reply.text
    assert chat.lines == [("hamburguesa_sencilla", 1, set())]
    assert _facts(chat)[2] == "transfer"
    assert chat.conversation.clarifications == ()


async def test_another_restaurant_reads_the_same_phrases() -> None:
    chat = Chat(MINIMAL)
    await _order(chat, "Me mandas un perro sencillo\nA nombre de Ana Prueba\nTe pago en efectivo")
    assert chat.lines == [("perro_sencillo", 1, set())]
    assert _facts(chat) == ("Ana Prueba", None, "efectivo")


async def test_who_sent_a_transfer_is_not_who_the_order_is_for() -> None:
    chat = Chat(BURGER)
    await chat.say("una sencilla\nA nombre de Ana Prueba")
    await chat.say("la transferencia va a nombre de Beto Prueba")
    assert _facts(chat)[0] == "Ana Prueba"
