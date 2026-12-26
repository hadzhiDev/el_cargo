import os
import re
import sys
import html
import logging
from logging.handlers import RotatingFileHandler
import telebot
from telebot import types
from telebot.apihelper import ApiTelegramException
import sqlite3
from datetime import datetime
from pathlib import Path
from decouple import AutoConfig

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent
MEDIA_DIR = BASE_DIR / 'media'
LOG_DIR = BASE_DIR / 'logs'

# ---------- Django: бот работает с моделями напрямую через ORM, без HTTP API ----------
# Должно выполниться до импорта чего-либо из cargo/core.
sys.path.insert(0, str(PROJECT_DIR))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')
import django
django.setup()

from django.conf import settings
from django.db import DatabaseError, close_old_connections
from django.db.models import IntegerField, Max
from django.db.models.functions import Cast
from phonenumber_field.phonenumber import to_python as parse_phone
from cargo.models import Client
from cargo.otp import OTPError, send_otp, verify_otp
from cargo.serializers import ClientSerializer

# Bot and Django share one .env in the project root
config = AutoConfig(search_path=PROJECT_DIR)

API_TOKEN = config("API_TOKEN")
ADMIN_BOT_API_TOKEN = config("ADMIN_BOT_API_TOKEN")
ADMIN_BOT_CHAT_ID = config("ADMIN_BOT_CHAT_ID")
LOG_LEVEL = config("BOT_LOG_LEVEL", default="INFO").upper()
# Минимальный код клиента: первый код = CLIENT_START_CODE + 1. Если в Django или users.db уже есть
# коды больше, нумерация продолжается после самого большого.
START_CODE = config("CLIENT_START_CODE", default=3520, cast=int)


# ---------- Логирование: терминал (journald на сервере) + файл logs/bot.log ----------

def setup_logging():
    LOG_DIR.mkdir(exist_ok=True)
    formatter = logging.Formatter('%(asctime)s %(levelname)-7s [%(name)s] %(message)s', '%Y-%m-%d %H:%M:%S')

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(LOG_DIR / 'bot.log', maxBytes=5 * 1024 * 1024, backupCount=5, encoding='utf-8')
    file_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(LOG_LEVEL)
    root.addHandler(console_handler)
    root.addHandler(file_handler)

    # telebot has its own stderr handler; send its records through ours instead to avoid duplicates
    telebot.logger.handlers.clear()
    telebot.logger.propagate = True
    telebot.logger.setLevel(logging.INFO)

    # requests/urllib3 are too noisy on DEBUG
    logging.getLogger('urllib3').setLevel(logging.WARNING)

    # Django settings.LOGGING gives "cargo" its own console handler; in the bot let it go through ours
    # (otherwise cargo.otp / cargo.whatsapp lines are printed twice and miss bot.log)
    logging.getLogger('cargo').handlers.clear()


setup_logging()
logger = logging.getLogger('el_cargo_bot')

bot = telebot.TeleBot(API_TOKEN)
admin_bot = telebot.TeleBot(ADMIN_BOT_API_TOKEN)


# Этот же файл редактируется из админки Django ("Пользователи бота"), поэтому ждём блокировку до 20 сек
conn = sqlite3.connect(BASE_DIR / 'users.db', check_same_thread=False, timeout=20)
cursor = conn.cursor()
cursor.execute('''
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER UNIQUE,
    name TEXT,
    phone TEXT,
    code TEXT,
    registration_date TEXT
)
''')
# Мягкий выход: строка остаётся, пользователь помечается вышедшим
if 'is_logged_out' not in [row[1] for row in cursor.execute('PRAGMA table_info(users)')]:
    cursor.execute('ALTER TABLE users ADD COLUMN is_logged_out INTEGER NOT NULL DEFAULT 0')
conn.commit()

user_data = {}

GENERIC_ERROR_TEXT = "❌ Произошла ошибка. Попробуйте ещё раз через /start или свяжитесь с нами: +996 705 901 547"
PHONE_EXAMPLE = "+996559708005"
PHONE_RE = re.compile(r'^\+\d{10,15}$')
RESEND_OTP_TEXT = 'Отправить код ещё раз'
CHANNEL_URL = "https://t.me/+A7gp4PF_FDUzODky"
# Адрес склада в Китае — отправляется после регистрации и после входа
ADDRESS_MESSAGE = (
    "杨小姐-(ваш код)\n"
    "18666559560\n"
    "广东省广州市白云区石井街潭村水牛路2号穗新创意园A栋103仓-入仓码RKG-ваш код(ваш номер)имя"
)


def user_tag(message):
    """Короткое описание пользователя для логов: id и @username."""
    user = message.from_user
    username = f"@{user.username}" if user and user.username else "без username"
    return f"user={message.chat.id} ({username})"


def safe_send(chat_id, text, **kwargs):
    """Отправить сообщение пользователю, не падая, если Telegram вернул ошибку."""
    try:
        return bot.send_message(chat_id, text, **kwargs)
    except Exception:
        logger.exception("Не удалось отправить сообщение user=%s", chat_id)


def notify_admin_error(text):
    """Сообщить администратору об ошибке через админ-бота."""
    try:
        admin_bot.send_message(ADMIN_BOT_CHAT_ID, f"⚠️ Ошибка в боте:\n{text}"[:4000])
    except Exception:
        logger.exception("Не удалось отправить ошибку администратору")


def create_client(user_id, client_data, chat_id):
    """
    Создать клиента в Django (ORM). Валидация та же, что у API: ClientSerializer.
    Возвращает (статус, текст ошибки): 'ok', 'phone_error' (ошибка по номеру — например, номер уже
    зарегистрирован; сообщение пользователю не отправлено) или 'error' (пользователь уже уведомлён).
    """
    logger.info("user=%s: создание клиента в Django, данные=%s", user_id, client_data)
    close_old_connections()
    serializer = ClientSerializer(data=client_data)
    try:
        if serializer.is_valid():
            client = serializer.save()
            logger.info("user=%s: клиент создан, id=%s", user_id, client.pk)
            safe_send(chat_id, "✅ Регистрация успешна!")
            return 'ok', None
    except DatabaseError as e:
        # в т.ч. IntegrityError, если тот же номер/код успели занять параллельно, и "database is locked"
        logger.exception("user=%s: ошибка БД Django при создании клиента", user_id)
        notify_admin_error(f"Ошибка БД Django при регистрации user={user_id}: {e!r}")
        safe_send(chat_id, "❌ Ошибка сервера. Попробуйте позже.")
        return 'error', None

    errors = serializer.errors
    logger.warning("user=%s: Django отклонил данные: %s",
                   user_id, {field: [str(m) for m in msgs] for field, msgs in errors.items()})

    if errors.get("wa_number"):
        return 'phone_error', str(errors["wa_number"][0])

    if errors.get("code"):
        # код успели занять — вызывающий код возьмёт следующий
        return 'code_taken', str(errors["code"][0])

    notify_admin_error(f"Неожиданная ошибка валидации при регистрации user={user_id}: {dict(errors)}")
    safe_send(chat_id, "❌ Ошибка регистрации.")
    return 'error', None


CODE_ATTEMPTS = 5


def next_client_code():
    """
    Следующий код клиента: на 1 больше максимального числового кода в Django и в users.db,
    но не меньше START_CODE + 1 (CLIENT_START_CODE в .env).
    (Раньше код считался как START_CODE + число строк в users.db и совпадал с уже существующими
    клиентами, которых добавили в админке.)
    """
    close_old_connections()
    django_max = (Client.objects.filter(code__regex=r'^[0-9]+$')
                  .annotate(code_int=Cast('code', IntegerField()))
                  .aggregate(m=Max('code_int'))['m']) or 0
    cursor.execute("SELECT MAX(CAST(code AS INTEGER)) FROM users WHERE code != '' AND code NOT GLOB '*[^0-9]*'")
    bot_max = cursor.fetchone()[0] or 0
    return str(max(START_CODE, django_max, bot_max) + 1)


def normalize_phone(phone):
    """Номер в формате E.164 (+996...) или None, если номер неверный."""
    number = parse_phone(phone)
    if number is None or not number.is_valid():
        return None
    return str(number)


def request_otp(phone, tag):
    """Отправить код в WhatsApp. Возвращает (статус, текст) — статусы как у HTTP: 200, 404, 429, 502..."""
    wa_number = normalize_phone(phone)
    if not wa_number:
        # клиента с неверным номером быть не может
        logger.info("%s: запрос кода для неверного номера %r", tag, phone)
        return 404, "Клиент с таким номером не найден."

    close_old_connections()
    try:
        send_otp(wa_number)
    except OTPError as e:
        logger.info("%s: код не отправлен (%s): %s", tag, e.status, e.message)
        if e.status >= 500:
            notify_admin_error(f"Не удалось отправить OTP в WhatsApp на {wa_number}: {e.message}")
        return e.status, e.message
    except DatabaseError as e:
        logger.exception("%s: ошибка БД Django при отправке кода", tag)
        notify_admin_error(f"Ошибка БД Django при отправке OTP: {e!r}")
        return 500, "Ошибка сервера. Попробуйте позже."
    logger.info("%s: код отправлен в WhatsApp на %s", tag, wa_number)
    return 200, "Код отправлен в WhatsApp."


def check_otp(phone, otp, tag):
    """Проверить код. Возвращает (статус, текст ошибки, данные клиента)."""
    wa_number = normalize_phone(phone)
    if not wa_number:
        return 404, "Клиент с таким номером не найден.", {}

    close_old_connections()
    try:
        client = verify_otp(wa_number, otp)
    except OTPError as e:
        logger.info("%s: код не принят (%s): %s", tag, e.status, e.message)
        return e.status, e.message, {}
    except DatabaseError as e:
        logger.exception("%s: ошибка БД Django при проверке кода", tag)
        notify_admin_error(f"Ошибка БД Django при проверке OTP: {e!r}")
        return 500, "Ошибка сервера. Попробуйте позже.", {}
    return 200, None, {'id': client.pk, 'name': client.name, 'code': client.code, 'wa_number': str(client.wa_number)}


@bot.message_handler(commands=['start'])
def send_welcome(message):
    logger.info("%s: /start", user_tag(message))
    try:
        user = get_user(message.chat.id)
        if not user:
            send_welcome_screen(message.chat.id)
        else:
            send_main_menu(message)
    except Exception:
        logger.exception("%s: ошибка в /start", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)


def send_welcome_screen(chat_id, text="👋 Добро пожаловать! Зарегистрируйтесь или войдите, если у вас уже есть код клиента."):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add('Регистрация', 'Войти')
    bot.send_message(chat_id, text, reply_markup=markup)


def send_main_menu(message):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add('Аккаунт', 'Запрещённые товары','Канал',)
    markup.add('Выйти')
    bot.send_message(message.chat.id, "Выберите нужный раздел:", reply_markup=markup)

def get_user(user_id):
    """Вошедший пользователь или None (вышедшие считаются незарегистрированными)."""
    cursor.execute('SELECT user_id, name, phone, code, registration_date FROM users '
                   'WHERE user_id = ? AND is_logged_out = 0', (user_id,))
    user = cursor.fetchone()
    if user:
        return {
            'user_id': user[0],
            'name': user[1],
            'phone': user[2],
            'code': user[3],
            'registration_date': user[4]
        }
    return None


def save_user(user_id, name, phone, code, registration_date):
    """Добавить пользователя или перезаписать строку вышедшего пользователя и отметить его вошедшим."""
    cursor.execute('''
        INSERT INTO users (user_id, name, phone, code, registration_date, is_logged_out) VALUES (?, ?, ?, ?, ?, 0)
        ON CONFLICT(user_id) DO UPDATE SET
            name = excluded.name, phone = excluded.phone, code = excluded.code,
            registration_date = excluded.registration_date, is_logged_out = 0
    ''', (user_id, name, phone, code, registration_date))
    conn.commit()

@bot.message_handler(func=lambda message: message.text == 'Регистрация')
def registration(message):
    logger.info("%s: начал регистрацию", user_tag(message))
    try:
        user = get_user(message.chat.id)
        if user:
            logger.info("%s: уже зарегистрирован (код %s)", user_tag(message), user['code'])
            bot.send_message(message.chat.id, "Вы уже зарегистрированы!")
            send_main_menu(message)
            return

        markup = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
        markup.add('Отмена')
        msg = bot.send_message(message.chat.id, "Введите ваше имя:", reply_markup=markup)
        bot.register_next_step_handler(msg, process_name_step)
    except Exception:
        logger.exception("%s: ошибка в начале регистрации", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)

def process_name_step(message):
    try:
        if not message.text:
            logger.info("%s: вместо имени прислал %s", user_tag(message), message.content_type)
            msg = bot.send_message(message.chat.id, "Пожалуйста, введите имя текстом:")
            bot.register_next_step_handler(msg, process_name_step)
            return
        if message.text.lower() == 'отмена':
            logger.info("%s: отменил регистрацию на этапе имени", user_tag(message))
            user_data.pop(message.chat.id, None)
            send_welcome_screen(message.chat.id, "Регистрация отменена.")
            return
        user_data[message.chat.id] = {'name': message.text.strip()}
        logger.info("%s: ввёл имя %r", user_tag(message), message.text.strip())
        msg = bot.send_message(message.chat.id, f"Введите ваш ватсап номер (пример: {PHONE_EXAMPLE}):")
        bot.register_next_step_handler(msg, process_phone_step)
    except Exception:
        logger.exception("%s: ошибка на этапе ввода имени", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)

def process_phone_step(message):
    try:
        if not message.text:
            logger.info("%s: вместо номера прислал %s", user_tag(message), message.content_type)
            msg = bot.send_message(message.chat.id, f"Пожалуйста, введите номер текстом (пример: {PHONE_EXAMPLE}):")
            bot.register_next_step_handler(msg, process_phone_step)
            return
        if message.text.lower() == 'отмена':
            logger.info("%s: отменил регистрацию на этапе номера", user_tag(message))
            user_data.pop(message.chat.id, None)
            send_welcome_screen(message.chat.id, "Регистрация отменена.")
            return

        phone = message.text.strip()
        if not PHONE_RE.match(phone):
            logger.info("%s: неверный формат номера %r", user_tag(message), phone)
            msg = bot.send_message(message.chat.id, f"Неверный формат номера. Введите снова (пример: {PHONE_EXAMPLE}):")
            bot.register_next_step_handler(msg, process_phone_step)
            return

        if message.chat.id not in user_data:
            # бот перезапускался между шагами — имя потерялось
            logger.warning("%s: нет данных регистрации (бот перезапускался?)", user_tag(message))
            bot.send_message(message.chat.id, "⚠ Данные регистрации потерялись. Нажмите «Регистрация» и начните заново.")
            return

        user_data[message.chat.id]['phone'] = phone
        logger.info("%s: ввёл номер %s", user_tag(message), phone)
        complete_registration(message)
    except Exception:
        logger.exception("%s: ошибка на этапе ввода телефона", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)


def complete_registration(message):
    user_id = message.chat.id
    try:
        if user_id not in user_data:
            logger.warning("%s: нет данных регистрации при завершении", user_tag(message))
            bot.send_message(user_id, "⚠ Ошибка: ваши данные не найдены. Попробуйте зарегистрироваться снова.")
            return

        name = user_data[user_id].get('name', 'Не указано')
        phone = user_data[user_id].get('phone', 'Не указан')

        existing_user = get_user(user_id)
        if existing_user:
            logger.info("%s: уже зарегистрирован (код %s)", user_tag(message), existing_user['code'])
            bot.send_message(user_id, "✅ Вы уже зарегистрированы!")
            send_main_menu(message)
            return

        registration_date = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        user_data[user_id]['registration_date'] = registration_date

        # если код успели занять параллельно (другая регистрация, админка) — берём следующий
        for _ in range(CODE_ATTEMPTS):
            user_code = next_client_code()
            user_data[user_id]['code'] = user_code
            logger.info("%s: сгенерирован код %s", user_tag(message), user_code)
            status, phone_error = create_client(user_id, {"name": name, "code": user_code, "wa_number": phone}, user_id)
            if status != 'code_taken':
                break
            logger.warning("%s: код %s уже занят (%s), пробуем следующий", user_tag(message), user_code, phone_error)
        else:
            notify_admin_error(f"Не удалось выдать свободный код клиента за {CODE_ATTEMPTS} попыток, "
                               f"user={user_id}, последний код {user_code}")
            safe_send(user_id, "❌ Не удалось выдать код клиента. Мы уже разбираемся, попробуйте позже.")
            return

        if status == 'phone_error':
            # Скорее всего номер уже зарегистрирован — предлагаем войти по коду из WhatsApp.
            # Если клиента с таким номером нет, значит ошибка в самом номере — показываем её.
            logger.info("%s: Django отклонил номер (%s), пробуем вход по OTP", user_tag(message), phone_error)
            user_data.pop(user_id, None)
            if not start_login(message, phone, intro="ℹ️ Пользователь с таким номером уже зарегистрирован."):
                safe_send(user_id, f"❌ {phone_error}")
                send_welcome_screen(user_id, "Проверьте номер и попробуйте снова.")
            return

        if status != 'ok':
            logger.warning("%s: регистрация не завершена — Django отклонил данные или ошибка БД", user_tag(message))
            return

        save_user(user_id, name, phone, user_code, registration_date)
        logger.info("%s: сохранён в users.db", user_tag(message))

        send_admin_notification(user_data[user_id])

        # HTML instead of Markdown: names with "_" or "*" broke Markdown parsing
        bot.send_message(user_id, f"✅ <b>Регистрация завершена!</b>\n\n"
                                f"📌 <b>Ваши данные:</b>\n"
                                f"🔹 <b>Имя:</b> {html.escape(name)}\n"
                                f"📞 <b>Телефон:</b> {html.escape(phone)}\n"
                                f"🆔 <b>Уникальный код:</b> {user_code}\n"
                                f"📅 <b>Дата регистрации:</b> {registration_date}",
                        parse_mode="HTML")

        bot.send_message(user_id, ADDRESS_MESSAGE)

        # Отправка видео-инструкций
        video_names = ['pinduoduo.mp4', '1688.mp4', 'taobao.mp4']
        for video_name in video_names:
            try:
                with open(MEDIA_DIR / video_name, 'rb') as video:
                    bot.send_video(user_id, video)
            except FileNotFoundError:
                logger.error("Видео не найдено: %s", MEDIA_DIR / video_name)
                notify_admin_error(f"Видео не найдено на сервере: {video_name}")
                safe_send(user_id, f"⚠ Видео {video_name} временно недоступно.")
            except ApiTelegramException as e:
                logger.error("%s: Telegram не принял видео %s: %s", user_tag(message), video_name, e)
                safe_send(user_id, f"⚠ Видео {video_name} временно недоступно.")

        bot.send_message(user_id, "🎉 Теперь вы можете пользоваться нашим сервисом!")
        send_main_menu(message)
        user_data.pop(user_id, None)
        logger.info("%s: регистрация завершена, код %s", user_tag(message), user_code)

    except sqlite3.Error:
        logger.exception("%s: ошибка БД при регистрации", user_tag(message))
        notify_admin_error(f"Ошибка БД users.db при регистрации user={user_id}. Смотрите логи.")
        safe_send(user_id, "❌ Ошибка базы данных. Попробуйте позже.")
    except Exception as e:
        logger.exception("%s: неизвестная ошибка при регистрации", user_tag(message))
        notify_admin_error(f"Неизвестная ошибка при регистрации user={user_id}: {e!r}")
        safe_send(user_id, GENERIC_ERROR_TEXT)

def send_admin_notification(user_data):
    try:
        admin_message = (
            f"🚀 Новый пользователь зарегистрирован:\n"
            f"👤 Имя: {user_data.get('name', 'Не указано')}\n"
            f"📞 Телефон: {user_data.get('phone', 'Не указан')}\n"
            f"🔑 Код: {user_data.get('code', 'Не указан')}\n"
            f"📅 Дата регистрации: {user_data.get('registration_date', 'Не указана')}"
        )
        admin_bot.send_message(ADMIN_BOT_CHAT_ID, admin_message)
        logger.info("Уведомление администратору отправлено (код %s)", user_data.get('code'))
    except Exception:
        logger.exception("Ошибка отправки уведомления админу (ADMIN_BOT_CHAT_ID=%s)", ADMIN_BOT_CHAT_ID)


# ---------- Вход по коду из WhatsApp (OTP) ----------

@bot.message_handler(func=lambda message: message.text == 'Войти')
def login(message):
    logger.info("%s: начал вход", user_tag(message))
    try:
        user = get_user(message.chat.id)
        if user:
            bot.send_message(message.chat.id, "Вы уже вошли в аккаунт.")
            send_main_menu(message)
            return

        markup = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
        markup.add('Отмена')
        msg = bot.send_message(message.chat.id, f"Введите ваш ватсап номер, на который зарегистрирован аккаунт (пример: {PHONE_EXAMPLE}):",
                               reply_markup=markup)
        bot.register_next_step_handler(msg, process_login_phone_step)
    except Exception:
        logger.exception("%s: ошибка в начале входа", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)


def process_login_phone_step(message):
    try:
        if not message.text:
            msg = bot.send_message(message.chat.id, f"Пожалуйста, введите номер текстом (пример: {PHONE_EXAMPLE}):")
            bot.register_next_step_handler(msg, process_login_phone_step)
            return
        if message.text.lower() == 'отмена':
            logger.info("%s: отменил вход на этапе номера", user_tag(message))
            send_welcome_screen(message.chat.id, "Вход отменён.")
            return

        phone = message.text.strip()
        if not PHONE_RE.match(phone):
            logger.info("%s: неверный формат номера при входе %r", user_tag(message), phone)
            msg = bot.send_message(message.chat.id, f"Неверный формат номера. Введите снова (пример: {PHONE_EXAMPLE}):")
            bot.register_next_step_handler(msg, process_login_phone_step)
            return

        if not start_login(message, phone):
            send_welcome_screen(message.chat.id, "❌ Клиент с таким номером не найден. Проверьте номер или зарегистрируйтесь.")
    except Exception:
        logger.exception("%s: ошибка на этапе ввода номера при входе", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)


def otp_markup():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add(RESEND_OTP_TEXT, 'Отмена')
    return markup


def start_login(message, phone, intro=None):
    """
    Отправить OTP в WhatsApp и перейти к вводу кода.
    Возвращает False, если клиента с таким номером нет (сообщение об этом показывает вызывающий код).
    """
    chat_id = message.chat.id
    tag = user_tag(message)
    status, detail = request_otp(phone, tag)

    if status == 404:
        return False

    if status not in (200, 429):
        # 429 = код уже отправлен недавно: старый код ещё действует, поэтому всё равно ждём ввода
        safe_send(chat_id, f"❌ {detail}")
        send_welcome_screen(chat_id, "Попробуйте войти позже.")
        return True

    user_data[chat_id] = {'login_phone': phone}
    lines = [intro] if intro else []
    if status == 200:
        lines.append(f"🔐 Мы отправили код подтверждения в WhatsApp на номер {phone}.")
    else:
        lines.append(f"⏳ {detail}")
    lines.append("Введите код из сообщения:")
    msg = bot.send_message(chat_id, "\n".join(lines), reply_markup=otp_markup())
    bot.register_next_step_handler(msg, process_otp_step)
    return True


def process_otp_step(message):
    chat_id = message.chat.id
    tag = user_tag(message)
    try:
        phone = user_data.get(chat_id, {}).get('login_phone')
        if not phone:
            logger.warning("%s: нет номера для входа (бот перезапускался?)", tag)
            send_welcome_screen(chat_id, "⚠ Данные входа потерялись. Нажмите «Войти» и начните заново.")
            return

        text = (message.text or '').strip()
        if text.lower() == 'отмена':
            logger.info("%s: отменил вход на этапе кода", tag)
            user_data.pop(chat_id, None)
            send_welcome_screen(chat_id, "Вход отменён.")
            return

        if text == RESEND_OTP_TEXT:
            logger.info("%s: запросил код повторно", tag)
            status, detail = request_otp(phone, tag)
            reply = f"🔐 Новый код отправлен в WhatsApp на номер {phone}. Введите его:" if status == 200 else f"⚠ {detail}"
            msg = bot.send_message(chat_id, reply, reply_markup=otp_markup())
            bot.register_next_step_handler(msg, process_otp_step)
            return

        if not text.isdigit():
            msg = bot.send_message(chat_id, "Код должен состоять только из цифр. Введите код из WhatsApp:", reply_markup=otp_markup())
            bot.register_next_step_handler(msg, process_otp_step)
            return

        status, detail, client = check_otp(phone, text, tag)

        if status != 200:
            if status == 404:
                user_data.pop(chat_id, None)
                send_welcome_screen(chat_id, f"❌ {detail}")
                return
            # неверный/истёкший код или слишком много попыток — можно ввести снова или запросить новый
            msg = bot.send_message(chat_id, f"❌ {detail}", reply_markup=otp_markup())
            bot.register_next_step_handler(msg, process_otp_step)
            return

        name = client.get('name') or 'Не указано'
        code = client.get('code') or 'Не указан'
        # тот же аккаунт входит снова — сохраняем исходную дату регистрации
        cursor.execute('SELECT registration_date FROM users WHERE user_id = ? AND code = ?', (chat_id, code))
        row = cursor.fetchone()
        registration_date = row[0] if row else datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        save_user(chat_id, name, phone, code, registration_date)
        user_data.pop(chat_id, None)
        logger.info("%s: вошёл по OTP, клиент id=%s код %s", tag, client.get('id'), code)

        bot.send_message(chat_id, f"✅ <b>Вы вошли в аккаунт!</b>\n\n"
                                  f"🔹 <b>Имя:</b> {html.escape(name)}\n"
                                  f"📞 <b>Телефон:</b> {html.escape(phone)}\n"
                                  f"🆔 <b>Ваш код:</b> {html.escape(code)}",
                         parse_mode="HTML")
        bot.send_message(chat_id, ADDRESS_MESSAGE)
        send_main_menu(message)
    except sqlite3.Error:
        logger.exception("%s: ошибка БД при входе", tag)
        notify_admin_error(f"Ошибка БД users.db при входе user={chat_id}. Смотрите логи.")
        safe_send(chat_id, "❌ Ошибка базы данных. Попробуйте позже.")
    except Exception as e:
        logger.exception("%s: ошибка на этапе ввода кода", tag)
        notify_admin_error(f"Ошибка при входе по OTP user={chat_id}: {e!r}")
        safe_send(chat_id, GENERIC_ERROR_TEXT)


# ---------- Выход (мягкий: строка в users.db остаётся) ----------

@bot.message_handler(func=lambda message: message.text == 'Выйти')
def logout(message):
    logger.info("%s: нажал «Выйти»", user_tag(message))
    try:
        if not get_user(message.chat.id):
            send_welcome_screen(message.chat.id, "Вы не вошли в аккаунт.")
            return
        markup = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
        markup.add('Да, выйти', 'Отмена')
        msg = bot.send_message(message.chat.id, "Вы уверены, что хотите выйти из аккаунта?\n"
                                                "Чтобы войти снова, понадобится код из WhatsApp.", reply_markup=markup)
        bot.register_next_step_handler(msg, process_logout_confirm)
    except Exception:
        logger.exception("%s: ошибка при выходе", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)


def process_logout_confirm(message):
    try:
        if message.text != 'Да, выйти':
            logger.info("%s: отменил выход", user_tag(message))
            send_main_menu(message)
            return
        cursor.execute('UPDATE users SET is_logged_out = 1 WHERE user_id = ?', (message.chat.id,))
        conn.commit()
        user_data.pop(message.chat.id, None)
        logger.info("%s: вышел из аккаунта", user_tag(message))
        send_welcome_screen(message.chat.id, "👋 Вы вышли из аккаунта.")
    except Exception:
        logger.exception("%s: ошибка при подтверждении выхода", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)


@bot.message_handler(func=lambda message: message.text == 'Аккаунт')
def account_info(message):
    logger.info("%s: открыл «Аккаунт»", user_tag(message))
    try:
        user = get_user(message.chat.id)
        if user:
            bot.send_message(
                message.chat.id,
                f"Ваш аккаунт:\n"
                f"Имя: {user['name']}\n"
                f"Телефон: {user['phone']}\n"
                f"Код: {user['code']}\n"
                f"Дата регистрации: {user['registration_date']}"
            )
        else:
            send_welcome_screen(message.chat.id, "Вы не вошли в аккаунт. Зарегистрируйтесь или войдите.")
    except Exception:
        logger.exception("%s: ошибка при получении информации об аккаунте", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)



@bot.message_handler(func=lambda message: message.text == 'Канал')
def send_channel_links(message):
    logger.info("%s: открыл «Канал»", user_tag(message))
    try:
        bot.send_message(
            message.chat.id,
            "Ссылки на наши каналы:\n"
            f"📢 Telegram: {CHANNEL_URL}\n"
            "📞 Для связи: +996 705 901 547"
        )
    except Exception:
        logger.exception("%s: ошибка при отправке ссылок на каналы", user_tag(message))


@bot.message_handler(func=lambda message: message.text == 'Запрещённые товары')
def send_prohibited_items(message):
    logger.info("%s: открыл «Запрещённые товары»", user_tag(message))
    try:
        image_names = [f"{i}.png" for i in range(1, 11)]
        for image_name in image_names:
            try:
                with open(MEDIA_DIR / image_name, 'rb') as image:
                    bot.send_photo(message.chat.id, image)
            except FileNotFoundError:
                logger.error("Картинка не найдена: %s", MEDIA_DIR / image_name)
                safe_send(message.chat.id, f"Картинка {image_name} временно недоступна.")
    except Exception:
        logger.exception("%s: ошибка при отправке запрещённых товаров", user_tag(message))
        safe_send(message.chat.id, GENERIC_ERROR_TEXT)


# Должен быть последним: ловит всё, что не подошло под обработчики выше
@bot.message_handler(func=lambda message: True, content_types=['text', 'photo', 'sticker', 'video', 'document', 'voice', 'contact'])
def unknown_message(message):
    logger.info("%s: неизвестное сообщение (%s): %r", user_tag(message), message.content_type, message.text)
    try:
        if get_user(message.chat.id):
            send_main_menu(message)
        else:
            send_welcome_screen(message.chat.id, "Чтобы начать, зарегистрируйтесь или войдите.")
    except Exception:
        logger.exception("%s: ошибка при ответе на неизвестное сообщение", user_tag(message))


if __name__ == '__main__':
    logger.info("Бот запускается. Django БД: %s, media: %s, лог-файл: %s",
                settings.DATABASES['default']['NAME'], MEDIA_DIR, LOG_DIR / 'bot.log')
    try:
        bot.infinity_polling(logger_level=logging.INFO)
    except Exception:
        logger.exception("Критическая ошибка бота")
        notify_admin_error("Бот остановился из-за критической ошибки. Смотрите логи.")
