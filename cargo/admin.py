from django.contrib import admin
from django.contrib import messages
from django.urls import reverse
from django.utils.html import format_html

from cargo.models import Load, Client, ClientBatchImport, BotUser
from cargo.filters import DateFilter
from cargo.whatsapp import send_load_to_client

@admin.register(Load)
class LoadAdmin(admin.ModelAdmin):
    list_display = ('code', 'date', 'client', 'sent_to_client')
    list_filter = (DateFilter,) 
    search_fields = ('code', 'date', 'client__code', 'client__wa_number',)
    actions = ['send_to_whatsapp']
    readonly_fields = ('sent_to_client',)
    autocomplete_fields = ['client']

    def save_model(self, request, obj, form, change):
        if not change and obj.code:
            lines = [line.strip() for line in obj.code.splitlines() if line.strip()]
            obj.code = "\n".join(f"{i + 1}) {line}" for i, line in enumerate(lines))

        super().save_model(request, obj, form, change)

        if obj.sent_to_client:
            self.message_user(
                request,
                "✅ Груз успешно отправлен клиенту в WhatsApp",
                messages.SUCCESS
            )

        elif not obj.client:
            self.message_user(
                request,
                "⚠️ Клиент не выбран. Сообщение не отправлено.",
                messages.WARNING
            )

        elif not obj.client.wa_number:
            self.message_user(
                request,
                "⚠️ У клиента нет номера WhatsApp.",
                messages.WARNING
            )

        else:
            self.message_user(
                request,
                "ℹ️ Сообщение не отправлено.",
                messages.INFO
            )

    @admin.action(description="📩 Отправить выбранные грузы в WhatsApp")
    def send_to_whatsapp(self, request, queryset):
        successful_count = 0
        failed_count = 0

        for load in queryset.select_related('client'):
            if send_load_to_client(load):
                successful_count += 1
            else:
                failed_count += 1

        self.message_user(
            request,
            f"✅ Успешно отправлено: {successful_count}. ❌ Ошибки: {failed_count}",
            messages.SUCCESS if successful_count else messages.ERROR
        )


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ('code', 'wa_number', 'name')
    # list_filter = ('code', 'wa_number', 'name')
    search_fields = ('code', 'wa_number', 'name')


@admin.register(ClientBatchImport)
class ClientBatchImportAdmin(admin.ModelAdmin):
    list_display = ("id",)

    def save_model(self, request, obj, form, change):
        obj.save()  # Calls the overridden `save()` method in the model
        self.message_user(request, "✅ Клиенты успешно загружены!")


@admin.register(BotUser)
class BotUserAdmin(admin.ModelAdmin):
    """Users from the Telegram bot's own database (bot/users.db)."""

    list_display = ('code', 'name', 'phone', 'user_id', 'registration_date', 'is_logged_out', 'django_client')
    list_display_links = ('code', 'name')
    list_filter = ('is_logged_out',)
    search_fields = ('code', 'name', 'phone', 'user_id')
    list_per_page = 50
    fields = ('user_id', 'name', 'phone', 'code', 'registration_date', 'is_logged_out', 'django_client')
    readonly_fields = ('user_id', 'registration_date', 'django_client')
    actions = ['log_out_users', 'log_in_users']

    def has_add_permission(self, request):
        # rows are created by the bot when someone registers or logs in
        return False

    @admin.display(description='клиент в Django')
    def django_client(self, obj):
        client = Client.objects.filter(code=obj.code).first() if obj.code else None
        if client is None:
            return format_html('<span style="color:#ba2121">⚠ не найден по коду</span>')
        url = reverse('admin:cargo_client_change', args=[client.pk])
        note = '' if str(client.wa_number) == obj.phone else ' (другой номер!)'
        return format_html('<a href="{}">{} - {}</a>{}', url, client.code, client.wa_number, note)

    @admin.action(description="🚪 Выйти из аккаунта (пользователь войдёт снова через код из WhatsApp)")
    def log_out_users(self, request, queryset):
        updated = queryset.update(is_logged_out=True)
        self.message_user(request, f"Вышли из аккаунта: {updated}", messages.SUCCESS)

    @admin.action(description="🔑 Вернуть вход в аккаунт")
    def log_in_users(self, request, queryset):
        updated = queryset.update(is_logged_out=False)
        self.message_user(request, f"Вход возвращён: {updated}", messages.SUCCESS)
