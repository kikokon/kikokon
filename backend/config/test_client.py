from secrets import token_urlsafe

from django.test import Client, override_settings
from ninja.testing import TestClient


class ApiReader(Client):
    """Lesetests mit einem echten, nur für den einzelnen Aufruf gültigen API-Token."""

    def get(self, path, *args, role="DEVELOPER", username="reader-test", **kwargs):
        if "HTTP_AUTHORIZATION" in kwargs or "Authorization" in (kwargs.get("headers") or {}):
            return super().get(path, *args, **kwargs)
        token = token_urlsafe()
        with override_settings(KIKOKON_API_TOKEN=token, KIKOKON_API_TOKEN_ROLE=role, KIKOKON_API_TOKEN_USER=username):
            return super().get(path, *args, HTTP_AUTHORIZATION=f"Bearer {token}", **kwargs)


class JsonTestClient(TestClient):
    """Ninjas direkter TestClient setzt bei json= keinen Content-Type."""

    @classmethod
    def as_user(cls, api, username="dev-test", *, admin=False):
        client = cls(api)
        client.identity = {"KIKOKON_API_TOKEN_USER": username, "KIKOKON_API_TOKEN_ROLE": "ADMIN" if admin else "DEVELOPER"}
        return client

    def request(self, method, path, *args, **kwargs):
        kwargs.setdefault("content_type", "application/json")
        if hasattr(self, "identity"):
            token = token_urlsafe()
            headers = dict(kwargs.pop("headers", {}), Authorization=f"Bearer {token}")
            with override_settings(KIKOKON_API_TOKEN=token, **self.identity):
                return super().request(method, path, *args, headers=headers, **kwargs)
        return super().request(method, path, *args, **kwargs)
