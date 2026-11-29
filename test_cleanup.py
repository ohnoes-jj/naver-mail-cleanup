#!/usr/bin/env python3
"""네트워크·실제 메일함에 연결하지 않는 단위 검사."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import cleanup


SAMPLE_YAML = """
delete_senders:
  - Myprotein
  - NOL
  - BAND
  - YBM
  - 한국TOEIC위원회
  - 와디즈
never_delete:
  - 바이낸스
  - Binance
  - 현대트랜시스
  - 은행
  - 카드
  - 증권
  - 보험
  - 학교
  - ac.kr
  - kbstar.com
subject_keep:
  - BAND|현대트랜시스
skip_folders:
  - 휴지통
  - Trash
  - 보낸메일함
  - 임시보관함
naver_security_keywords:
  - 보안
  - 로그인
  - 비밀번호
  - 계정
"""


class YamlAndConfigTests(unittest.TestCase):
    def test_load_senders_yml(self):
        cfg = cleanup.load_config(Path("senders.yml"))
        self.assertIn("YBM", cfg["delete_senders"])
        self.assertIn("한국TOEIC위원회", cfg["delete_senders"])
        self.assertIn("다이소", cfg["delete_senders"])
        self.assertIn("바이낸스", cfg["never_delete"])
        self.assertIn("ac.kr", cfg["never_delete"])
        self.assertIn(("BAND", "현대트랜시스"), cfg["subject_keep"])
        self.assertIn("휴지통", cfg["skip_folders"])

    def test_load_from_string(self):
        data = cleanup.load_simple_yaml(SAMPLE_YAML)
        self.assertEqual(data["delete_senders"][0], "Myprotein")
        self.assertEqual(data["subject_keep"], ["BAND|현대트랜시스"])


class Utf7Tests(unittest.TestCase):
    def test_roundtrip_korean_folders(self):
        for name in ("받은메일함", "프로모션", "휴지통", "임시보관함", "스팸메일함"):
            encoded = cleanup.encode_modified_utf7(name)
            self.assertIsInstance(encoded, str)
            self.assertTrue(encoded.isascii())
            self.assertEqual(cleanup.decode_modified_utf7(encoded), name)

    def test_ampersand(self):
        self.assertEqual(cleanup.decode_modified_utf7("&-"), "&")
        self.assertEqual(cleanup.encode_modified_utf7("A&B"), "A&-B")
        self.assertEqual(cleanup.decode_modified_utf7("A&-B"), "A&B")

    def test_plain_ascii(self):
        self.assertEqual(cleanup.decode_modified_utf7("INBOX"), "INBOX")
        self.assertEqual(cleanup.encode_modified_utf7("INBOX"), "INBOX")


class MatchTests(unittest.TestCase):
    def test_nol_does_not_match_only(self):
        self.assertFalse(cleanup.sender_matches("NOL", "The Only Shop", "shop@example.com"))

    def test_nol_matches_word(self):
        self.assertTrue(cleanup.sender_matches("NOL", "NOL 여행", "noreply@nol.naver.com"))
        self.assertTrue(cleanup.sender_matches("NOL", "", "info@nol.co.kr"))

    def test_band_word_boundary(self):
        self.assertTrue(cleanup.sender_matches("BAND", "BAND", "noreply@band.us"))
        self.assertFalse(cleanup.sender_matches("BAND", "Broadband News", "a@example.com"))

    def test_ybm_and_korean(self):
        self.assertTrue(cleanup.sender_matches("YBM", "YBM Family", "mail@ybm.co.kr"))
        self.assertTrue(cleanup.sender_matches("한국TOEIC위원회", "한국TOEIC위원회", "a@toeic.or.kr"))
        self.assertTrue(cleanup.sender_matches("와디즈", "와디즈", "help@wadiz.kr"))
        self.assertFalse(cleanup.sender_matches("와디즈", "다른사람", "a@example.com"))

    def test_okx_short_token(self):
        self.assertTrue(cleanup.sender_matches("OKX", "OKX", "notice@okx.com"))
        self.assertFalse(cleanup.sender_matches("OKX", "Okxylitol", "a@example.com"))


class GuardTests(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False, encoding="utf-8") as fh:
            fh.write(SAMPLE_YAML)
            self.path = Path(fh.name)
        self.cfg = cleanup.load_config(self.path)

    def test_binance_protected(self):
        reason = cleanup.never_delete_reason("Binance", "a@binance.com", "입금 완료", self.cfg)
        self.assertIsNotNone(reason)

    def test_bank_word_and_domain(self):
        self.assertIsNotNone(
            cleanup.never_delete_reason("국민은행", "a@kbstar.com", "거래알림", self.cfg)
        )
        self.assertIsNotNone(
            cleanup.never_delete_reason("안내", "notice@example.com", "카드 청구서", self.cfg)
        )
        self.assertIsNotNone(
            cleanup.never_delete_reason("학교 알림", "info@snu.ac.kr", "등록금", self.cfg)
        )

    def test_naver_security_notice(self):
        reason = cleanup.never_delete_reason(
            "네이버", "help@naver.com", "새로운 환경에서 로그인했습니다", self.cfg
        )
        self.assertEqual(reason, "네이버 보안/계정 안내")

    def test_ordinary_naver_not_auto_protected(self):
        # 보안 키워드가 없으면 @naver.com 만으로 막지 않습니다.
        self.assertIsNone(
            cleanup.never_delete_reason("친구", "friend@naver.com", "주말에 뭐해", self.cfg)
        )

    def test_band_hyundaitransys_kept(self):
        reason = cleanup.subject_keep_reason(
            "BAND", "noreply@band.us", "[현대트랜시스] 투표 안내", self.cfg
        )
        self.assertIsNotNone(reason)
        # 보호 규칙으로도 걸립니다.
        self.assertIsNotNone(
            cleanup.never_delete_reason(
                "BAND", "noreply@band.us", "[현대트랜시스] 투표 안내", self.cfg
            )
        )

    def test_ad_not_protected(self):
        self.assertIsNone(
            cleanup.never_delete_reason("YBM Family", "mail@ybm.co.kr", "주간 강의 안내", self.cfg)
        )


class FolderAndFetchTests(unittest.TestCase):
    def test_skip_trash(self):
        cfg_skip = ["휴지통", "Trash", "보낸메일함", "임시보관함"]
        self.assertTrue(cleanup.folder_should_skip("휴지통", "&ywiQeQ-", [], cfg_skip))
        self.assertTrue(cleanup.folder_should_skip("Trash", "Trash", ["HasNoChildren"], cfg_skip))
        self.assertTrue(cleanup.folder_should_skip("INBOX", "INBOX", ["Trash"], cfg_skip))
        self.assertFalse(cleanup.folder_should_skip("프로모션", "&pA- ", [], cfg_skip))
        self.assertFalse(cleanup.folder_should_skip("INBOX", "INBOX", ["HasNoChildren"], cfg_skip))

    def test_parse_list_line(self):
        parsed = cleanup.parse_list_line(b'(\\HasNoChildren) "/" INBOX')
        self.assertIsNotNone(parsed)
        flags, delim, name = parsed
        self.assertEqual(name, "INBOX")
        self.assertEqual(delim, "/")
        encoded = cleanup.encode_modified_utf7("휴지통")
        parsed2 = cleanup.parse_list_line(
            f'(\\HasNoChildren \\Trash) "/" "{encoded}"'.encode("ascii")
        )
        self.assertEqual(cleanup.decode_modified_utf7(parsed2[2]), "휴지통")

    def test_iter_fetch_headers(self):
        meta = b'1 (UID 42 BODY[HEADER.FIELDS (FROM SUBJECT)] {40}'
        body = b"From: YBM Family <mail@ybm.co.kr>\r\nSubject: hi\r\n\r\n"
        rows = list(cleanup.iter_fetch_headers([ (meta, body), b")" ]))
        self.assertEqual(len(rows), 1)
        uid, header = rows[0]
        self.assertEqual(uid, "42")
        name, addr, subject = cleanup.parse_from_subject(header)
        self.assertEqual(addr, "mail@ybm.co.kr")
        self.assertIn("YBM", name)
        self.assertEqual(subject, "hi")


class DryRunFlagTests(unittest.TestCase):
    def test_default_true(self):
        self.assertTrue(cleanup.parse_bool(None, default=True))
        self.assertTrue(cleanup.parse_bool("", default=True))

    def test_values(self):
        self.assertTrue(cleanup.parse_bool("true"))
        self.assertFalse(cleanup.parse_bool("false"))
        self.assertFalse(cleanup.parse_bool("0"))
        self.assertTrue(cleanup.parse_bool("YES"))

    def test_main_without_secrets_is_dry_and_exits_2(self):
        import os
        import io
        from contextlib import redirect_stdout

        os.environ.pop("NAVER_ID", None)
        os.environ.pop("NAVER_APP_PASSWORD", None)
        os.environ["DRY_RUN"] = "true"
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cleanup.main(["--config", "senders.yml"])
        self.assertEqual(code, 2)
        out = buf.getvalue()
        self.assertIn("NAVER_ID", out)
        self.assertIn("NAVER_APP_PASSWORD", out)
        # 변수 이름은 안내해도, 값이나 'password: ...' 형태는 출력하지 않습니다.
        self.assertIsNone(__import__("re").search(r"(?i)password\s*[:=]\s*\S+", out))


if __name__ == "__main__":
    unittest.main()
