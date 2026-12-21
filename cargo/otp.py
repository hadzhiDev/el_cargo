"""
One-time codes (OTP) sent to the client's WhatsApp, used to log in to the Telegram bot
when a client with that phone number already exists.
"""
import logging
import secrets
from datetime import timedelta

from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from cargo.models import Client, PhoneOTP
from cargo.whatsapp import send_text

logger = logging.getLogger(__name__)

OTP_LENGTH = 6
OTP_TTL = timedelta(minutes=5)
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_COOLDOWN = timedelta(seconds=60)
OTP_MAX_PER_HOUR = 5


class OTPError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.message = message
        self.status = status


def _hash(wa_number, code):
    return salted_hmac('cargo.otp', f'{wa_number}:{code}', algorithm='sha256').hexdigest()


def send_otp(wa_number):
    """Generate a code, send it to WhatsApp and store its hash. Returns the client."""
    client = Client.objects.filter(wa_number=wa_number).first()
    if not client:
        raise OTPError("Клиент с таким номером не найден.", 404)

    now = timezone.now()
    sent_last_hour = PhoneOTP.objects.filter(wa_number=wa_number, created_at__gte=now - timedelta(hours=1))
    last = sent_last_hour.first()
    if last and now - last.created_at < OTP_RESEND_COOLDOWN:
        wait = int((OTP_RESEND_COOLDOWN - (now - last.created_at)).total_seconds()) + 1
        raise OTPError(f"Подождите {wait} сек. перед повторной отправкой кода.", 429)
    if sent_last_hour.count() >= OTP_MAX_PER_HOUR:
        raise OTPError("Слишком много запросов кода. Попробуйте через час.", 429)

    code = f"{secrets.randbelow(10 ** OTP_LENGTH):0{OTP_LENGTH}d}"
    message = (
        f"🔐 EL CARGO: ваш код для входа в Telegram-бот: {code}\n"
        f"Код действует {int(OTP_TTL.total_seconds() // 60)} минут. Никому не сообщайте его."
    )
    if not send_text(client.whatsapp_chat_id, message):
        raise OTPError("Не удалось отправить код в WhatsApp. Попробуйте позже.", 502)

    # only the newest code is valid
    PhoneOTP.objects.filter(wa_number=wa_number, is_used=False).update(is_used=True)
    PhoneOTP.objects.create(wa_number=wa_number, code_hash=_hash(wa_number, code))
    logger.info("OTP sent to %s (client %s)", wa_number, client.pk)
    return client


def verify_otp(wa_number, code):
    """Check the code. Returns the client on success, raises OTPError otherwise."""
    otp = PhoneOTP.objects.filter(
        wa_number=wa_number, is_used=False, created_at__gte=timezone.now() - OTP_TTL
    ).first()
    if not otp:
        raise OTPError("Код истёк или не запрашивался. Запросите новый код.", 400)
    if otp.attempts >= OTP_MAX_ATTEMPTS:
        raise OTPError("Слишком много неверных попыток. Запросите новый код.", 429)

    if not constant_time_compare(otp.code_hash, _hash(wa_number, code)):
        otp.attempts += 1
        otp.save(update_fields=['attempts'])
        attempts_left = OTP_MAX_ATTEMPTS - otp.attempts
        logger.info("Wrong OTP for %s, attempts left %s", wa_number, attempts_left)
        if attempts_left <= 0:
            raise OTPError("Слишком много неверных попыток. Запросите новый код.", 429)
        raise OTPError(f"Неверный код. Осталось попыток: {attempts_left}.", 400)

    otp.is_used = True
    otp.save(update_fields=['is_used'])

    client = Client.objects.filter(wa_number=wa_number).first()
    if not client:
        raise OTPError("Клиент с таким номером не найден.", 404)
    logger.info("OTP verified for %s (client %s)", wa_number, client.pk)
    return client
