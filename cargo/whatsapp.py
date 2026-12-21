import logging

from django.conf import settings

from whatsapp_api_client_python import API

logger = logging.getLogger(__name__)

greenAPI = API.GreenAPI(
    settings.GREEN_API_ID,
    settings.GREEN_API_TOKEN
)


def build_load_message(load):
    client = load.client
    return f"""👋 Ассалоому Алейкум, урматтуу кардар. Код {client.code}, {load.date} — Складка жүгүңүз келип түштү!

🔢 Трек номер:
{load.code}

💰 Төлөм суммасы: {load.price} сом

📍 Дарек: Карасуйская 13а. Ошский район, Мээрим ресторандын жанында.
🕒 Иштөө убактысы: 11:00 — 18:00
📅 Жумуш күндөрү: Дүйшөмбүдөн ишембиге чейин

🤝 Урматтоо менен, EL CARGO
📞 Тел: 0772901547
"""


def send_text(chat_id, text):
    """Send a WhatsApp message via GreenAPI. Returns True on success."""
    try:
        response = greenAPI.sending.sendMessage(chat_id, text)
    except Exception:
        logger.exception("WhatsApp send error to %s", chat_id)
        return False

    if response.code != 200:
        logger.warning("WhatsApp send failed to %s: %s %s", chat_id, response.code, response.data)
        return False
    return True


def send_load_to_client(load):
    """
    Send the load notification to the client's WhatsApp.
    Marks the load as sent and returns True on success.
    """
    if not load.client or not load.client.whatsapp_chat_id:
        return False

    if not send_text(load.client.whatsapp_chat_id, build_load_message(load)):
        logger.warning("Load %s was not sent to client %s", load.pk, load.client.pk)
        return False

    load.sent_to_client = True
    load.save(update_fields=["sent_to_client"])
    return True
