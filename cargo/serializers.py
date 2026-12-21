from rest_framework import serializers

from phonenumber_field.serializerfields import PhoneNumberField

from cargo.models import Client


class ClientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Client
        fields = '__all__'


class OTPSendSerializer(serializers.Serializer):
    wa_number = PhoneNumberField()


class OTPVerifySerializer(serializers.Serializer):
    wa_number = PhoneNumberField()
    otp = serializers.RegexField(r'^\d{4,8}$', error_messages={'invalid': 'Код должен состоять из цифр.'})
