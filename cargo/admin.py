from django.contrib import admin
from django.contrib import messages

from cargo.models import Load, Client, ClientBatchImport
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
