import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import download


def audio_file(filename="Track.ogg", size=4, url=None):
    return download.AudioFile(
        source_title=f"File:{filename}",
        page_title=f"File:{filename}",
        url=url or f"https://oldschool.runescape.wiki/images/{filename}",
        filename=filename,
        mime="application/ogg",
        expected_size=size,
    )


class DownloadTests(unittest.TestCase):
    def test_file_title_from_url_decodes_title(self):
        self.assertEqual(
            download.file_title_from_url("/w/File:All%27s_Fairy.ogg"),
            "File:All's Fairy.ogg",
        )

    def test_filename_from_url_ignores_query_and_decodes(self):
        self.assertEqual(
            download.filename_from_url(
                "https://oldschool.runescape.wiki/images/All%27s_Fairy.ogg?abc123"
            ),
            "All's_Fairy.ogg",
        )

    def test_filename_from_url_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            download.filename_from_url(
                "https://oldschool.runescape.wiki/images/%2E%2E%2Fsecret.ogg"
            )

    @patch("download.get_json")
    def test_resolves_titles_in_batches_of_fifty(self, mock_get_json):
        titles = [f"File:Track {index}.ogg" for index in range(51)]

        def response(session, params):
            batch = params["titles"].split("|")
            pages = []
            for title in batch:
                name = quote(title[len("File:") :].replace(" ", "_"))
                pages.append(
                    {
                        "title": title,
                        "imageinfo": [
                            {
                                "url": f"https://oldschool.runescape.wiki/images/{name}.ogg?version",
                                "size": 4,
                                "mime": "application/ogg",
                            }
                        ],
                    }
                )
            return {"query": {"pages": pages}}

        mock_get_json.side_effect = response
        records = download.resolve_audio_files(object(), titles)

        self.assertEqual(len(records), 51)
        self.assertEqual(mock_get_json.call_count, 2)
        batch_sizes = [
            len(call.args[1]["titles"].split("|"))
            for call in mock_get_json.call_args_list
        ]
        self.assertEqual(batch_sizes, [50, 1])

    @patch("download.get_json")
    def test_resolves_normalized_and_redirected_titles(self, mock_get_json):
        mock_get_json.return_value = {
            "query": {
                "normalized": [
                    {"from": "File:Old name.ogg", "to": "File:Old_name.ogg"}
                ],
                "redirects": [
                    {"from": "File:Old_name.ogg", "to": "File:New name.ogg"}
                ],
                "pages": [
                    {
                        "title": "File:New name.ogg",
                        "imageinfo": [
                            {
                                "url": "https://oldschool.runescape.wiki/images/New_name.ogg",
                                "size": 4,
                                "mime": "application/ogg",
                            }
                        ],
                    }
                ],
            }
        }

        records = download.resolve_audio_files(object(), ["File:Old name.ogg"])

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].source_title, "File:Old name.ogg")
        self.assertEqual(records[0].page_title, "File:New name.ogg")

    @patch("download.get_json")
    def test_follows_chained_file_redirects(self, mock_get_json):
        def response(session, params):
            title = params["titles"]
            if title == "File:A.ogg":
                return {
                    "query": {
                        "redirects": [
                            {"from": "File:A.ogg", "to": "File:B.ogg"}
                        ],
                        "pages": [{"title": "File:B.ogg"}],
                    }
                }
            if title == "File:B.ogg":
                return {
                    "query": {
                        "redirects": [
                            {"from": "File:B.ogg", "to": "File:C.ogg"}
                        ],
                        "pages": [
                            {
                                "title": "File:C.ogg",
                                "imageinfo": [
                                    {
                                        "url": "https://oldschool.runescape.wiki/images/C.ogg",
                                        "size": 4,
                                        "mime": "application/ogg",
                                    }
                                ],
                            }
                        ],
                    }
                }
            raise AssertionError(f"Unexpected query title: {title}")

        mock_get_json.side_effect = response
        records = download.resolve_audio_files(object(), ["File:A.ogg"])

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].source_title, "File:A.ogg")
        self.assertEqual(records[0].page_title, "File:C.ogg")
        self.assertEqual(records[0].filename, "C.ogg")

    @patch("download.get_json")
    def test_redirect_cycle_is_rejected(self, mock_get_json):
        def response(session, params):
            title = params["titles"]
            target = "File:B.ogg" if title == "File:A.ogg" else "File:A.ogg"
            return {
                "query": {
                    "redirects": [{"from": title, "to": target}],
                    "pages": [{"title": target}],
                }
            }

        mock_get_json.side_effect = response
        with self.assertRaisesRegex(download.DownloadError, "cycle"):
            download.resolve_audio_files(object(), ["File:A.ogg"])

    @patch("download.get_json")
    def test_case_variant_does_not_match_a_different_file(self, mock_get_json):
        mock_get_json.return_value = {
            "query": {
                "pages": [
                    {
                        "title": "File:TRACK.ogg",
                        "imageinfo": [
                            {
                                "url": "https://oldschool.runescape.wiki/images/TRACK.ogg",
                                "size": 4,
                                "mime": "application/ogg",
                            }
                        ],
                    }
                ]
            }
        }

        with self.assertRaisesRegex(download.DownloadError, "File:Track.ogg"):
            download.resolve_audio_files(object(), ["File:Track.ogg"])

    @patch("download.get_json")
    def test_missing_or_invalid_size_metadata_is_rejected(self, mock_get_json):
        for size in (None, "4", True, -1):
            with self.subTest(size=size):
                info = {
                    "url": "https://oldschool.runescape.wiki/images/Track.ogg",
                    "mime": "application/ogg",
                }
                if size is not None:
                    info["size"] = size
                mock_get_json.return_value = {
                    "query": {
                        "pages": [
                            {"title": "File:Track.ogg", "imageinfo": [info]}
                        ]
                    }
                }

                with self.assertRaisesRegex(download.DownloadError, "size metadata"):
                    download.resolve_audio_files(object(), ["File:Track.ogg"])

    @patch("download.get_json")
    def test_missing_file_page_fails_resolution(self, mock_get_json):
        mock_get_json.return_value = {
            "query": {"pages": [{"title": "File:Missing.ogg", "missing": True}]}
        }
        with self.assertRaisesRegex(download.DownloadError, "Missing.ogg"):
            download.resolve_audio_files(object(), ["File:Missing.ogg"])

    def test_download_writes_complete_file_atomically(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.iter_content.return_value = [b"Ogg", b"S", b""]
        session = MagicMock()
        session.get.return_value = response

        with tempfile.TemporaryDirectory() as directory:
            result = download.download_file(session, audio_file(), directory)
            destination = Path(directory) / "Track.ogg"
            self.assertEqual(result, "downloaded")
            self.assertEqual(destination.read_bytes(), b"OggS")
            self.assertFalse((Path(directory) / "Track.ogg.part").exists())

    def test_existing_file_with_expected_size_is_skipped(self):
        session = MagicMock()
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "Track.ogg"
            destination.write_bytes(b"OggS")

            result = download.download_file(session, audio_file(), directory)

            self.assertEqual(result, "skipped")
            session.get.assert_not_called()

    def test_existing_file_with_wrong_size_is_not_overwritten(self):
        session = MagicMock()
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "Track.ogg"
            destination.write_bytes(b"old")

            with self.assertRaises(download.DownloadError):
                download.download_file(session, audio_file(), directory)

            self.assertEqual(destination.read_bytes(), b"old")
            session.get.assert_not_called()

    def test_incomplete_download_leaves_no_final_or_partial_file(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.iter_content.return_value = [b"bad"]
        session = MagicMock()
        session.get.return_value = response

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(download.DownloadError):
                download.download_file(session, audio_file(size=4), directory)

            self.assertFalse((Path(directory) / "Track.ogg").exists())
            self.assertFalse((Path(directory) / "Track.ogg.part").exists())


if __name__ == "__main__":
    unittest.main()
