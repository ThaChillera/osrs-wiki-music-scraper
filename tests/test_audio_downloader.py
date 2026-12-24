import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from audio_downloader import (
    RequestPacer,
    download_file,
    non_negative_float,
)
from audio_metadata import AudioFile
from errors import DownloadError


def make_response(status, chunks=(), headers=None):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status_code = status
    response.headers = headers or {}
    response.iter_content.return_value = chunks
    return response


def make_audio():
    return AudioFile(
        source_title="File:Track.ogg",
        page_title="File:Track.ogg",
        url="https://oldschool.runescape.wiki/images/Track.ogg",
        filename="Track.ogg",
        mime="application/ogg",
        expected_size=4,
    )


class AudioDownloaderTests(unittest.TestCase):
    def test_pacer_spaces_request_starts(self):
        now = [10.0]
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        pacer = RequestPacer(0.25, clock=lambda: now[0], sleeper=sleep)
        pacer.wait()
        now[0] = 10.1
        pacer.wait()

        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], 0.15)
        self.assertAlmostEqual(now[0], 10.25)

    def test_zero_delay_does_not_sleep(self):
        sleeper = MagicMock()
        pacer = RequestPacer(0, clock=lambda: 1.0, sleeper=sleeper)
        pacer.wait()
        pacer.wait()
        sleeper.assert_not_called()

    def test_delay_validation_rejects_negative_and_non_finite_values(self):
        for value in ("-1", "nan", "inf"):
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    non_negative_float(value)

    def test_existing_file_skips_pacing_and_request(self):
        session = MagicMock()
        pacer = MagicMock()
        audio = AudioFile(
            source_title="File:Track.ogg",
            page_title="File:Track.ogg",
            url="https://oldschool.runescape.wiki/images/Track.ogg",
            filename="Track.ogg",
            mime="application/ogg",
            expected_size=4,
        )
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "Track.ogg").write_bytes(b"OggS")
            result = download_file(session, audio, directory, pacer=pacer)

        self.assertEqual(result, "skipped")
        pacer.wait.assert_not_called()
        session.get.assert_not_called()

    def test_actual_request_is_paced(self):
        events = []
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.iter_content.return_value = [b"OggS"]

        session = MagicMock()

        def get(*args, **kwargs):
            events.append("get")
            return response

        session.get.side_effect = get
        pacer = MagicMock()
        pacer.wait.side_effect = lambda: events.append("wait")
        audio = AudioFile(
            source_title="File:Track.ogg",
            page_title="File:Track.ogg",
            url="https://oldschool.runescape.wiki/images/Track.ogg",
            filename="Track.ogg",
            mime="application/ogg",
            expected_size=4,
        )

        with tempfile.TemporaryDirectory() as directory:
            download_file(session, audio, directory, pacer=pacer)

        self.assertEqual(events, ["wait", "get"])

    def test_retry_attempt_is_paced_and_honors_retry_after(self):
        session = MagicMock()
        session.get.side_effect = [
            make_response(503, headers={"Retry-After": "2"}),
            make_response(200, [b"OggS"]),
        ]
        pacer = MagicMock()

        with tempfile.TemporaryDirectory() as directory:
            with patch("audio_downloader.time.sleep") as sleep:
                result = download_file(
                    session, make_audio(), directory, pacer=pacer
                )

        self.assertEqual(result, "downloaded")
        self.assertEqual(pacer.wait.call_count, 2)
        sleep.assert_called_once_with(2.0)
        for call in session.get.call_args_list:
            self.assertFalse(call.kwargs["allow_redirects"])

    def test_redirect_attempt_is_paced(self):
        session = MagicMock()
        session.get.side_effect = [
            make_response(
                302, headers={"Location": "/images/Track.ogg?version"}
            ),
            make_response(200, [b"OggS"]),
        ]
        pacer = MagicMock()

        with tempfile.TemporaryDirectory() as directory:
            result = download_file(session, make_audio(), directory, pacer=pacer)

        self.assertEqual(result, "downloaded")
        self.assertEqual(pacer.wait.call_count, 2)
        self.assertEqual(
            session.get.call_args_list[1].args[0],
            "https://oldschool.runescape.wiki/images/Track.ogg?version",
        )

    def test_five_redirects_can_be_followed_by_success(self):
        session = MagicMock()
        session.get.side_effect = [
            *[
                make_response(
                    302, headers={"Location": f"/redirect-{index}"}
                )
                for index in range(5)
            ],
            make_response(200, [b"OggS"]),
        ]
        pacer = MagicMock()

        with tempfile.TemporaryDirectory() as directory:
            result = download_file(session, make_audio(), directory, pacer=pacer)

        self.assertEqual(result, "downloaded")
        self.assertEqual(session.get.call_count, 6)
        self.assertEqual(pacer.wait.call_count, 6)

    def test_sixth_redirect_reaches_the_redirect_limit(self):
        session = MagicMock()
        session.get.side_effect = [
            make_response(302, headers={"Location": "/loop"})
            for _ in range(6)
        ]
        pacer = MagicMock()

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(DownloadError, "redirect limit"):
                download_file(session, make_audio(), directory, pacer=pacer)

        self.assertEqual(session.get.call_count, 6)
        self.assertEqual(pacer.wait.call_count, 6)


if __name__ == "__main__":
    unittest.main()
