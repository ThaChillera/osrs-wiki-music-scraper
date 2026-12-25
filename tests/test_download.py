import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import audio_downloader
import audio_metadata
from errors import DownloadError


def audio_file(filename="Track.ogg", size=4, url=None):
    return audio_metadata.AudioFile(
        source_title=f"File:{filename}",
        page_title=f"File:{filename}",
        url=url or f"https://oldschool.runescape.wiki/images/{filename}",
        filename=filename,
        mime="application/ogg",
        expected_size=size,
        title=filename[:-4].replace("_", " "),
        remote_sha1=hashlib.sha1(b"OggS").hexdigest(),
    )


class DownloadTests(unittest.TestCase):
    def test_file_title_from_url_decodes_title(self):
        self.assertEqual(
            audio_metadata.file_title_from_url("/w/File:All%27s_Fairy.ogg"),
            "File:All's Fairy.ogg",
        )

    def test_filename_from_url_ignores_query_and_decodes(self):
        self.assertEqual(
            audio_metadata.filename_from_url(
                "https://oldschool.runescape.wiki/images/All%27s_Fairy.ogg?abc123"
            ),
            "All's_Fairy.ogg",
        )

    def test_filename_from_url_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            audio_metadata.filename_from_url(
                "https://oldschool.runescape.wiki/images/%2E%2E%2Fsecret.ogg"
            )

    @patch("audio_metadata.get_json")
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
                                "sha1": "a" * 40,
                            }
                        ],
                    }
                )
            return {"query": {"pages": pages}}

        mock_get_json.side_effect = response
        records = audio_metadata.resolve_audio_files(object(), titles)

        self.assertEqual(len(records), 51)
        self.assertEqual(records[0].remote_sha1, "a" * 40)
        self.assertEqual(records[0].title, "Track 0")
        self.assertEqual(mock_get_json.call_count, 2)
        self.assertEqual(
            mock_get_json.call_args_list[0].args[1]["iiprop"],
            "url|size|mime|sha1",
        )
        batch_sizes = [
            len(call.args[1]["titles"].split("|"))
            for call in mock_get_json.call_args_list
        ]
        self.assertEqual(batch_sizes, [50, 1])

    @patch("audio_metadata.get_json")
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
                                "sha1": "a" * 40,
                            }
                        ],
                    }
                ],
            }
        }

        records = audio_metadata.resolve_audio_files(object(), ["File:Old name.ogg"])

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].source_title, "File:Old name.ogg")
        self.assertEqual(records[0].page_title, "File:New name.ogg")

    @patch("audio_metadata.get_json")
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
                                        "sha1": "a" * 40,
                                    }
                                ],
                            }
                        ],
                    }
                }
            raise AssertionError(f"Unexpected query title: {title}")

        mock_get_json.side_effect = response
        records = audio_metadata.resolve_audio_files(object(), ["File:A.ogg"])

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].source_title, "File:A.ogg")
        self.assertEqual(records[0].page_title, "File:C.ogg")
        self.assertEqual(records[0].filename, "C.ogg")
        self.assertEqual(mock_get_json.call_count, 2)
        self.assertEqual(
            [call.args[1]["titles"] for call in mock_get_json.call_args_list],
            ["File:A.ogg", "File:B.ogg"],
        )

    @patch("audio_metadata.get_json")
    def test_redirect_followups_are_batched(self, mock_get_json):
        def response(session, params):
            titles = params["titles"]
            if titles == "File:A.ogg|File:B.ogg":
                return {
                    "query": {
                        "redirects": [
                            {"from": "File:A.ogg", "to": "File:A2.ogg"},
                            {"from": "File:B.ogg", "to": "File:B2.ogg"},
                        ],
                        "pages": [
                            {"title": "File:A2.ogg"},
                            {"title": "File:B2.ogg"},
                        ],
                    }
                }
            if titles == "File:A2.ogg|File:B2.ogg":
                return {
                    "query": {
                        "pages": [
                            {
                                "title": title,
                                "imageinfo": [
                                    {
                                        "url": (
                                            "https://oldschool.runescape.wiki"
                                            f"/images/{title[5:]}"
                                        ),
                                        "size": 4,
                                        "mime": "application/ogg",
                                        "sha1": "a" * 40,
                                    }
                                ],
                            }
                            for title in ("File:A2.ogg", "File:B2.ogg")
                        ]
                    }
                }
            raise AssertionError(f"Unexpected query titles: {titles}")

        mock_get_json.side_effect = response
        records = audio_metadata.resolve_audio_files(
            object(), ["File:A.ogg", "File:B.ogg"]
        )

        self.assertEqual(len(records), 2)
        self.assertEqual(mock_get_json.call_count, 2)
        self.assertEqual(
            mock_get_json.call_args_list[1].args[1]["titles"],
            "File:A2.ogg|File:B2.ogg",
        )

    @patch("audio_metadata.get_json")
    def test_api_continuation_is_consumed_before_fallbacks(self, mock_get_json):
        def response(session, params):
            if "iistart" not in params:
                return {
                    "query": {
                        "pages": [
                            {
                                "title": "File:A.ogg",
                                "imageinfo": [
                                    {
                                        "url": "https://oldschool.runescape.wiki/images/A.ogg",
                                        "size": 4,
                                        "mime": "application/ogg",
                                        "sha1": "a" * 40,
                                    }
                                ],
                            }
                        ]
                    },
                    "continue": {"continue": "-||", "iistart": "next"},
                }
            return {
                "query": {
                    "pages": [
                        {
                            "title": "File:B.ogg",
                            "imageinfo": [
                                {
                                    "url": "https://oldschool.runescape.wiki/images/B.ogg",
                                    "size": 4,
                                    "mime": "application/ogg",
                                    "sha1": "a" * 40,
                                }
                            ],
                        }
                    ]
                }
            }

        mock_get_json.side_effect = response
        records = audio_metadata.resolve_audio_files(
            object(), ["File:A.ogg", "File:B.ogg"]
        )

        self.assertEqual(len(records), 2)
        self.assertEqual(mock_get_json.call_count, 2)
        second_params = mock_get_json.call_args_list[1].args[1]
        self.assertEqual(second_params["iistart"], "next")
        self.assertEqual(second_params["titles"], "File:A.ogg|File:B.ogg")

    @patch("audio_metadata.get_json")
    def test_continuation_keeps_the_first_current_revision(self, mock_get_json):
        current_info = {
            "url": "https://oldschool.runescape.wiki/images/Current.ogg",
            "size": 4,
            "mime": "application/ogg",
            "sha1": "a" * 40,
        }
        older_info = {
            "url": "https://oldschool.runescape.wiki/images/Older.ogg",
            "size": 999,
            "mime": "application/ogg",
            "sha1": "b" * 40,
        }
        mock_get_json.side_effect = [
            {
                "query": {
                    "pages": [
                        {"title": "File:Track.ogg", "imageinfo": [current_info]}
                    ]
                },
                "continue": {"continue": "-||", "iistart": "older"},
            },
            {
                "query": {
                    "pages": [
                        {"title": "File:Track.ogg", "imageinfo": [older_info]}
                    ]
                }
            },
        ]

        records = audio_metadata.resolve_audio_files(
            object(), ["File:Track.ogg"]
        )

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].url, current_info["url"])
        self.assertEqual(records[0].expected_size, 4)

    @patch("audio_metadata.get_json")
    def test_followups_are_batched_across_initial_batches(self, mock_get_json):
        def response(session, params):
            titles = params["titles"]
            if titles in {"File:A.ogg", "File:B.ogg"}:
                target = titles.replace(".ogg", "2.ogg")
                return {
                    "query": {
                        "redirects": [{"from": titles, "to": target}],
                        "pages": [{"title": target}],
                    }
                }
            if titles == "File:A2.ogg|File:B2.ogg":
                return {
                    "query": {
                        "pages": [
                            {
                                "title": title,
                                "imageinfo": [
                                    {
                                        "url": (
                                            "https://oldschool.runescape.wiki"
                                            f"/images/{title[5:]}"
                                        ),
                                        "size": 4,
                                        "mime": "application/ogg",
                                        "sha1": "a" * 40,
                                    }
                                ],
                            }
                            for title in ("File:A2.ogg", "File:B2.ogg")
                        ]
                    }
                }
            raise AssertionError(f"Unexpected query titles: {titles}")

        mock_get_json.side_effect = response
        records = audio_metadata.resolve_audio_files(
            object(), ["File:A.ogg", "File:B.ogg"], batch_size=1
        )

        self.assertEqual(len(records), 2)
        self.assertEqual(
            [call.args[1]["titles"] for call in mock_get_json.call_args_list],
            ["File:A.ogg", "File:B.ogg", "File:A2.ogg|File:B2.ogg"],
        )

    @patch("audio_metadata.get_json")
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
        with self.assertRaisesRegex(DownloadError, "cycle"):
            audio_metadata.resolve_audio_files(object(), ["File:A.ogg"])

    @patch("audio_metadata.get_json")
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
                                "sha1": "a" * 40,
                            }
                        ],
                    }
                ]
            }
        }

        with self.assertRaisesRegex(DownloadError, "File:Track.ogg"):
            audio_metadata.resolve_audio_files(object(), ["File:Track.ogg"])

    @patch("audio_metadata.get_json")
    def test_alias_resolution_keeps_one_record_per_source_title(self, mock_get_json):
        mock_get_json.return_value = {
            "query": {
                "redirects": [
                    {"from": "File:Alias.ogg", "to": "File:Track.ogg"}
                ],
                "pages": [
                    {
                        "title": "File:Track.ogg",
                        "imageinfo": [
                            {
                                "url": "https://oldschool.runescape.wiki/images/Track.ogg",
                                "size": 4,
                                "mime": "application/ogg",
                                "sha1": "a" * 40,
                            }
                        ],
                    }
                ],
            }
        }

        records = audio_metadata.resolve_audio_files(
            object(), ["File:Track.ogg", "File:Alias.ogg"]
        )

        self.assertEqual(
            [record.source_title for record in records],
            ["File:Track.ogg", "File:Alias.ogg"],
        )
        self.assertEqual(records[0].filename, records[1].filename)

    @patch("audio_metadata.get_json")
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

                with self.assertRaisesRegex(DownloadError, "size metadata"):
                    audio_metadata.resolve_audio_files(object(), ["File:Track.ogg"])

    @patch("audio_metadata.get_json")
    def test_missing_or_invalid_sha1_metadata_is_rejected(self, mock_get_json):
        for sha1 in (None, "", "ABC", 4):
            with self.subTest(sha1=sha1):
                info = {
                    "url": "https://oldschool.runescape.wiki/images/Track.ogg",
                    "size": 4,
                    "mime": "application/ogg",
                }
                if sha1 is not None:
                    info["sha1"] = sha1
                mock_get_json.return_value = {
                    "query": {
                        "pages": [
                            {"title": "File:Track.ogg", "imageinfo": [info]}
                        ]
                    }
                }

                with self.assertRaisesRegex(DownloadError, "SHA-1 metadata"):
                    audio_metadata.resolve_audio_files(object(), ["File:Track.ogg"])

    @patch("audio_metadata.get_json")
    def test_missing_file_page_fails_resolution(self, mock_get_json):
        mock_get_json.return_value = {
            "query": {"pages": [{"title": "File:Missing.ogg", "missing": True}]}
        }
        with self.assertRaisesRegex(DownloadError, "Missing.ogg"):
            audio_metadata.resolve_audio_files(object(), ["File:Missing.ogg"])

    def test_download_writes_raw_temporary_file_without_tagging_or_promotion(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.iter_content.return_value = [b"Ogg", b"S", b""]
        session = MagicMock()
        session.get.return_value = response

        with tempfile.TemporaryDirectory() as directory:
            result = audio_downloader.download_to_temporary(
                session, audio_file(), directory
            )
            destination = Path(directory) / "Track.ogg"
            temporary = Path(directory) / "Track.ogg.part"

            # b"OggS" is not a taggable Ogg stream. Success here demonstrates
            # that transfer does not invoke the separate tagging step.
            self.assertEqual(result, temporary)
            self.assertEqual(temporary.read_bytes(), b"OggS")
            self.assertFalse(destination.exists())

    def test_incomplete_download_leaves_no_final_or_partial_file(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.iter_content.return_value = [b"bad"]
        session = MagicMock()
        session.get.return_value = response

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(DownloadError):
                audio_downloader.download_to_temporary(session, audio_file(size=4), directory)

            self.assertFalse((Path(directory) / "Track.ogg").exists())
            self.assertFalse((Path(directory) / "Track.ogg.part").exists())


if __name__ == "__main__":
    unittest.main()
