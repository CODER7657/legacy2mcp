"""Offline tests for SOAP mutual TLS and WS-Security UsernameToken settings."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from lxml import etree
from pydantic import ValidationError
from requests import Response
from requests.auth import HTTPBasicAuth
from zeep.transports import Transport as ZeepTransport

from legacy2mcp.adapters import soap_adapter
from legacy2mcp.adapters.soap_adapter import OAuth2BearerAuth, SoapAdapter
from legacy2mcp.config import SoapAdapterSettings, SoapTlsSettings, SoapUsernameTokenSettings
from tests.mock_soap_service import WSDL

SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"


def _files(tmp_path):
    cert = tmp_path / "client.crt"
    key = tmp_path / "client.key"
    ca = tmp_path / "ca.pem"
    cert.write_text("test certificate", encoding="utf-8")
    key.write_text("test unencrypted key", encoding="utf-8")
    ca.write_text("test CA bundle", encoding="utf-8")
    return cert, key, ca


def _set_tls_env(monkeypatch, cert, key, ca=None):
    monkeypatch.setenv("SOAP_CLIENT_CERT", str(cert))
    monkeypatch.setenv("SOAP_CLIENT_KEY", str(key))
    if ca is not None:
        monkeypatch.setenv("SOAP_CA_BUNDLE", str(ca))


def _capture_zeep_client(monkeypatch):
    captured = {}

    class FakeTransport:
        def __init__(self, session, timeout):
            self.session = session
            self.timeout = timeout
            captured["transport"] = self

        def load(self, url):
            raise AssertionError("the fake client loads nothing")

    def fake_client(wsdl_url, *, transport, wsse):
        captured.update(wsdl_url=wsdl_url, transport=transport, wsse=wsse)
        return SimpleNamespace(wsdl_url=wsdl_url, transport=transport, wsse=wsse)

    monkeypatch.setattr(soap_adapter, "Transport", FakeTransport)
    monkeypatch.setattr(soap_adapter.zeep, "Client", fake_client)
    return captured


def _envelope():
    return etree.fromstring(
        f"""<soap:Envelope xmlns:soap="{SOAP_ENV}">
          <soap:Header/>
          <soap:Body><Ping/></soap:Body>
        </soap:Envelope>""".encode()
    )


def test_tls_paths_are_resolved_from_environment(tmp_path, monkeypatch):
    cert, key, ca = _files(tmp_path)
    _set_tls_env(monkeypatch, cert, key, ca)
    settings = SoapTlsSettings(
        client_cert_env="SOAP_CLIENT_CERT",
        client_key_env="SOAP_CLIENT_KEY",
        ca_bundle_env="SOAP_CA_BUNDLE",
    )

    assert settings.resolve() == ((str(cert), str(key)), str(ca))


def test_tls_uses_the_system_ca_store_by_default(tmp_path, monkeypatch):
    cert, key, _ = _files(tmp_path)
    _set_tls_env(monkeypatch, cert, key)
    settings = SoapTlsSettings(
        client_cert_env="SOAP_CLIENT_CERT",
        client_key_env="SOAP_CLIENT_KEY",
    )

    assert settings.resolve() == ((str(cert), str(key)), True)


def test_tls_errors_name_environment_variables_not_secret_paths(tmp_path, monkeypatch):
    cert, key, _ = _files(tmp_path)
    monkeypatch.setenv("SOAP_CLIENT_CERT", str(cert))
    monkeypatch.delenv("SOAP_CLIENT_KEY", raising=False)
    settings = SoapTlsSettings(
        client_cert_env="SOAP_CLIENT_CERT",
        client_key_env="SOAP_CLIENT_KEY",
    )
    with pytest.raises(ValueError, match="SOAP_CLIENT_KEY") as error:
        settings.resolve()
    assert str(key) not in str(error.value)

    missing = tmp_path / "secret-location" / "client.key"
    monkeypatch.setenv("SOAP_CLIENT_KEY", str(missing))
    with pytest.raises(ValueError, match="SOAP_CLIENT_KEY") as error:
        settings.resolve()
    assert str(missing) not in str(error.value)


def test_unknown_tls_and_wsse_keys_are_rejected():
    with pytest.raises(ValidationError):
        SoapAdapterSettings.model_validate(
            {
                "wsdl_url": "https://example.test/service?wsdl",
                "tls": {
                    "client_cert_env": "CERT",
                    "client_key_env": "KEY",
                    "client_key_password": "must-not-be-in-yaml",
                },
            }
        )
    with pytest.raises(ValidationError):
        SoapAdapterSettings.model_validate(
            {
                "wsdl_url": "https://example.test/service?wsdl",
                "wsse": {"signature": {"key_env": "NOT_SUPPORTED_YET"}},
            }
        )


def test_mtls_and_username_token_share_the_basic_auth_wsdl_session(
    tmp_path, monkeypatch
):
    cert, key, ca = _files(tmp_path)
    _set_tls_env(monkeypatch, cert, key, ca)
    monkeypatch.setenv("SOAP_HTTP_PASSWORD", "http-secret")
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    captured = _capture_zeep_client(monkeypatch)
    settings = SoapAdapterSettings.model_validate(
        {
            "wsdl_url": "https://bank.example.test/Accounts?wsdl",
            "auth": {
                "type": "basic",
                "username": "http-reader",
                "password_env": "SOAP_HTTP_PASSWORD",
            },
            "tls": {
                "client_cert_env": "SOAP_CLIENT_CERT",
                "client_key_env": "SOAP_CLIENT_KEY",
                "ca_bundle_env": "SOAP_CA_BUNDLE",
            },
            "wsse": {
                "username_token": {
                    "username": "message-reader",
                    "password_env": "SOAP_WSSE_PASSWORD",
                    "digest": False,
                }
            },
            "timeout_seconds": 23,
        }
    )

    adapter = SoapAdapter("accounts", settings)
    client = adapter._get_client()

    session = captured["transport"].session
    assert client.transport is captured["transport"]
    assert captured["wsdl_url"] == "https://bank.example.test/Accounts?wsdl"
    assert captured["transport"].timeout == 23
    assert session.cert == (str(cert), str(key))
    assert session.verify == str(ca)
    assert isinstance(session.auth, HTTPBasicAuth)
    assert (session.auth.username, session.auth.password) == ("http-reader", "http-secret")
    assert captured["wsse"].username == "message-reader"
    assert captured["wsse"].use_digest is False

    envelope, _ = captured["wsse"].apply(_envelope(), {})
    assert envelope.find(f".//{{{WSSE}}}Username").text == "message-reader"
    password = envelope.find(f".//{{{WSSE}}}Password")
    assert password.text == "message-secret"
    assert password.get("Type").endswith("#PasswordText")

    adapter.close()
    assert adapter._session is None


def test_mtls_uses_the_same_session_as_oauth2(tmp_path, monkeypatch):
    cert, key, _ = _files(tmp_path)
    _set_tls_env(monkeypatch, cert, key)
    captured = _capture_zeep_client(monkeypatch)
    settings = SoapAdapterSettings.model_validate(
        {
            "wsdl_url": "https://example.test/service?wsdl",
            "auth": {
                "type": "oauth2",
                "token_url": "https://auth.example.test/token",
                "client_id": "soap-client",
                "client_secret_env": "SOAP_OAUTH_SECRET",
            },
            "tls": {
                "client_cert_env": "SOAP_CLIENT_CERT",
                "client_key_env": "SOAP_CLIENT_KEY",
            },
        }
    )

    SoapAdapter("secure", settings)._get_client()

    session = captured["transport"].session
    assert session.cert == (str(cert), str(key))
    assert session.verify is True
    assert isinstance(session.auth, OAuth2BearerAuth)


def test_digest_username_token_emits_digest_nonce_and_timestamp(monkeypatch):
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    settings = SoapAdapterSettings.model_validate(
        {
            "wsdl_url": "https://example.test/service?wsdl",
            "wsse": {
                "username_token": {
                    "username": "digest-reader",
                    "password_env": "SOAP_WSSE_PASSWORD",
                    "digest": True,
                }
            },
        }
    )
    token = SoapAdapter("secure", settings)._build_wsse()

    envelope, _ = token.apply(_envelope(), {})
    password = envelope.find(f".//{{{WSSE}}}Password")
    assert password.get("Type").endswith("#PasswordDigest")
    assert envelope.find(f".//{{{WSSE}}}Nonce") is not None
    assert envelope.find(f".//{{{WSU}}}Created") is not None
    assert "message-secret" not in etree.tostring(envelope, encoding="unicode")


def test_username_token_password_is_required_from_its_environment_variable(monkeypatch):
    monkeypatch.delenv("SOAP_WSSE_PASSWORD", raising=False)
    token = SoapUsernameTokenSettings(
        username="reader",
        password_env="SOAP_WSSE_PASSWORD",
    )

    with pytest.raises(ValueError, match="SOAP_WSSE_PASSWORD"):
        token.resolve_password()


async def test_fake_transport_receives_mtls_session_and_wsse_envelope(
    tmp_path, monkeypatch
):
    cert, key, ca = _files(tmp_path)
    _set_tls_env(monkeypatch, cert, key, ca)
    monkeypatch.setenv("SOAP_WSSE_PASSWORD", "message-secret")
    endpoint = "https://bank.example.test/calculator"

    class RecordingTransport(ZeepTransport):
        instance = None

        def __init__(self, session, timeout):
            super().__init__(session=session, timeout=timeout)
            self.loaded = []
            self.sent_envelope = None
            RecordingTransport.instance = self

        def load(self, url):
            self.loaded.append(url)
            return WSDL.replace("{ENDPOINT}", endpoint).encode()

        def post_xml(self, address, envelope, headers):
            self.sent_envelope = envelope
            response = Response()
            response.status_code = 200
            response.headers["Content-Type"] = "text/xml; charset=utf-8"
            response._content = f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="{SOAP_ENV}">
  <soap:Body>
    <AddResponse xmlns="http://legacy2mcp.example/calculator">
      <AddResult>5</AddResult>
    </AddResponse>
  </soap:Body>
</soap:Envelope>""".encode()
            return response

    monkeypatch.setattr(soap_adapter, "Transport", RecordingTransport)
    settings = SoapAdapterSettings.model_validate(
        {
            "wsdl_url": f"{endpoint}?wsdl",
            "tls": {
                "client_cert_env": "SOAP_CLIENT_CERT",
                "client_key_env": "SOAP_CLIENT_KEY",
                "ca_bundle_env": "SOAP_CA_BUNDLE",
            },
            "wsse": {
                "username_token": {
                    "username": "message-reader",
                    "password_env": "SOAP_WSSE_PASSWORD",
                }
            },
            "include_operations": ["Add"],
        }
    )
    adapter = SoapAdapter("calc", settings)

    [tool] = adapter.discover_tools()
    result = await adapter.invoke(tool.name, {"intA": 2, "intB": 3})

    transport = RecordingTransport.instance
    assert transport.loaded == [f"{endpoint}?wsdl"]
    assert transport.session.cert == (str(cert), str(key))
    assert transport.session.verify == str(ca)
    assert result == {"AddResult": 5}
    assert transport.sent_envelope.find(f".//{{{WSSE}}}Username").text == "message-reader"
    assert transport.sent_envelope.find(f".//{{{WSSE}}}Password").text == "message-secret"
