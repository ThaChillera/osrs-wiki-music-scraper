import base64
import hashlib
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import patch

from mutagen.oggvorbis import OggVorbis

import audio_tagger
from audio_tagger import (
    MANAGED_COMMENT,
    MANAGED_FORMAT_VERSION,
    MANAGED_VERSION_COMMENT,
    SOURCE_SHA1_COMMENT,
    STANDARD_COMMENT_KEYS,
    TaggingError,
    atomic_tag_file,
    build_comments,
    inspect_tags,
    sha1_file,
    tags_are_current,
    write_tags_verified,
)
from errors import DownloadError


# A real 0.1-second Vorbis stream, generated offline with ffmpeg/libvorbis.
# Embedding it keeps these tests independent of network and encoder availability.
_OGG_VORBIS_BASE64 = """
T2dnUwACAAAAAAAAAABX+gugAAAAANonKw8BHgF2b3JiaXMAAAAAAUAfAAAAAAAAsDYAAAAAAACZ
AU9nZ1MAAAAAAAAAAAAAV/oLoAEAAADiSBi3C0D///////////+1A3ZvcmJpcw0AAABMYXZmNjMu
MTYuMTAwAQAAAB8AAABlbmNvZGVyPUxhdmM2My4yNC4xMDAgbGlidm9yYmlzAQV2b3JiaXMSQkNW
AQAAAQAMUhQhJRlTSmMIlVJSKQUdY1BbRx1j1DlGIWQQU4hJGaV7TyqVWErIEVJYKUUdU0xTSZVS
lilFHWMUU0ghU9YxZaFzFEuGSQklbE2udBZL6JljljFGHWPOWkqdY9YxRR1jUlJJoXMYOmYlZBQ6
RsXoYnwwOpWiQii+x95S6S2FiluKvdcaU+sthBhLacEIYXPttdXcSmrFGGOMMcbF4lMogtCQVQAA
AQAAQAQBQkNWAQAKAADCUAxFUYDQkFUAQAYAgAAURXEUx3EcR5IkywJCQ1YBAEAAAAIAACiO4SiS
I0mSZFmWZVmWpnmWqLmqL/uuLuuu7eq6DoSGrAQAyAAAGIYhh95JzJBTkEkmKVXMOQih9Q455RRk
0lLGmGKMUc6QUwwxBTGG0CmFENROOaUMIghDSJ1kziBLPejgYuc4EBqyIgCIAgAAjEGMIcaQcwxK
BiFyjknIIETOOSmdlExKKK20lkkJLZXWIueclE5KJqW0FlLLpJTWQisFAAAEOAAABFgIhYasCACi
AAAQg5BSSCnElGJOMYeUUo4px5BSzDnFmHKMMeggVMwxyByESCnFGHNOOeYgZAwq5hyEDDIBAAAB
DgAAARZCoSErAoA4AQCDJGmapWmiaGmaKHqmqKqiKKqq5Xmm6ZmmqnqiqaqmqrquqaqubHmeaXqm
qKqeKaqqqaqua6qq64qqasumq9q26aq27MqybruyrNueqsq2qbqybqqubbuybOuuLNu65Hmq6pmm
63qm6bqq69qy6rqy7Zmm64qqK9um68qy68q2rcqyrmum6bqiq9quqbqy7cqubbuyrPum6+q26sq6
rsqy7tu2rvuyrQu76Lq2rsqurquyrOuyLeu2bNtCyfNU1TNN1/VM03VV17Vt1XVtWzNN1zVdV5ZF
1XVl1ZV1XXVlW/dM03VNV5Vl01VlWZVl3XZlV5dF17VtVZZ9XXVlX5dt3fdlWdd903V1W5Vl21dl
WfdlXfeFWbd93VNVWzddV9dN19V9W9d9YbZt3xddV9dV2daFVZZ139Z9ZZh1nTC6rq6rtuzrqizr
vq7rxjDrujCsum38rq0Lw6vrxrHrvq7cvo9q277w6rYxvLpuHLuwG7/t+8axqaptm66r66Yr67ps
675v67pxjK6r66os+7rqyr5v67rw674vDKPr6roqy7qw2rKvy7ouDLuuG8Nq28Lu2rpwzLIuDLfv
K8evC0PVtoXh1XWjq9vGbwvD0jd2vgAAgAEHAIAAE8pAoSErAoA4AQAGIQgVYxAqxiCEEFIKIaRU
MQYhYw5KxhyUEEpJIZTSKsYgZI5JyByTEEpoqZTQSiilpVBKS6GU1lJqLabUWgyhtBRKaa2U0lpq
KbbUUmwVYxAy56RkjkkopbRWSmkpc0xKxqCkDkIqpaTSSkmtZc5JyaCj0jlIqaTSUkmptVBKa6GU
1kpKsaXSSm2txRpKaS2k0lpJqbXUUm2ttVojxiBkjEHJnJNSSkmplNJa5pyUDjoqmYOSSimplZJS
rJiT0kEoJYOMSkmltZJKK6GU1kpKsYVSWmut1ZhSSzWUklpJqcVQSmuttRpTKzWFUFILpbQWSmmt
tVZrai22UEJroaQWSyoxtRZjba3FGEppraQSWympxRZbja21WFNLNZaSYmyt1dhKLTnWWmtKLdbS
UoyttZhbTLnFWGsNJbQWSmmtlNJaSq3F1lqtoZTWSiqxlZJabK3V2FqMNZTSYikptZBKbK21WFts
NaaWYmyx1VhSizHGWHNLtdWUWouttVhLKzXGGGtuNeVSAADAgAMAQIAJZaDQkJUAQBQAAGAMY4xB
aBRyzDkpjVLOOSclcw5CCCllzkEIIaXOOQiltNQ5B6GUlEIpKaUUWyglpdZaLAAAoMABACDABk2J
xQEKDVkJAEQBACDGKMUYhMYgpRiD0BijFGMQKqUYcw5CpRRjzkHIGHPOQSkZY85BJyWEEEIppYQQ
QiillAIAAAocAAACbNCUWByg0JAVAUAUAABgDGIMMYYgdFI6KRGETEonpZESWgspZZZKiiXGzFqJ
rcTYSAmthdYyayXG0mJGrcRYYioAAOzAAQDswEIoNGQlAJAHAEAYoxRjzjlnEGLMOQghNAgx5hyE
ECrGnHMOQggVY845ByGEzjnnIIQQQueccxBCCKGDEEIIpZTSQQghhFJK6SCEEEIppXQQQgihlFIK
AAAqcAAACLBRZHOCkaBCQ1YCAHkAAIAxSjknJaVGKcYgpBRboxRjEFJqrWIMQkqtxVgxBiGl1mLs
IKTUWoy1dhBSai3GWkNKrcVYa84hpdZirDXX1FqMtebce2otxlpzzrkAANwFBwCwAxtFNicYCSo0
ZCUAkAcAQCCkFGOMOYeUYowx55xDSjHGmHPOKcYYc8455xRjjDnnnHOMMeecc845xphzzjnnnHPO
Oeegg5A555xz0EHonHPOOQghdM455xyEEAoAACpwAAAIsFFkc4KRoEJDVgIA4QAAgDGUUkoppZRS
SqijlFJKKaWUUgIhpZRSSimllFJKKaWUUkoppZRSSimllFJKKaWUUkoppZRSSimllFJKKaWUUkop
pZRSSimllFJKKaWUUkoppZRSSimllFJKKaWUUkoppZRSSimllFJKKaWUUkoppZRSSimllFJKKaWU
UkoplVJKKaWUUkoppZRSSimlACDfCgcA/wcbZ1hJOiscDS40ZCUAEA4AABjDGISMOSclpYYxCKV0
TkpJJTWMQSilcxJSSimD0FpqpaTSUkoZhJRiCyGVlFoKpbRWaymptZRSKCnFGktKqaXWMuckpJJa
S622mDkHpaTWWmqtxRBCSrG11lJrsXVSUkmttdZabS2klFprLcbWYmwlpZZaa6nF1lpMqbUWW0st
xtZiS63F2GKLMcYaCwDgbnAAgEiwcYaVpLPC0eBCQ1YCACEBAAQySjnnnIMQQgghUoox56CDEEII
IURKMeacgxBCCCGEjDHnIIQQQgihlJAx5hyEEEIIIYRSOucghFBKCaWUUkrnHIQQQgillFJKCSGE
EEIopZRSSikhhBBKKaWUUkopJYQQQiillFJKKaWEEEIopZRSSimllBBCKKWUUkoppZQSQgihlFJK
KaWUUkIIpZRSSimllFJKKCGEUkoppZRSSgkllFJKKaWUUkopIZRSSimllFJKKaUAAIADBwCAACPo
JKPKImw04cIDEAAAAAIAAkwAgQGCglEIAoQRCAAAAAAACAD4AABICoCIiGjmDA4QEhQWGBocHiAi
JAAAAAAAAAAAAAAAAARPZ2dTAAQgAwAAAAAAAFf6C6ACAAAA0F5QUAUSEBARDZ6YmXXlDewrAAAA
oqLSjI2/AKaZmbOTVwCwBQAAAACIcAmimZl15RUAKAAAAACAsFIAntBQeM0buAAAAKBcNCz/PwOG
zI3/rxYAAJC3X+YB
"""


def read_comments(path):
    audio = OggVorbis(path)
    return {key.upper(): list(values) for key, values in audio.tags.items()}


def update_comments(path, comments):
    audio = OggVorbis(path)
    for key, values in comments.items():
        audio.tags[key] = values
    audio.save()


class AudioTaggerTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary_directory.name)
        self.path = self.directory / "track.ogg"
        self.path.write_bytes(base64.b64decode(_OGG_VORBIS_BASE64))

    def tearDown(self):
        self.temporary_directory.cleanup()

    def full_comments(self):
        return build_comments(
            title="Track",
            artist="Artist",
            album="Album",
            musicbrainz_albumid="album-id",
            source_sha1="0123456789abcdef0123456789abcdef01234567",
            track_number="3",
            disc_number="2",
        )

    def test_build_comments_omits_all_empty_optional_values(self):
        self.assertEqual(
            build_comments(),
            {
                MANAGED_COMMENT: MANAGED_FORMAT_VERSION,
                MANAGED_VERSION_COMMENT: MANAGED_FORMAT_VERSION,
            },
        )
        comments = self.full_comments()
        self.assertEqual(comments["TITLE"], "Track")
        self.assertEqual(comments["ARTIST"], "Artist")
        self.assertEqual(comments["ALBUM"], "Album")
        self.assertEqual(comments["MUSICBRAINZ_ALBUMID"], "album-id")
        self.assertEqual(comments["TRACKNUMBER"], "3")
        self.assertEqual(comments["DISCNUMBER"], "2")
        self.assertNotIn("ALBUMARTIST", comments)
        self.assertEqual(
            comments[SOURCE_SHA1_COMMENT],
            "0123456789abcdef0123456789abcdef01234567",
        )
        self.assertTrue(issubclass(TaggingError, DownloadError))

    def test_legacy_state_is_immutable_and_invalid_ogg_raises(self):
        state = inspect_tags(self.path)
        self.assertFalse(state.managed)
        self.assertEqual(state.format_version, "")
        self.assertEqual(state.source_sha1, "")
        self.assertIsInstance(state.values, Mapping)
        for key in STANDARD_COMMENT_KEYS:
            self.assertEqual(state.values[key], ())
        with self.assertRaises(TypeError):
            state.values["TITLE"] = ("changed",)

        invalid = self.directory / "invalid.ogg"
        invalid.write_bytes(b"this is not an Ogg Vorbis stream")
        with self.assertRaises(TaggingError):
            inspect_tags(invalid)

    def test_atomic_round_trip_changes_size_and_hash_and_cleans_up(self):
        original_bytes = self.path.read_bytes()
        original_size = self.path.stat().st_size
        original_hash = sha1_file(self.path)
        self.assertEqual(original_hash, hashlib.sha1(original_bytes).hexdigest())
        expected = self.full_comments()
        self.assertFalse(tags_are_current(self.path, expected))

        atomic_tag_file(self.path, expected)

        self.assertTrue(tags_are_current(self.path, expected))
        state = inspect_tags(self.path)
        self.assertTrue(state.managed)
        self.assertEqual(state.format_version, MANAGED_FORMAT_VERSION)
        self.assertEqual(state.source_sha1, expected[SOURCE_SHA1_COMMENT])
        for key, value in expected.items():
            self.assertEqual(state.values[key], (value,))
        self.assertNotEqual(self.path.read_bytes(), original_bytes)
        self.assertNotEqual(self.path.stat().st_size, original_size)
        self.assertNotEqual(sha1_file(self.path), original_hash)
        self.assertEqual(list(self.directory.glob(".*.tmp.ogg")), [])

    def test_multiple_musicbrainz_release_ids_round_trip(self):
        release_ids = (
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222",
        )
        expected = build_comments(
            title="Track", musicbrainz_albumid=release_ids
        )
        self.assertEqual(expected["MUSICBRAINZ_ALBUMID"], release_ids)

        atomic_tag_file(self.path, expected)

        self.assertEqual(
            read_comments(self.path)["MUSICBRAINZ_ALBUMID"], list(release_ids)
        )
        self.assertEqual(
            inspect_tags(self.path).values["MUSICBRAINZ_ALBUMID"], release_ids
        )
        self.assertTrue(tags_are_current(self.path, expected))
        self.assertFalse(
            tags_are_current(
                self.path,
                build_comments(
                    title="Track", musicbrainz_albumid=tuple(reversed(release_ids))
                ),
            )
        )
        self.assertFalse(
            tags_are_current(
                self.path,
                build_comments(title="Track", musicbrainz_albumid=release_ids[0]),
            )
        )

    def test_empty_optional_values_clear_existing_managed_comments(self):
        write_tags_verified(self.path, self.full_comments())
        expected = build_comments(title="Track")
        self.assertFalse(tags_are_current(self.path, expected))

        write_tags_verified(self.path, expected)

        state = inspect_tags(self.path)
        for key in (
            "ARTIST",
            "ALBUM",
            "MUSICBRAINZ_ALBUMID",
            "TRACKNUMBER",
            "DISCNUMBER",
            SOURCE_SHA1_COMMENT,
        ):
            self.assertEqual(state.values[key], ())
            self.assertNotIn(key, read_comments(self.path))
        self.assertEqual(state.values["TITLE"], ("Track",))
        self.assertTrue(tags_are_current(self.path, expected))
        self.assertTrue(
            tags_are_current(
                self.path,
                {**expected, "ARTIST": "", "ALBUM": "", "MUSICBRAINZ_ALBUMID": ""},
            )
        )

    def test_unmanaged_comments_survive_and_do_not_force_rewriting(self):
        update_comments(
            self.path,
            {"X_CUSTOM": ["one", "two"], "ENCODER": ["custom encoder"]},
        )
        expected = build_comments(title="Track")
        atomic_tag_file(self.path, expected)

        comments = read_comments(self.path)
        self.assertEqual(comments["X_CUSTOM"], ["one", "two"])
        self.assertEqual(comments["ENCODER"], ["custom encoder"])
        update_comments(self.path, {"X_LATER": ["ignored"]})
        before_comparison = self.path.read_bytes()
        self.assertTrue(tags_are_current(self.path, expected))
        self.assertEqual(self.path.read_bytes(), before_comparison)
        self.assertEqual(read_comments(self.path)["X_LATER"], ["ignored"])

    def test_duplicates_and_extra_managed_keys_are_not_current(self):
        expected = build_comments(title="Track")
        write_tags_verified(self.path, expected)
        update_comments(self.path, {"TITLE": ["Track", "Track"]})

        self.assertEqual(inspect_tags(self.path).values["TITLE"], ("Track", "Track"))
        self.assertFalse(tags_are_current(self.path, expected))
        atomic_tag_file(self.path, expected)
        self.assertTrue(tags_are_current(self.path, expected))
        self.assertEqual(read_comments(self.path)["TITLE"], ["Track"])

        update_comments(self.path, {"OSRS_WIKI_FUTURE": ["old"]})
        self.assertFalse(tags_are_current(self.path, expected))
        atomic_tag_file(self.path, expected)
        self.assertNotIn("OSRS_WIKI_FUTURE", read_comments(self.path))
        self.assertTrue(tags_are_current(self.path, expected))

    def test_verification_failure_preserves_original_and_cleans_temp(self):
        original_bytes = self.path.read_bytes()
        original_hash = sha1_file(self.path)
        with patch(
            "audio_tagger.inspect_tags",
            side_effect=TaggingError("injected verification failure"),
        ):
            with self.assertRaisesRegex(TaggingError, "injected verification"):
                atomic_tag_file(self.path, self.full_comments())

        self.assertEqual(self.path.read_bytes(), original_bytes)
        self.assertEqual(sha1_file(self.path), original_hash)
        self.assertEqual([path.name for path in self.directory.iterdir()], ["track.ogg"])

    def test_replace_failure_preserves_original_and_cleans_temp(self):
        original_bytes = self.path.read_bytes()
        with patch("audio_tagger.os.replace", side_effect=OSError("injected replace")):
            with self.assertRaisesRegex(TaggingError, "injected replace"):
                atomic_tag_file(self.path, self.full_comments())

        self.assertEqual(self.path.read_bytes(), original_bytes)
        self.assertEqual([path.name for path in self.directory.iterdir()], ["track.ogg"])


if __name__ == "__main__":
    unittest.main()
