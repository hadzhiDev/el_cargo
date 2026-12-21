from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from cargo.models import Client
from cargo.otp import OTPError, send_otp, verify_otp
from cargo.serializers import ClientSerializer, OTPSendSerializer, OTPVerifySerializer


class ClientModelViewSet(ModelViewSet):
    serializer_class = ClientSerializer
    queryset = Client.objects.all()


class OTPSendView(APIView):
    """POST {"wa_number": "+996..."} — send a login code to the client's WhatsApp."""

    def post(self, request):
        serializer = OTPSendSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            send_otp(str(serializer.validated_data['wa_number']))
        except OTPError as e:
            return Response({'detail': e.message}, status=e.status)
        return Response({'detail': 'Код отправлен в WhatsApp.'})


class OTPVerifyView(APIView):
    """POST {"wa_number": "+996...", "otp": "123456"} — returns the client if the code is correct."""

    def post(self, request):
        serializer = OTPVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            client = verify_otp(str(serializer.validated_data['wa_number']), serializer.validated_data['otp'])
        except OTPError as e:
            return Response({'detail': e.message}, status=e.status)
        return Response(ClientSerializer(client).data)
