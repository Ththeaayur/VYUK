import io
import unittest
import urllib.error
from unittest import mock

from core.voice import cloud_text_helpers


class GroqTransportTests(unittest.TestCase):
    def test_http_error_response_body_is_closed(self):
        body = io.BytesIO(b'{"error":"rate limited"}')
        error = urllib.error.HTTPError(
            "https://api.groq.com/test", 429, "Too Many Requests", {}, body)

        class _Opener:
            def open(self, *_args, **_kwargs):
                raise error

        with mock.patch.object(
                cloud_text_helpers, "_build_opener", return_value=_Opener()):
            status, parsed = cloud_text_helpers._request_json(
                "POST", "https://api.groq.com/test", "key", {}, 1)

        self.assertEqual(status, 429)
        self.assertEqual(parsed, {"error": "rate limited"})
        self.assertTrue(body.closed)


if __name__ == "__main__":
    unittest.main()
