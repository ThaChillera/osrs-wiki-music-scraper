import os
import unittest
from unittest.mock import MagicMock, patch

import requests

from http_client import API_URL, HttpClientError, create_session, get_json


class HttpClientTests(unittest.TestCase):
    def test_missing_proxy_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(HttpClientError):
                create_session()

    def test_non_socks_or_unsupported_proxy_schemes_fail_closed(self):
        proxies = (
            "http://user:secret@proxy.invalid:1080",
            "https://proxy.invalid:1080",
            "socks4://proxy.invalid:1080",
        )
        for proxy in proxies:
            with self.subTest(proxy=proxy.split(":", 1)[0]):
                with patch.dict(os.environ, {"MY_SOCKS_PROXY_URL": proxy}):
                    with self.assertRaises(HttpClientError) as raised:
                        create_session()
                self.assertNotIn("secret", str(raised.exception))

    def test_malformed_socks_proxy_fails_closed(self):
        proxies = ("socks5h://", "socks5h://proxy.invalid:not-a-port")
        for proxy in proxies:
            with self.subTest(proxy=proxy):
                with patch.dict(os.environ, {"MY_SOCKS_PROXY_URL": proxy}):
                    with self.assertRaises(HttpClientError):
                        create_session()

    def test_session_explicitly_uses_proxy_for_both_schemes(self):
        proxy = "socks5h://user:password@proxy.invalid:1080"
        with patch.dict(os.environ, {"MY_SOCKS_PROXY_URL": proxy}):
            session = create_session()
        try:
            self.assertEqual(session.proxies["http"], proxy)
            self.assertEqual(session.proxies["https"], proxy)
            self.assertFalse(session.trust_env)
            self.assertIn("User-Agent", session.headers)
        finally:
            session.close()

    def test_transport_retries_can_be_disabled_for_audio(self):
        proxy = "socks5h://user:password@proxy.invalid:1080"
        with patch.dict(os.environ, {"MY_SOCKS_PROXY_URL": proxy}):
            session = create_session(retry_total=0)
        try:
            adapter = session.get_adapter("https://oldschool.runescape.wiki")
            retry = adapter.max_retries
            self.assertEqual(retry.total, 0)
            self.assertFalse(retry.raise_on_status)
            self.assertFalse(retry.respect_retry_after_header)
            self.assertFalse(retry.status_forcelist)
            self.assertFalse(retry.is_retry("GET", 503, has_retry_after=True))
        finally:
            session.close()

    def test_get_json_returns_payload(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.json.return_value = {"query": {"pages": []}}
        session = MagicMock()
        session.get.return_value = response

        payload = get_json(session, {"action": "query"})

        self.assertEqual(payload, {"query": {"pages": []}})
        session.get.assert_called_once()
        self.assertEqual(session.get.call_args.args[0], API_URL)

    def test_api_error_is_raised(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.json.return_value = {
            "error": {"code": "badtitle", "info": "Invalid title."}
        }
        session = MagicMock()
        session.get.return_value = response

        with self.assertRaisesRegex(HttpClientError, "badtitle"):
            get_json(session, {})

    def test_request_error_does_not_expose_proxy_details(self):
        session = MagicMock()
        session.get.side_effect = requests.ConnectionError(
            "socks5h://user:secret@proxy.invalid:1080"
        )

        with self.assertRaises(HttpClientError) as raised:
            get_json(session, {})

        self.assertNotIn("secret", str(raised.exception))
        self.assertNotIn("proxy.invalid", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
