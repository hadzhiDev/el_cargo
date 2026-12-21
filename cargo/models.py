from django.db import models

from phonenumber_field.modelfields import PhoneNumberField


class ClientBatchImport(models.Model):
    class Meta:
        verbose_name = 'Импорт клиентских партий'
        verbose_name_plural = 'Импорт клиентских партий'

    clients_text = models.TextField(verbose_name="Список клиентов")

    def save(self, *args, **kwargs):
        lines = self.clients_text.strip().split("\n")
        created_count = 0
        existing_count = 0

        for line in lines:
            parts = line.strip().split("+", 1)
            if len(parts) == 2:
                code = parts[0].strip()
                wa_number = "+" + parts[1].replace(" ", "").strip()

                client, created = Client.objects.get_or_create(wa_number=wa_number)
                if created:
                    created_count += 1
                else:
                    existing_count += 1

        super().save(*args, **kwargs)

        print(f"✅ {created_count} clients added, 🔄 {existing_count} already existed.")  # Log in console


class Load(models.Model):
    class Meta:
        verbose_name = 'Груз'
        verbose_name_plural = 'Грузы'

    code = models.TextField(max_length=1000, verbose_name='штрих-код', null=True, blank=True)
    date = models.DateField(verbose_name='дата')
    # kilo = models.DecimalField(max_digits=10, decimal_places=2, verbose_name='кг', null=True, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, verbose_name='цена', null=True, blank=True)
    client = models.ForeignKey('Client', on_delete=models.SET_NULL, null=True, blank=True, verbose_name='клиент', related_name='loads')
    sent_to_client = models.BooleanField(default=False, verbose_name='отправлено клиенту')

    def __str__(self):
        return f'{self.code} - {self.date}'


class Client(models.Model):
    class Meta:
        verbose_name = 'Клиент'
        verbose_name_plural = 'Клиенты'

    name = models.CharField(max_length=300, null=True, blank=True)
    code = models.CharField(max_length=200, verbose_name='код', unique=True, blank=True, null=True)
    wa_number = PhoneNumberField(max_length=100, unique=True, verbose_name='номер WhatsApp', blank=True, null=True)

    def __str__(self):
        return f'{self.code} - {self.wa_number} - {self.name}'
    
    @property
    def whatsapp_chat_id(self):
        """Convert WhatsApp number to GreenAPI Chat ID format."""
        if self.wa_number:
            phone_str = str(self.wa_number).replace('+', '').replace(' ', '')
            return f"{phone_str}@c.us"
        return None


class BotUser(models.Model):
    """
    Telegram user from the bot's own database (bot/users.db, table "users").
    Unmanaged: the bot creates and owns the table, Django only reads/edits rows (see core/db_routers.py).
    """

    class Meta:
        managed = False
        db_table = 'users'
        verbose_name = 'Пользователь бота'
        verbose_name_plural = 'Пользователи бота'
        ordering = ['-id']

    id = models.AutoField(primary_key=True)
    user_id = models.BigIntegerField(unique=True, verbose_name='Telegram ID')
    name = models.TextField(null=True, blank=True, verbose_name='имя')
    phone = models.TextField(null=True, blank=True, verbose_name='телефон')
    code = models.TextField(null=True, blank=True, verbose_name='код')
    # stored by the bot as text "YYYY-MM-DD HH:MM:SS" in local time
    registration_date = models.TextField(null=True, blank=True, verbose_name='дата регистрации')
    is_logged_out = models.BooleanField(default=False, verbose_name='вышел из аккаунта')

    def __str__(self):
        return f'{self.code} - {self.name} ({self.user_id})'


class PhoneOTP(models.Model):
    """One-time code sent to WhatsApp to log in to the Telegram bot. Only a hash of the code is stored."""

    class Meta:
        verbose_name = 'OTP-код'
        verbose_name_plural = 'OTP-коды'
        ordering = ['-created_at']

    wa_number = models.CharField(max_length=32, db_index=True, verbose_name='номер WhatsApp')
    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='создан')
    attempts = models.PositiveSmallIntegerField(default=0, verbose_name='попыток')
    is_used = models.BooleanField(default=False, verbose_name='использован')

    def __str__(self):
        return f'{self.wa_number} - {self.created_at:%Y-%m-%d %H:%M}'
