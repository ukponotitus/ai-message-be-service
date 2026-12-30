from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Business, BusinessMember, ChannelConnection, Message


def meta(ok=True):
    res = mock.Mock(ok=ok, status_code=200 if ok else 400, text="")
    res.raise_for_status.side_effect = None if ok else requests.HTTPError("refused")
    return res


def incoming(phone_id, text="How much is it?"):
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "1", "phone_number_id": phone_id},
        "contacts": [{"profile": {"name": "Ada"}, "wa_id": "2348000000000"}],
        "messages": [{"from": "2348000000000", "id": "m", "timestamp": "1", "type": "text", "text": {"body": text}}],
    }}]}]}


class WhatsAppTests(TestCase):
    def setUp(self):
        self.api = self.login("a")
        res = self.api.post("/business/", {"name": "Shop", "channels": []}, format="json")
        self.business = Business.objects.get(id=res.data["id"])

    def login(self, name):
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create(username=name, email=f"{name}@example.com"))
        return api

    def connect(self, api=None, **data):
        return (api or self.api).post("/channels/", {"channel": "whatsapp", "phone_number_id": "111", "access_token": "tok", **data}, format="json")

    def receive(self, ok=True):
        groq = mock.Mock()
        groq.return_value.chat.completions.create.return_value.choices = [mock.Mock(message=mock.Mock(content="It is 5,000 naira"))]
        with mock.patch("automation.services.Groq", groq), mock.patch("automation.services.requests.post", return_value=meta(ok)) as post:
            return APIClient().post("/webhook/", incoming("111"), format="json"), post

    def test_connect_from_dashboard_then_reply_from_own_number(self):
        self.assertEqual(self.connect().status_code, 201)
        res, post = self.receive()
        self.assertEqual(res.data["status"], "received")
        self.assertIn("/111/messages", post.call_args.args[0])
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer tok")
        overview = self.api.get("/analytics/overview/").data
        self.assertEqual((overview["total_conversations"], overview["total_contacts"], overview["ai_reply_rate"]), (1, 1, 100.0))
        self.assertEqual(self.api.get("/analytics/channels/").data[0]["message_count"], 2)

    def test_connect_during_setup(self):
        res = self.login("b").post("/business/", {"name": "B", "channels": ["whatsapp"], "whatsapp_phone_number_id": "222", "whatsapp_access_token": "t2"}, format="json")
        channel = ChannelConnection.objects.get(business_id=res.data["id"])
        self.assertEqual((channel.phone_number_id, channel.access_token), ("222", "t2"))

    def test_refused_message_is_marked_failed(self):
        self.connect()
        res, _ = self.receive(ok=False)
        self.assertEqual((res.status_code, res.data["status"]), (200, "send_failed"))
        self.assertEqual(Message.objects.get(role="assistant").status, "failed")

    def test_disconnect_and_reconnect(self):
        channel_id = self.connect().data["id"]
        self.api.delete(f"/channels/{channel_id}/")
        self.assertEqual(self.receive()[0].data["status"], "business not found")
        self.assertEqual(self.connect().status_code, 201)
        self.assertEqual(self.receive()[0].data["status"], "received")

    def test_connect_refusals(self):
        self.assertEqual(self.connect(access_token="").status_code, 400)
        self.assertEqual(self.connect(channel="instagram").status_code, 400)
        self.connect()
        other = self.login("b")
        other.post("/business/", {"name": "B"}, format="json")
        self.assertEqual(self.connect(other).status_code, 400)

    def test_settings_page(self):
        path = f"/business/{self.business.id}/"
        self.assertEqual(self.api.patch(path, {"name": "Shop", "whatsapp_phone_number_id": ""}, format="json").status_code, 200)
        other = self.login("b")
        b = other.post("/business/", {"name": "B"}, format="json").data["id"]
        self.assertEqual(other.patch(f"/business/{b}/", {"whatsapp_phone_number_id": ""}, format="json").status_code, 200)
        self.assertEqual(other.patch(path, {"name": "Taken"}, format="json").status_code, 403)
        self.assertEqual(other.get(path).status_code, 403)
        self.api.patch(path, {"whatsapp_phone_number_id": "111", "whatsapp_access_token": "tok"}, format="json")
        self.assertEqual(self.receive()[0].data["status"], "received")
