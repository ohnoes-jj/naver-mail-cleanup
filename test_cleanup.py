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
        os.environ["PERMANENT_DELETE"] = "true"
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cleanup.main(["--config", "senders.yml"])
        self.assertEqual(code, 2)
        out = buf.getvalue()
        self.assertIn("NAVER_ID", out)
        self.assertIn("NAVER_APP_PASSWORD", out)
        # 변수 이름은 안내해도, 값이나 'password: ...' 형태는 출력하지 않습니다.
        self.assertIsNone(__import__("re").search(r"(?i)password\s*[:=]\s*\S+", out))


class PermanentDeleteFlagTests(unittest.TestCase):
    def setUp(self):
        import os

        self._saved = {
            key: os.environ.get(key)
            for key in ("DRY_RUN", "PERMANENT_DELETE", "NAVER_ID", "NAVER_APP_PASSWORD")
        }
        os.environ.pop("DRY_RUN", None)
        os.environ.pop("PERMANENT_DELETE", None)

    def tearDown(self):
        import os

        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_permanent_delete_default_false(self):
        self.assertFalse(cleanup.parse_bool(None, default=False, name="PERMANENT_DELETE"))
        self.assertFalse(cleanup.parse_bool("", default=False, name="PERMANENT_DELETE"))
        dry_run, permanent_delete = cleanup.resolve_run_flags()
        self.assertTrue(dry_run)
        self.assertFalse(permanent_delete)

    def test_env_handling(self):
        import os

        os.environ["DRY_RUN"] = "false"
        os.environ["PERMANENT_DELETE"] = "true"
        dry_run, permanent_delete = cleanup.resolve_run_flags()
        self.assertFalse(dry_run)
        self.assertTrue(permanent_delete)

        os.environ["PERMANENT_DELETE"] = "false"
        dry_run, permanent_delete = cleanup.resolve_run_flags()
        self.assertFalse(dry_run)
        self.assertFalse(permanent_delete)

    def test_cli_overrides_env(self):
        import os

        os.environ["DRY_RUN"] = "false"
        os.environ["PERMANENT_DELETE"] = "false"
        dry_run, permanent_delete = cleanup.resolve_run_flags(
            cli_dry_run=True,
            cli_permanent_delete=True,
        )
        self.assertTrue(dry_run)
        self.assertTrue(permanent_delete)

    def test_main_defaults_and_cli(self):
        import os
        from unittest.mock import patch

        os.environ["NAVER_ID"] = "secret-id-should-not-print"
        os.environ["NAVER_APP_PASSWORD"] = "secret-pass-should-not-print"

        with patch("cleanup.run", return_value=0) as mocked:
            code = cleanup.main(["--config", "senders.yml"])
        self.assertEqual(code, 0)
        mocked.assert_called_once()
        self.assertTrue(mocked.call_args.kwargs["dry_run"])
        self.assertFalse(mocked.call_args.kwargs["permanent_delete"])

        os.environ["DRY_RUN"] = "false"
        os.environ["PERMANENT_DELETE"] = "true"
        with patch("cleanup.run", return_value=0) as mocked:
            code = cleanup.main(["--config", "senders.yml"])
        self.assertEqual(code, 0)
        self.assertFalse(mocked.call_args.kwargs["dry_run"])
        self.assertTrue(mocked.call_args.kwargs["permanent_delete"])

        with patch("cleanup.run", return_value=0) as mocked:
            code = cleanup.main(["--config", "senders.yml", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertTrue(mocked.call_args.kwargs["dry_run"])
        self.assertTrue(mocked.call_args.kwargs["permanent_delete"])

        os.environ["PERMANENT_DELETE"] = "false"
        with patch("cleanup.run", return_value=0) as mocked:
            code = cleanup.main(["--config", "senders.yml", "--permanent-delete"])
        self.assertEqual(code, 0)
        self.assertFalse(mocked.call_args.kwargs["dry_run"])
        self.assertTrue(mocked.call_args.kwargs["permanent_delete"])

    def test_invalid_permanent_delete_env(self):
        import os

        os.environ["PERMANENT_DELETE"] = "maybe"
        with self.assertRaises(cleanup.ConfigError) as ctx:
            cleanup.resolve_run_flags()
        self.assertIn("PERMANENT_DELETE", str(ctx.exception))


class RecordingIMAP:
    def __init__(self, capabilities=("IMAP4REV1", "UIDPLUS"), trash_count=7):
        self.capabilities = capabilities
        self.commands: list[tuple] = []
        self.selected = None
        self.trash_count = trash_count
        self.debug = 0
        self._uid_ops: list[tuple] = []

    def login(self, user, password):
        self.commands.append(("login",))
        return "OK", [b"Logged in"]

    def capability(self):
        blob = " ".join(self.capabilities).encode("ascii")
        return "OK", [blob]

    def list(self):
        trash = cleanup.encode_modified_utf7("휴지통")
        sent = cleanup.encode_modified_utf7("보낸메일함")
        drafts = cleanup.encode_modified_utf7("임시보관함")
        return "OK", [
            b'(\\HasNoChildren) "/" INBOX',
            f'(\\HasNoChildren \\Trash) "/" "{trash}"'.encode("ascii"),
            f'(\\HasNoChildren \\Sent) "/" "{sent}"'.encode("ascii"),
            f'(\\HasNoChildren \\Drafts) "/" "{drafts}"'.encode("ascii"),
        ]

    def select(self, mailbox, readonly=False):
        self.selected = mailbox
        self.commands.append(("select", mailbox, readonly))
        return "OK", [b"3"]

    def status(self, mailbox, names):
        self.commands.append(("status", mailbox, names))
        return "OK", [f'{mailbox} (MESSAGES {self.trash_count})'.encode("ascii")]

    def uid(self, command, *args):
        self._uid_ops.append((command, args))
        self.commands.append(("uid", command, args))
        if command == "search":
            if self.selected and "INBOX" in str(self.selected):
                return "OK", [b"11 12 13"]
            return "OK", [b""]
        if command == "fetch":
            rows = []
            from email.header import Header

            card_subj = Header("카드 청구 안내", "utf-8").encode()
            band_subj = Header("[현대트랜시스] 투표 안내", "utf-8").encode()
            messages = {
                b"11": (
                    b"From: YBM Family <mail@ybm.co.kr>\r\nSubject: weekly ad\r\n\r\n"
                ),
                b"12": (
                    f"From: YBM Family <mail@ybm.co.kr>\r\nSubject: {card_subj}\r\n\r\n".encode(
                        "ascii"
                    )
                ),
                b"13": (
                    f"From: BAND <noreply@band.us>\r\nSubject: {band_subj}\r\n\r\n".encode(
                        "ascii"
                    )
                ),
            }
            seq = args[0]
            for uid in seq.split(b","):
                body = messages.get(uid)
                if not body:
                    continue
                meta = b"1 (UID " + uid + b" BODY[HEADER.FIELDS (FROM SUBJECT)] {%d}" % len(body)
                rows.append((meta, body))
            rows.append(b")")
            return "OK", rows
        if command in {"copy", "store", "expunge"}:
            return "OK", [b""]
        return "NO", [b""]

    def close(self):
        self.commands.append(("close", self.selected))
        self.selected = None
        return "OK", [b""]

    def logout(self):
        self.commands.append(("logout",))
        return "BYE", [b""]


class PermanentDeleteBehaviorTests(unittest.TestCase):
    def setUp(self):
        import os

        self._saved = {
            key: os.environ.get(key)
            for key in ("NAVER_ID", "NAVER_APP_PASSWORD")
        }
        os.environ["NAVER_ID"] = "secret-id-should-not-print"
        os.environ["NAVER_APP_PASSWORD"] = "secret-pass-should-not-print"

    def tearDown(self):
        import os

        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _run_with_fake(self, fake, dry_run, permanent_delete):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch

        buf = io.StringIO()
        with patch("imaplib.IMAP4_SSL", return_value=fake), redirect_stdout(buf):
            code = cleanup.run(
                Path("senders.yml"),
                dry_run=dry_run,
                permanent_delete=permanent_delete,
            )
        return code, buf.getvalue()

    def _uid_commands(self, fake):
        return [cmd for cmd, _args in fake._uid_ops]

    def test_apply_uid_delete_moves_to_trash(self):
        fake = RecordingIMAP()
        err = cleanup.apply_uid_delete(fake, b"11", "TrashBox", permanent_delete=False)
        self.assertIsNone(err)
        self.assertEqual(self._uid_commands(fake), ["copy", "store", "expunge"])
        copy_args = fake._uid_ops[0][1]
        self.assertEqual(copy_args[0], b"11")
        self.assertIn("TrashBox", copy_args[1])

    def test_apply_uid_delete_permanent_skips_copy(self):
        fake = RecordingIMAP()
        err = cleanup.apply_uid_delete(fake, b"11", "TrashBox", permanent_delete=True)
        self.assertIsNone(err)
        self.assertEqual(self._uid_commands(fake), ["store", "expunge"])
        store_args = fake._uid_ops[0][1]
        self.assertEqual(store_args[1], "+FLAGS.SILENT")
        self.assertEqual(store_args[2], r"(\Deleted)")

    def test_parse_status_messages(self):
        self.assertEqual(
            cleanup.parse_status_messages([b'"Trash" (MESSAGES 12)']),
            12,
        )
        self.assertIsNone(cleanup.parse_status_messages([b"NOPE"]))

    def test_move_to_trash_behavior(self):
        fake = RecordingIMAP(trash_count=7)
        code, out = self._run_with_fake(fake, dry_run=False, permanent_delete=False)
        self.assertEqual(code, 0)
        self.assertIn("휴지통으로 이동", out)
        self.assertIn("휴지통으로 옮겼습니다", out)
        uid_cmds = self._uid_commands(fake)
        self.assertIn("copy", uid_cmds)
        self.assertIn("store", uid_cmds)
        self.assertIn("expunge", uid_cmds)
        copy_ops = [args for cmd, args in fake._uid_ops if cmd == "copy"]
        self.assertEqual(copy_ops[0][0], b"11")
        selected = [c[1] for c in fake.commands if c[0] == "select"]
        self.assertTrue(all("INBOX" in str(m) for m in selected))
        self.assertFalse(any(c[0] == "status" for c in fake.commands))
        self.assertNotIn("secret-id-should-not-print", out)
        self.assertNotIn("secret-pass-should-not-print", out)

    def test_permanent_delete_behavior_and_trash_count(self):
        fake = RecordingIMAP(trash_count=7)
        code, out = self._run_with_fake(fake, dry_run=False, permanent_delete=True)
        self.assertEqual(code, 0)
        self.assertIn("영구 삭제", out)
        uid_cmds = self._uid_commands(fake)
        self.assertNotIn("copy", uid_cmds)
        self.assertIn("store", uid_cmds)
        self.assertIn("expunge", uid_cmds)
        store_ops = [args for cmd, args in fake._uid_ops if cmd == "store"]
        self.assertEqual(store_ops[0][0], b"11")
        selected = [c[1] for c in fake.commands if c[0] == "select"]
        self.assertTrue(selected)
        self.assertTrue(all("INBOX" in str(m) for m in selected))
        status_ops = [c for c in fake.commands if c[0] == "status"]
        self.assertEqual(len(status_ops), 2)
        self.assertIn("휴지통 메일 수(영구 삭제 전): 7통", out)
        self.assertIn("휴지통 메일 수(영구 삭제 후): 7통", out)
        self.assertNotIn("secret-id-should-not-print", out)
        self.assertNotIn("secret-pass-should-not-print", out)

    def test_dry_run_does_not_delete_even_if_permanent_flag_set(self):
        fake = RecordingIMAP()
        code, out = self._run_with_fake(fake, dry_run=True, permanent_delete=True)
        self.assertEqual(code, 0)
        self.assertIn("미리 보기", out)
        uid_cmds = self._uid_commands(fake)
        self.assertNotIn("copy", uid_cmds)
        self.assertNotIn("store", uid_cmds)
        self.assertNotIn("expunge", uid_cmds)
        self.assertFalse(any(c[0] == "status" for c in fake.commands))

    def test_missing_uidplus_aborts_permanent_delete(self):
        fake = RecordingIMAP(capabilities=("IMAP4REV1",))
        code, out = self._run_with_fake(fake, dry_run=False, permanent_delete=True)
        self.assertEqual(code, 1)
        self.assertIn("UID EXPUNGE", out)
        self.assertNotIn("copy", self._uid_commands(fake))
        self.assertNotIn("store", self._uid_commands(fake))
        self.assertNotIn("expunge", self._uid_commands(fake))

    def test_protected_and_subject_keep_not_deleted(self):
        fake = RecordingIMAP()
        code, out = self._run_with_fake(fake, dry_run=False, permanent_delete=True)
        self.assertEqual(code, 0)
        deleted_seqs = [args[0] for cmd, args in fake._uid_ops if cmd in {"store", "expunge"}]
        self.assertEqual(deleted_seqs, [b"11", b"11"])
        self.assertIn("보호 규칙으로 남긴 메일: 2통", out)


if __name__ == "__main__":
    unittest.main()

