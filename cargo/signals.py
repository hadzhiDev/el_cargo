from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Load
from .whatsapp import send_load_to_client


@receiver(post_save, sender=Load)
def send_whatsapp_on_load_save(sender, instance, created, **kwargs):
    """
    Send WhatsApp message when Load is saved and has a client.
    """

    if instance.sent_to_client:
        return

    send_load_to_client(instance)
