#!/usr/bin/env python3
"""네이버 메일 광고 발신자 정리 (IMAP).

로그인 정보(NAVER_ID, NAVER_APP_PASSWORD)는 환경 변수에서만 읽습니다.
값 자체는 로그·출력·예외 메시지에 넣지 않습니다.
메일 본문은 가져오거나 출력하지 않습니다.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import socket
import sys
from email import message_from_bytes
from email.header import decode_header, make_header
from email.utils import parseaddr
from pathlib import Path
from typing import Any

IMAP_HOST = "imap.naver.com"
IMAP_PORT = 993
BATCH_SIZE = 200
SOCKET_TIMEOUT = 60
SHORT_ASCII_MAX = 4

# imaplib 디버그는 LOGIN 줄에 비밀번호가 남을 수 있어 항상 끕니다.
os.environ.pop("IMAPLIB_DEBUG", None)


class ConfigError(Exception):
    pass


def decode_modified_utf7(s: str) -> str:
    """IMAP mailbox names (RFC 3501 modified UTF-7) -> Unicode."""
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        if s[i] == "&":
            j = s.find("-", i + 1)
            if j == -1:
                out.append(s[i:])
                break
            if j == i + 1:
                out.append("&")
            else:
                b64 = s[i + 1 : j].replace(",", "/")
                b64 += "=" * ((4 - len(b64) % 4) % 4)
                try:
                    raw = base64.b64decode(b64)
                    out.append(raw.decode("utf-16-be"))
                except (ValueError, UnicodeDecodeError):
                    out.append(s[i : j + 1])
            i = j + 1
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def encode_modified_utf7(s: str) -> str:
    """Unicode -> IMAP modified UTF-7 (tests / round-trip)."""
    out: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if not buf:
            return
        raw = "".join(buf).encode("utf-16-be")
        b64 = base64.b64encode(raw).decode("ascii").rstrip("=").replace("/", ",")
        out.append("&" + b64 + "-")
        buf.clear()

    for ch in s:
        o = ord(ch)
        if ch == "&":
            flush()
            out.append("&-")
        elif 0x20 <= o <= 0x7E:
            flush()
            out.append(ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:i].rstrip()
    return line.rstrip()


def _parse_scalar(s: str) -> Any:
    s = s.strip()
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if (len(s) >= 2) and (
        (s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")
    ):
        return s[1:-1]
    return s


def load_simple_yaml(text: str) -> Any:
    """Mapping / list of scalars or mappings. Comments allowed. Stdlib only."""
    raw_lines: list[tuple[int, str, int]] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = _strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        raw_lines.append((indent, line.strip(), lineno))

    def parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(raw_lines):
            return None, idx
        indent, content, lineno = raw_lines[idx]
        if indent < min_indent:
            return None, idx
        if content.startswith("- "):
            return parse_list(idx, indent)
        if ":" in content:
            return parse_map(idx, indent)
        raise ConfigError(f"{lineno}번째 줄 YAML을 읽지 못했습니다.")

    def parse_map(idx: int, map_indent: int) -> tuple[dict[str, Any], int]:
        result: dict[str, Any] = {}
        while idx < len(raw_lines):
            indent, content, lineno = raw_lines[idx]
            if indent < map_indent:
                break
            if indent > map_indent:
                raise ConfigError(f"{lineno}번째 줄 들여쓰기가 맞지 않습니다.")
            if content.startswith("- "):
                break
            if ":" not in content:
                raise ConfigError(f"{lineno}번째 줄에 ':' 가 없습니다.")
            key, _, rest = content.partition(":")
            key = key.strip()
            rest = rest.strip()
            idx += 1
            if rest:
                result[key] = _parse_scalar(rest)
                continue
            if idx < len(raw_lines) and raw_lines[idx][0] > map_indent:
                value, idx = parse_block(idx, map_indent + 1)
                result[key] = value
            else:
                result[key] = None
        return result, idx

    def parse_list(idx: int, list_indent: int) -> tuple[list[Any], int]:
        result: list[Any] = []
        while idx < len(raw_lines):
            indent, content, lineno = raw_lines[idx]
            if indent < list_indent:
                break
            if indent > list_indent:
                raise ConfigError(f"{lineno}번째 줄 들여쓰기가 맞지 않습니다.")
            if not content.startswith("- "):
                break
            item = content[2:].strip()
            idx += 1
            if not item:
                if idx < len(raw_lines) and raw_lines[idx][0] > list_indent:
                    value, idx = parse_block(idx, list_indent + 1)
                    result.append(value)
                else:
                    result.append(None)
            elif ":" in item and not item.startswith(("http://", "https://")):
                key, _, rest = item.partition(":")
                key = key.strip()
                rest = rest.strip()
                mapping: dict[str, Any] = {key: _parse_scalar(rest) if rest else None}
                while idx < len(raw_lines) and raw_lines[idx][0] > list_indent:
                    child_indent, child, child_ln = raw_lines[idx]
                    if child.startswith("- "):
                        # nested list under this mapping is unusual at same
                        # extra indent; treat as map fields only.
                        raise ConfigError(f"{child_ln}번째 줄 목록 형식을 확인하세요.")
                    if ":" not in child:
                        raise ConfigError(f"{child_ln}번째 줄에 ':' 가 없습니다.")
                    ckey, _, crest = child.partition(":")
                    ckey = ckey.strip()
                    crest = crest.strip()
                    idx += 1
                    if crest:
                        mapping[ckey] = _parse_scalar(crest)
                    elif idx < len(raw_lines) and raw_lines[idx][0] > child_indent:
                        value, idx = parse_block(idx, child_indent + 1)
                        mapping[ckey] = value
                    else:
                        mapping[ckey] = None
                result.append(mapping)
            else:
                result.append(_parse_scalar(item))
        return result, idx

    if not raw_lines:
        return {}
    value, idx = parse_block(0, raw_lines[0][0])
    if idx != len(raw_lines):
        raise ConfigError("YAML 일부를 읽지 못했습니다.")
    return value if value is not None else {}


def load_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"설정 파일이 없습니다: {path.name}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        import json

        data = json.loads(text)
    else:
        data = load_simple_yaml(text)
    if not isinstance(data, dict):
        raise ConfigError("설정 파일 최상위는 목록이 아니라 항목 모음이어야 합니다.")

    delete_senders = [str(x) for x in (data.get("delete_senders") or []) if str(x).strip()]
    if not delete_senders:
        raise ConfigError("delete_senders 목록이 비어 있습니다.")

    never_delete = [str(x) for x in (data.get("never_delete") or []) if str(x).strip()]
    skip_folders = [str(x) for x in (data.get("skip_folders") or []) if str(x).strip()]
    naver_kw = [str(x) for x in (data.get("naver_security_keywords") or []) if str(x).strip()]

    subject_keep: list[tuple[str, str]] = []
    for item in data.get("subject_keep") or []:
        if isinstance(item, str) and "|" in item:
            left, right = item.split("|", 1)
            if left.strip() and right.strip():
                subject_keep.append((left.strip(), right.strip()))
        elif isinstance(item, dict):
            sender = str(item.get("sender") or "").strip()
            subj = item.get("subject_contains")
            if isinstance(subj, list):
                for one in subj:
                    if sender and str(one).strip():
                        subject_keep.append((sender, str(one).strip()))
            elif sender and str(subj or "").strip():
                subject_keep.append((sender, str(subj).strip()))

    return {
        "delete_senders": delete_senders,
        "never_delete": never_delete,
        "skip_folders": skip_folders,
        "naver_security_keywords": naver_kw,
        "subject_keep": subject_keep,
    }


def parse_bool(value: str | None, default: bool = True, name: str = "DRY_RUN") -> bool:
    if value is None or value == "":
        return default
    v = value.strip().casefold()
    if v in ("1", "true", "t", "yes", "y", "on"):
        return True
    if v in ("0", "false", "f", "no", "n", "off"):
        return False
    raise ConfigError(f"{name} 값은 true 또는 false 여야 합니다.")


def resolve_run_flags(
    cli_dry_run: bool = False,
    cli_permanent_delete: bool = False,
) -> tuple[bool, bool]:
    """CLI flags override env. Manual defaults stay dry_run=true, permanent_delete=false."""
    if cli_dry_run:
        dry_run = True
    else:
        dry_run = parse_bool(os.environ.get("DRY_RUN"), default=True, name="DRY_RUN")

    if cli_permanent_delete:
        permanent_delete = True
    else:
        permanent_delete = parse_bool(
            os.environ.get("PERMANENT_DELETE"),
            default=False,
            name="PERMANENT_DELETE",
        )
    return dry_run, permanent_delete


def decode_mime_header(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    value = value.replace("\r", " ").replace("\n", " ").strip()
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except (ValueError, LookupError, UnicodeError):
        return value


def is_short_ascii_token(pattern: str) -> bool:
    p = pattern.strip()
    return bool(p) and p.isascii() and p.isalnum() and len(p) <= SHORT_ASCII_MAX


def text_has_pattern(pattern: str, text: str) -> bool:
    """Case-insensitive match. Short ASCII tokens use word boundaries."""
    if not pattern or not text:
        return False
    pat = pattern.casefold()
    hay = text.casefold()
    if is_short_ascii_token(pattern):
        return re.search(r"(?<![A-Za-z0-9])" + re.escape(pat) + r"(?![A-Za-z0-9])", hay) is not None
    return pat in hay


def sender_matches(pattern: str, name: str, addr: str) -> bool:
    return text_has_pattern(pattern, name) or text_has_pattern(pattern, addr)


def matched_sender_patterns(name: str, addr: str, patterns: list[str]) -> list[str]:
    return [p for p in patterns if sender_matches(p, name, addr)]


def is_domain_term(term: str) -> bool:
    t = term.strip().lstrip("@").casefold()
    return "." in t and " " not in t


def never_delete_reason(name: str, addr: str, subject: str, cfg: dict[str, Any]) -> str | None:
    blob = f"{name} {addr} {subject}"
    addr_cf = addr.casefold()
    for term in cfg["never_delete"]:
        t = term.strip()
        if not t:
            continue
        if is_domain_term(t):
            domain = t.lstrip("@").casefold()
            if domain in addr_cf:
                return t
        elif text_has_pattern(t, blob):
            return t

    if addr_cf.endswith("@naver.com") or addr_cf.endswith("@navercorp.com"):
        for kw in cfg["naver_security_keywords"]:
            if text_has_pattern(kw, blob):
                return "네이버 보안/계정 안내"
    return None


def subject_keep_reason(name: str, addr: str, subject: str, cfg: dict[str, Any]) -> str | None:
    for sender_pat, subj_pat in cfg["subject_keep"]:
        if sender_matches(sender_pat, name, addr) and text_has_pattern(subj_pat, subject):
            return f"{sender_pat}|{subj_pat}"
    return None


def parse_from_subject(header_bytes: bytes) -> tuple[str, str, str]:
    msg = message_from_bytes(header_bytes)
    from_decoded = decode_mime_header(msg.get("From"))
    subject = decode_mime_header(msg.get("Subject"))
    name, addr = parseaddr(from_decoded)
    return name or "", addr or "", subject or ""


LIST_RE = re.compile(r'^\s*\((?P<flags>.*)\)\s+"(?P<delim>[^"]*)"\s+(?P<name>.+)$')


def parse_list_line(raw: bytes) -> tuple[list[str], str, str] | None:
    s = raw.decode("ascii", "replace").strip()
    s = re.sub(r"^\*\s+LIST\s+", "", s)
    m = LIST_RE.match(s)
    if not m:
        return None
    flags = [f.lstrip("\\") for f in m.group("flags").split() if f]
    name = m.group("name").strip()
    if name.startswith('"') and name.endswith('"'):
        name = name[1:-1].replace('\\"', '"')
    return flags, m.group("delim"), name


def quote_mailbox(raw_name: str) -> str:
    return '"' + raw_name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def folder_should_skip(decoded_name: str, raw_name: str, flags: list[str], skip_folders: list[str]) -> bool:
    flags_cf = {f.casefold() for f in flags}
    if flags_cf & {"noselect", "nonexistent"}:
        return True
    if flags_cf & {"trash", "drafts", "sent"}:
        # \Trash / \Drafts / \Sent 특수함은 통째로 건너뜁니다.
        return True
    names = {decoded_name.casefold().strip(), raw_name.casefold().strip()}
    for skip in skip_folders:
        s = skip.casefold().strip()
        if s and s in names:
            return True
        # "Deleted Messages" 같은 항목이 부분으로 겹치는 경우
        for n in names:
            if s and (n == s or n.endswith("/" + s) or n.endswith("." + s)):
                return True
    return False


STATUS_MESSAGES_RE = re.compile(rb"MESSAGES\s+(\d+)", re.IGNORECASE)


def parse_status_messages(data: list[Any] | None) -> int | None:
    """Parse MESSAGES from an IMAP STATUS response. Read-only helper."""
    if not data:
        return None
    for item in data:
        blob: bytes | None = None
        if isinstance(item, (bytes, bytearray)):
            blob = bytes(item)
        elif isinstance(item, str):
            blob = item.encode("utf-8", "replace")
        elif isinstance(item, tuple) and item:
            first = item[0]
            if isinstance(first, (bytes, bytearray)):
                blob = bytes(first)
            elif isinstance(first, str):
                blob = first.encode("utf-8", "replace")
        if not blob:
            continue
        m = STATUS_MESSAGES_RE.search(blob)
        if m:
            return int(m.group(1))
    return None


def read_mailbox_message_count(imap: Any, raw_name: str) -> int | None:
    """Read-only STATUS (MESSAGES). Does not SELECT or modify the mailbox."""
    try:
        typ, data = imap.status(quote_mailbox(raw_name), "(MESSAGES)")
    except Exception:
        return None
    if typ != "OK":
        return None
    return parse_status_messages(data)


def apply_uid_delete(
    imap: Any,
    seq: bytes,
    trash_raw: str | None,
    permanent_delete: bool,
) -> str | None:
    """Delete matched UIDs. Returns an error message, or None on success.

    permanent_delete=False: UID COPY to Trash, then STORE \\Deleted and UID EXPUNGE.
    permanent_delete=True: skip COPY; STORE \\Deleted and UID EXPUNGE only.
    """
    if not permanent_delete:
        if not trash_raw:
            return "휴지통 메일함을 찾지 못해, 영구 삭제를 막기 위해 실제 삭제를 중단합니다."
        typ, _ = imap.uid("copy", seq, quote_mailbox(trash_raw))
        if typ != "OK":
            return "휴지통으로 복사하지 못해 삭제를 중단합니다."
    typ, _ = imap.uid("store", seq, "+FLAGS.SILENT", r"(\Deleted)")
    if typ != "OK":
        return "삭제 표시에 실패했습니다."
    typ, _ = imap.uid("expunge", seq)
    if typ != "OK":
        return "원래 메일함에서 지우기(UID EXPUNGE)에 실패했습니다. 표시만 된 메일이 있을 수 있습니다."
    return None


def extract_uid(payload: bytes) -> str | None:
    m = re.search(rb"UID\s+(\d+)", payload, re.IGNORECASE)
    if not m:
        return None
    return m.group(1).decode("ascii")


def iter_fetch_headers(data: list[Any]):
    """Yield (uid, header_bytes) from a UID FETCH HEADER response."""
    i = 0
    while i < len(data):
        item = data[i]
        if item is None:
            i += 1
            continue
        if isinstance(item, tuple) and len(item) >= 2:
            meta = item[0] if isinstance(item[0], (bytes, bytearray)) else b""
            body = item[1] if isinstance(item[1], (bytes, bytearray)) else b""
            uid = extract_uid(meta) or extract_uid(body)
            if uid:
                yield uid, bytes(body)
            i += 1
            continue
        if isinstance(item, (bytes, bytearray)):
            uid = extract_uid(bytes(item))
            if uid and i + 1 < len(data) and isinstance(data[i + 1], (bytes, bytearray, tuple)):
                nxt = data[i + 1]
                if isinstance(nxt, tuple):
                    body = nxt[1] if len(nxt) >= 2 else b""
                else:
                    body = nxt
                if isinstance(body, (bytes, bytearray)):
                    yield uid, bytes(body)
                    i += 2
                    continue
            i += 1
            continue
        i += 1


def log(msg: str) -> None:
    print(msg, flush=True)


def summarize(counts: dict[str, int]) -> None:
    if not counts:
        log("  (해당 없음)")
        return
    for key in sorted(counts, key=lambda k: (-counts[k], k.casefold())):
        log(f"  {key}: {counts[key]}통")


def run(config_path: Path, dry_run: bool, permanent_delete: bool = False) -> int:
    cfg = load_config(config_path)
    user = os.environ.get("NAVER_ID", "").strip()
    password = os.environ.get("NAVER_APP_PASSWORD", "").strip()
    if not user or not password:
        log("NAVER_ID 또는 NAVER_APP_PASSWORD 환경 변수가 없습니다.")
        log("GitHub Secrets에 두 값을 넣은 뒤 다시 실행해 주세요.")
        return 2
    if "@" in user:
        # 아이디만 쓰도록 정리합니다. 값은 출력하지 않습니다.
        local, _, domain = user.partition("@")
        if domain.casefold() in {"naver.com", "navercorp.com"} and local:
            user = local

    if dry_run:
        mode = "미리 보기 (실제 삭제 안 함)"
    elif permanent_delete:
        mode = "실제 삭제 (영구 삭제)"
    else:
        mode = "실제 삭제 (휴지통으로 이동)"
    log(f"모드: {mode}")
    if dry_run and permanent_delete:
        log("permanent_delete=true 이지만 미리 보기이므로 메일은 지우지 않습니다.")
    log(f"삭제 대상 발신자 {len(cfg['delete_senders'])}개, 보호 규칙 {len(cfg['never_delete'])}개")

    socket.setdefaulttimeout(SOCKET_TIMEOUT)

    import imaplib

    imaplib.Debug = 0
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    imap.debug = 0
    try:
        try:
            imap.login(user, password)
        except imaplib.IMAP4.error:
            log("로그인에 실패했습니다. IMAP/SMTP 사용함 설정과 애플리케이션 비밀번호를 확인해 주세요.")
            return 1
        log("로그인 성공")

        typ, cap_data = imap.capability()
        cap_blob = b" ".join(x for x in (cap_data or []) if isinstance(x, (bytes, bytearray)))
        caps = {c.upper() for c in cap_blob.decode("ascii", "replace").split()}
        # imap.capabilities 도 함께 확인
        for c in getattr(imap, "capabilities", ()) or ():
            if isinstance(c, bytes):
                caps.add(c.decode("ascii", "replace").upper())
            else:
                caps.add(str(c).upper())
        has_uidplus = "UIDPLUS" in caps
        if not has_uidplus and not dry_run:
            log("이 서버가 UID EXPUNGE를 지원하지 않아, 다른 메일을 건드리지 않도록 실제 삭제를 중단합니다.")
            log("미리 보기(dry_run=true)는 가능합니다.")
            return 1

        typ, data = imap.list()
        if typ != "OK" or not data:
            log("메일함 목록을 가져오지 못했습니다.")
            return 1

        folders: list[tuple[str, str, list[str]]] = []
        for raw in data:
            if not isinstance(raw, (bytes, bytearray)):
                continue
            parsed = parse_list_line(bytes(raw))
            if not parsed:
                continue
            flags, _delim, raw_name = parsed
            decoded = decode_modified_utf7(raw_name)
            folders.append((raw_name, decoded, flags))

        trash_raw = None
        for raw_name, decoded, flags in folders:
            if "trash" in {f.casefold() for f in flags}:
                trash_raw = raw_name
                break
        if trash_raw is None:
            for raw_name, decoded, flags in folders:
                if decoded.strip().casefold() in {"deleted messages", "휴지통", "trash"}:
                    trash_raw = raw_name
                    break
        if trash_raw is None and not dry_run and not permanent_delete:
            log("휴지통 메일함을 찾지 못해, 영구 삭제를 막기 위해 실제 삭제를 중단합니다.")
            return 1

        trash_count_before: int | None = None
        if not dry_run and permanent_delete:
            if trash_raw is None:
                log("휴지통 메일함을 찾지 못해, 영구 삭제 전후 휴지통 메일 수를 확인할 수 없습니다.")
            else:
                trash_count_before = read_mailbox_message_count(imap, trash_raw)
                if trash_count_before is None:
                    log("휴지통 메일 수(영구 삭제 전)를 읽지 못했습니다. 휴지통은 변경하지 않습니다.")
                else:
                    log(f"휴지통 메일 수(영구 삭제 전): {trash_count_before}통")

        log(f"메일함 {len(folders)}개:")
        selected: list[tuple[str, str]] = []
        for raw_name, decoded, flags in folders:
            skip = folder_should_skip(decoded, raw_name, flags, cfg["skip_folders"])
            mark = "건너뜀" if skip else "검색"
            log(f"  [{mark}] {decoded}")
            if not skip:
                selected.append((raw_name, decoded))

        per_sender: dict[str, int] = {}
        per_guard: dict[str, int] = {}
        per_keep: dict[str, int] = {}
        total_scanned = 0
        total_delete = 0
        total_protected = 0
        total_kept = 0

        for raw_name, decoded in selected:
            try:
                typ, sel_data = imap.select(quote_mailbox(raw_name), readonly=dry_run)
            except imaplib.IMAP4.error:
                log(f"[{decoded}] 열기에 실패해 건너뜁니다.")
                continue
            if typ != "OK":
                log(f"[{decoded}] 열기에 실패해 건너뜁니다.")
                continue

            typ, uid_data = imap.uid("search", None, "ALL")
            if typ != "OK":
                log(f"[{decoded}] 검색에 실패해 건너뜁니다.")
                imap.close()
                continue
            uids = (uid_data[0] or b"").split() if uid_data else []
            log(f"[{decoded}] {len(uids)}통 검사 중...")

            to_delete: list[bytes] = []
            for start in range(0, len(uids), BATCH_SIZE):
                batch = uids[start : start + BATCH_SIZE]
                if not batch:
                    continue
                seq = b",".join(batch)
                typ, fetched = imap.uid(
                    "fetch",
                    seq,
                    "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])",
                )
                if typ != "OK" or not fetched:
                    log(f"  [{decoded}] {start + 1}번째 묶음 헤더를 가져오지 못했습니다.")
                    continue
                for uid, header_bytes in iter_fetch_headers(fetched):
                    total_scanned += 1
                    try:
                        name, addr, subject = parse_from_subject(header_bytes)
                    except Exception:
                        continue
                    hits = matched_sender_patterns(name, addr, cfg["delete_senders"])
                    if not hits:
                        continue
                    guard = never_delete_reason(name, addr, subject, cfg)
                    if guard:
                        total_protected += 1
                        per_guard[guard] = per_guard.get(guard, 0) + 1
                        continue
                    keep = subject_keep_reason(name, addr, subject, cfg)
                    if keep:
                        total_kept += 1
                        per_keep[keep] = per_keep.get(keep, 0) + 1
                        continue
                    to_delete.append(uid.encode("ascii"))
                    total_delete += 1
                    # 대표 패턴 하나에만 집계 (가장 긴 일치)
                    label = max(hits, key=len)
                    per_sender[label] = per_sender.get(label, 0) + 1

            if to_delete and not dry_run:
                for i in range(0, len(to_delete), BATCH_SIZE):
                    chunk = to_delete[i : i + BATCH_SIZE]
                    seq = b",".join(chunk)
                    err = apply_uid_delete(imap, seq, trash_raw, permanent_delete)
                    if err:
                        log(f"[{decoded}] {err}")
                        imap.close()
                        return 1
                if permanent_delete:
                    log(f"[{decoded}] {len(to_delete)}통을 영구 삭제했습니다.")
                else:
                    log(f"[{decoded}] {len(to_delete)}통을 휴지통으로 옮겼습니다.")
            elif to_delete:
                log(f"[{decoded}] 삭제 예정 {len(to_delete)}통 (미리 보기)")
            else:
                log(f"[{decoded}] 삭제 대상 없음")

            try:
                imap.close()
            except imaplib.IMAP4.error:
                pass

        if not dry_run and permanent_delete and trash_raw is not None:
            trash_count_after = read_mailbox_message_count(imap, trash_raw)
            if trash_count_after is None:
                log("휴지통 메일 수(영구 삭제 후)를 읽지 못했습니다. 휴지통은 변경하지 않습니다.")
            else:
                log(f"휴지통 메일 수(영구 삭제 후): {trash_count_after}통")
                if trash_count_before is not None:
                    log(f"휴지통 메일 수 변화: {trash_count_before}통 -> {trash_count_after}통")

        log("")
        log("===== 결과 요약 =====")
        log(f"검사한 메일: {total_scanned}통")
        log(f"{'삭제 예정' if dry_run else '삭제한 메일'}: {total_delete}통")
        log(f"보호 규칙으로 남긴 메일: {total_protected}통")
        log(f"제목 예외로 남긴 메일: {total_kept}통")
        log("발신자별 건수:")
        summarize(per_sender)
        if per_guard:
            log("보호 규칙별 건수:")
            summarize(per_guard)
        if per_keep:
            log("제목 예외별 건수:")
            summarize(per_keep)
        if dry_run:
            log("미리 보기만 했습니다. 실제로 지우려면 dry_run=false 로 실행하세요.")
            log("실제 삭제 기본값은 휴지통으로 이동입니다. 영구 삭제는 permanent_delete=true 일 때만 합니다.")
        elif permanent_delete:
            log("해당 메일만 영구 삭제했습니다. 휴지통 메일함은 검색하거나 비우지 않았습니다.")
        else:
            log("해당 메일만 휴지통으로 옮겼습니다. 휴지통을 통째로 비우지 않았습니다.")
        return 0
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="네이버 메일 광고 발신자 정리")
    parser.add_argument(
        "--config",
        default=os.environ.get("CONFIG_PATH", "senders.yml"),
        help="발신자 목록 파일 (기본: senders.yml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="미리 보기만 (환경 변수 DRY_RUN보다 우선)",
    )
    parser.add_argument(
        "--permanent-delete",
        action="store_true",
        help="영구 삭제 (기본값 false, 환경 변수 PERMANENT_DELETE보다 우선)",
    )
    args = parser.parse_args(argv)

    # 수동 실행 기본값은 미리 보기 + 영구 삭제 끔.
    # 예약 실행은 워크플로에서 DRY_RUN=true, PERMANENT_DELETE=false 로 고정합니다.
    try:
        dry_run, permanent_delete = resolve_run_flags(
            cli_dry_run=args.dry_run,
            cli_permanent_delete=args.permanent_delete,
        )
        return run(
            Path(args.config),
            dry_run=dry_run,
            permanent_delete=permanent_delete,
        )
    except ConfigError as exc:
        log(str(exc))
        return 2


if __name__ == "__main__":
    sys.exit(main())
