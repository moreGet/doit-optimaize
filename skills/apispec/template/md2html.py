#!/usr/bin/env python3
"""마크다운 API 명세 -> 단독 실행 HTML.

이 변환기와 shell.html 은 apispec 스킬의 **고정 템플릿**이다. 디자인(색 팔레트·레이아웃)과
기능(엔드포인트 패널·목차·검색·스크롤 스파이·코드 복사·테마/톤·인쇄·폭 조절)은 바꾸지 않는다.
프로젝트마다 다른 것은 CLI 옵션(--subtitle / --mark / --rel-prefix)으로만 조정한다.

화면은 세 칸이다:
    좌 = 엔드포인트 목록(메서드 칩 + 경로), 가운데 = 본문, 우 = 목차(문서 구조).
좌측 목록은 (1) 메서드가 들어간 제목과 (2) 마크다운의 엔드포인트 색인 표를 **둘 다** 읽어
병합한다 — 문서마다 둘 중 한쪽만 있는 경우가 많아 한 소스만 보면 패널이 빈 채로 나온다.
본문의 '목차' 섹션은 우측 패널과 중복이므로 HTML 에서는 걷어낸다.

외부 리소스 요청이 하나도 없어야 한다 — 사내망·오프라인·file:// 배포가 전제다.

사용:
    python3 md2html.py <원본.md> <출력.html> [--subtitle "조직 · 서비스"] [--mark API]
    python3 md2html.py <원본.md> <출력.html> ... --check   # 쓰지 않고 검사만(CI 용)

생성할 때마다 문서를 검사해 문제를 stderr 로 알린다. --check 는 HTML 이 마크다운보다 낡았거나
문제가 하나라도 있으면 종료 코드 1 을 낸다.

지원하지 않는 마크다운: 4칸 들여쓰기 코드(펜스를 쓴다), setext 제목(밑줄 제목), <details> 등 원시 HTML 블록,
밑줄 강조(__굵게__ · _기울임_ — 필드 이름과 헷갈려 일부러 글자로 둔다).
"""
from __future__ import annotations  # macOS 기본 python3(3.9)에서도 돌아야 한다

import argparse
import html
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote


def _parse_args(argv: list[str]):
    parser = argparse.ArgumentParser(
        description="마크다운 API 명세를 의존성 없는 단독 실행 HTML 로 변환한다.")
    parser.add_argument("src", type=Path, help="원본 마크다운")
    parser.add_argument("out", type=Path, help="생성할 HTML")
    parser.add_argument("--rel-prefix", default=None,
                        help="원문의 상대 링크에 붙일 접두사. auto 는 원본과 출력의 위치로 계산한다(기본). "
                             "생략하면 기존 출력의 값을 잇는다")
    parser.add_argument("--subtitle", default=None,
                        help="헤더 제목 아래 작게 붙는 라벨 (예: 조직 · 서비스명). 생략하면 기존 출력의 값을 잇는다")
    parser.add_argument("--mark", default=None,
                        help="헤더 좌측 사각 배지 문구 (2~3글자 권장, 기본 API). 생략하면 기존 출력의 값을 잇는다")
    parser.add_argument("--check", action="store_true",
                        help="파일을 쓰지 않고, 출력이 최신인지와 문서 문제를 검사한다")
    return parser.parse_args(argv)


METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
_M = "(?:" + "|".join(METHODS) + ")"

HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
RULE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
ITEM = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])(?:[ \t]+(.*)|[ \t]*)$")
QUOTE = re.compile(r"^ {0,3}>")
DELIM = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")

# 제목 어디에 있든 "메서드 + 경로"를 찾는다. 문서마다 관용구가 다르다:
#   #### 3.2.6 POST `/decrypt/approve` — 결재 승인      (앞쪽)
#   ### 대시보드 통계 — `GET /admin/dashboard/stats`     (뒤쪽)
#   ### GET/HEAD `/files/{id}` · ### [PUT] /c · ### GET https://host/path
EP_IN_HEADING = re.compile(
    r"\b(" + _M + r"(?:\s*[/,·|]\s*" + _M + r"){0,6})\b\]?\s+`?(?:https?://[^/\s`]+)?(/[^\s`,)]*)")
# 본문 제목의 메서드 칩은 "(번호) 메서드 …" 로 시작할 때만 붙인다 — 뒤쪽 메서드까지 칩으로 빼면
# 제목 문장이 끊어진다.
EP_LEADING = re.compile(r"^((?:\d+\.)*\d+(?:-\d+)?\.?)?\s*(?:`(" + _M + r")`|\[(" + _M + r")\]|(" + _M + r"))\s+(.*)$")
# 본문에서 걷어낼 목차 섹션 (우측 패널과 중복)
TOC_HEADING = re.compile(r"^[\W\d_]*(목차|차례|contents|table\s*of\s*contents|toc)\s*$", re.I)
# 좌측 패널의 재료가 되는 엔드포인트 색인 섹션
INDEX_HEADING = re.compile(r"(색인|전체\s*목록|엔드포인트\s*목록|api\s*목록|endpoint\s*index)", re.I)
# 링크로 허용하는 스킴. javascript: 등은 링크를 만들지 않고 글자만 남긴다.
SAFE_SCHEMES = ("http", "https", "mailto", "tel")
CALLOUTS = {"NOTE": "note", "TIP": "note", "IMPORTANT": "warn", "WARNING": "warn", "CAUTION": "err"}


class Context:
    """문서 하나에 하나뿐인 상태. 인용문·목록 안쪽의 중첩 렌더러도 이것을 공유해야
    앵커와 코드 블록 id 가 겹치지 않는다."""

    def __init__(self, rel_prefix: str = ""):
        self.rel_prefix = rel_prefix
        self.code_id = 0
        self.slugs: dict[str, int] = {}
        self.explicit: set[str] = set()    # <a id> 로 직접 단 앵커
        self.unclaimed: set[str] = set()   # 미리 배정했지만 아직 출력하지 않은 앵커
        self.quoting = 0                    # 인용문 안의 제목은 본문 제목의 앵커를 가져가지 않는다
        self.warnings: list[str] = []
        self.notes: list[str] = []          # 알리기만 하고 --check 를 실패시키지 않는다

    def unique(self, base: str) -> str:
        """GitHub 처럼 같은 제목의 두 번째부터 -1, -2 를 붙인다."""
        slug = base
        while slug in self.slugs:
            self.slugs[base] += 1
            slug = f"{base}-{self.slugs[base]}"
        self.slugs[slug] = 0
        return slug


# ── 전처리 ────────────────────────────────────────────────────────────────────
def fence_mask(lines: list[str]) -> list[bool]:
    """각 줄이 코드펜스(여닫는 줄 포함)에 속하는지. 펜스 안의 '# 주석'이나 '| 표 |'를
    문서 구조로 읽으면 제목이 바뀌거나 내용이 사라진다."""
    mask, mark = [], ""
    for line in lines:
        if mark:
            mask.append(True)
            if closes(line, mark):
                mark = ""
            continue
        mark = opens(line, in_list=True)
        mask.append(bool(mark))
    return mask


def opens(line: str, in_list: bool = False) -> str:
    """여는 펜스면 그 기호를 돌려준다. in_list 는 '1. ```bash' 처럼 목록 마커 뒤에서 열린 것도 본다
    — 이것을 놓치면 닫는 펜스를 여는 펜스로 오인해 그 뒤 문서 전체의 판정이 뒤집힌다."""
    if in_list:
        line = re.sub(r"^\s*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)+", "", line)
    m = FENCE.match(line)
    if not m or (m.group(1)[0] == "`" and "`" in m.group(2)):
        return ""
    return m.group(1)


def closes(line: str, mark: str) -> bool:
    t = line.strip()
    return len(t) >= len(mark) and set(t) == {mark[0]}


def unquote_line(line: str) -> tuple[str, bool]:
    """앞의 인용·목록 표시를 벗긴 본문과, 인용 안의 줄인지 여부."""
    m = re.match(r"^\s*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+|>[ \t]?)+", line)
    return (line[m.end():], ">" in m.group(0)) if m else (line, False)


def strip_comments(lines: list[str], notes: list[str]) -> list[str]:
    """펜스·코드 스팬 밖의 HTML 주석을 지운다. GitHub 에서는 안 보이므로 작성자가 모른 채
    내부 메모를 대외 문서로 내보내게 된다."""
    out: list[str] = []
    mark, quoted, inside, began, skipped = "", False, False, 0, False
    last_close = max((i for i, ln in enumerate(lines) if "-->" in ln), default=-1)
    for idx, line in enumerate(lines):
        body, in_quote = unquote_line(line)
        if not inside:
            if mark and quoted and not in_quote:
                mark = ""                    # 인용이 끝나면 그 안의 펜스도 끝난다
            if mark:
                out.append(line)
                if closes(body if quoted else line, mark):
                    mark = ""
                continue
            mark, quoted = opens(body), in_quote
            if mark:
                out.append(line)
                continue
        elif HEADING.match(line) or opens(line):
            skipped = True
        kept, pos, touched = "", 0, inside
        while pos < len(line):
            if inside:
                end = line.find("-->", pos)
                if end < 0:
                    break
                pos, inside = end + 3, False
                if skipped:
                    notes.append(f"HTML 주석이 제목이나 코드펜스를 포함해 {idx - began + 1}줄을 지움 "
                                 f"(의도한 것이 아니면 닫는 --> 를 확인): {lines[began].strip()[:40]}")
                continue
            m = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)|<!--").search(line, pos)
            if not m:
                kept += line[pos:]
                break
            if m.group(0) != "<!--":
                kept += line[pos:m.end()]
                pos = m.end()
                continue
            if "-->" not in line[m.end():] and last_close <= idx:  # 닫히지 않은 주석은 글자로 둔다
                kept += line[pos:]
                break
            kept += line[pos:m.start()]
            pos, inside, touched = m.end(), True, True
            began, skipped = idx, False
        if not touched or kept.strip():
            out.append(kept)
    return out


def headings(lines: list[str]) -> dict[int, tuple[int, str]]:
    """줄 번호 -> (레벨, 원문). 코드펜스 안은 제외한다."""
    found = {}
    for idx, (line, fenced) in enumerate(zip(lines, fence_mask(lines))):
        m = None if fenced else HEADING.match(line)
        if m:
            found[idx] = (len(m.group(1)), m.group(2))
    return found


# ── 인라인 ────────────────────────────────────────────────────────────────────
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
LINK = re.compile(
    r"\[((?:[^\[\]]|\[[^\[\]]*\])*)\]"
    r"\(\s*<?((?:[^\s()<>]|\([^\s()]*\))+)>?(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")


def slugify(text: str) -> str:
    """GitHub 앵커 규칙. 문서 내부 링크(#326-post-...)가 그대로 동작해야 한다."""
    codes: list[str] = []

    def keep(m: re.Match) -> str:
        codes.append(m.group(2))
        return f"\x00{len(codes) - 1}\x00"

    s = CODE_SPAN.sub(keep, text)
    s = LINK.sub(r"\1", s)
    s = re.sub(r"</?[a-zA-Z][^>]*>", "", s)      # 태그는 코드 밖에서만 태그다
    s = re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], s)
    s = re.sub(r"[^\w\s\-\ufe0f\u200d]", "", s.strip().lower())
    return re.sub(r"\s", "-", s)


def plain(text: str) -> str:
    """마크다운 장식을 벗긴 순수 텍스트 (패널 라벨용)."""
    codes: list[str] = []

    def keep(m: re.Match) -> str:
        codes.append(m.group(2).strip())
        return f"\x00{len(codes) - 1}\x00"

    s = CODE_SPAN.sub(keep, text)
    s = LINK.sub(r"\1", s)
    s = re.sub(r"</?(?:br|b|a)\b[^>]*>", "", s, flags=re.I)   # 그 밖의 <단어> 는 본문처럼 글자다
    s = re.sub(r"\*\*([^*]*)\*\*", r"\1", s)
    s = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", s)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], s).strip()


def describe(label: str, spans: list[tuple[int, int]]) -> str:
    """제목에서 메서드·경로·번호를 걷어낸 설명만 남긴다 (패널 툴팁·검색어용).
    'POST /x — 결재 승인' 을 그대로 두면 칩·경로와 같은 말이 세 번 반복된다."""
    s = label
    for start, end in sorted(spans, reverse=True):
        s = s[:start] + s[end:]
    s = re.sub(r"^[\d.\-\s]*", "", s.strip())
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip(" —–-·:|,()")


def common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def norm_path(path: str) -> str:
    """두 소스(제목·색인 표)의 같은 엔드포인트를 맞추기 위한 비교용 정규화.
    경로 변수 이름은 문서마다 다르게 적히므로({id} vs {shareId}) 자리표시자로 접는다."""
    p = path.strip().strip("`").split("?")[0].rstrip("/")
    p = re.sub(r"(?<=/):\w+", "{}", p)
    p = re.sub(r"\{[^}]*\}|<[^>]*>", "{}", p)
    return p.lower()


def expand_alts(path: str) -> list[str]:
    """'/admin/drm/watermark/{print|screen}' 처럼 한 제목에 묶어 쓴 경로를 낱개로 편다.
    안 펴면 색인 표의 개별 항목과 같은 것으로 인식되지 않아 패널에 중복으로 남는다."""
    m = re.search(r"\{([^{}]*\|[^{}]*)\}", path)
    if not m:
        return [path]
    out: list[str] = []
    for alt in m.group(1).split("|"):
        out.extend(expand_alts(path[:m.start()] + alt.strip() + path[m.end():]))
    return out


def resolve_href(href: str, rel_prefix: str) -> str | None:
    """링크 주소를 출력 위치 기준으로 보정한다. 허용하지 않는 스킴이면 None."""
    scheme = re.match(r"^([a-zA-Z][a-zA-Z0-9+.\-]*):", href)
    if scheme:
        return href if scheme.group(1).lower() in SAFE_SCHEMES else None
    return href if href.startswith(("#", "/")) else rel_prefix + href


def inline(text: str, ctx: Context) -> str:
    slots: list[str] = []

    def stash(fragment: str) -> str:
        slots.append(fragment)
        return f"\x00{len(slots) - 1}\x00"

    def restore(s: str) -> str:
        return re.sub(r"\x00(\d+)\x00", lambda m: slots[int(m.group(1))], s)

    # 1) 코드 스팬을 먼저 떼어낸다 — 안쪽은 무조건 이스케이프.
    def code(m: re.Match) -> str:
        body = m.group(2)
        if len(body) > 2 and body[0] == body[-1] == " " and body.strip():
            body = body[1:-1]
        return stash(f"<code>{html.escape(body)}</code>")

    text = CODE_SPAN.sub(code, text)
    text = re.sub(r"\\([!-/:-@\[-`{-~])", lambda m: stash(html.escape(m.group(1))), text)

    # 직접 단 앵커(<a id="x"></a>)는 내부 링크의 도착점으로 살린다.
    def explicit(m: re.Match) -> str:
        name = html.unescape(m.group(1).strip("\"'"))
        if not name or name in ctx.slugs:    # 바로 아래 제목이 이미 같은 앵커를 갖는 경우가 흔하다
            return ""
        ctx.slugs[name] = 0
        ctx.explicit.add(name)
        return stash(f'<span id="{html.escape(name, quote=True)}"></span>')

    text = re.sub(r"""<a\s+(?:id|name)\s*=\s*("[^"<>\x00]*"|'[^'<>\x00]*')"""
                  r"""(?:\s+(?:id|name)\s*=\s*(?:"[^"<>]*"|'[^'<>]*'))?\s*(?:/>|>\s*</a>)""", explicit, text)

    # 2) 링크는 이스케이프 전에 분리한다 — 뒤로 미루면 주소의 & 가 두 번 이스케이프된다.
    #    라벨은 자리에 남겨 강조 등 이후 처리를 그대로 받게 한다.
    def anchor(href: str, label: str) -> str:
        target = resolve_href(html.unescape(restore(href)), ctx.rel_prefix)
        if target is None:
            return label
        attrs = "" if target.startswith("#") else ' target="_blank" rel="noopener"'
        return stash(f'<a href="{html.escape(target, quote=True)}"{attrs}>') + label + stash("</a>")

    def link(m: re.Match) -> str:
        # 라벨 안의 이미지·주소는 글자로 굳힌다 — 링크 안에 링크가 생기면 안 된다.
        label = re.sub("!" + LINK.pattern, r"[그림: \1]", m.group(1))
        label = re.sub(r"https?://[^\s\x00]+", lambda u: stash(html.escape(u.group(0))), label)
        return anchor(m.group(2), label)

    # 이미지는 외부 요청 0건 원칙 때문에 싣지 않고 링크로 바꾼다.
    text = re.sub("(?<!!)" + LINK.pattern, link, text)
    text = re.sub("!" + LINK.pattern, lambda m: anchor(m.group(2), f"[그림: {m.group(1)}]"), text)

    def bare(m: re.Match) -> str:
        url = m.group(1) or m.group(2)
        tail = ""
        while url and (url[-1] in ".,;:!?'\"*_~" or (url[-1] == ")" and url.count(")") > url.count("("))):
            url, tail = url[:-1], url[-1] + tail
        return anchor(url, stash(html.escape(url))) + tail

    text = re.sub(r"<(https?://[^\s<>\x00]+)>|(?<![\w/])(https?://[!-;=?-~]+)", bare, text)

    # 3) 나머지를 통째로 이스케이프한 뒤 허용한 것만 되살린다. 본문에 <Base64 인코딩 파일> 같은
    #    리터럴 꺾쇠가 있어서 무조건 통과시키면 태그로 먹힌다. <b> 는 짝이 맞을 때만 태그다.
    text = html.escape(text, quote=False)
    text = re.sub(r"&lt;br\s*/?&gt;", "<br>", text, flags=re.I)
    text = re.sub(r"&amp;(#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);", r"&\1;", text)
    plain_text = text
    text = re.sub(r"&lt;b&gt;((?:(?!&lt;b&gt;).)*?)&lt;/b&gt;", r"<b>\1</b>", text, flags=re.I)
    bold_only = text

    # 안쪽에 같은 기호를 허용하지 않아야 기호가 수천 번 반복된 줄에서도 느려지지 않는다.
    text = re.sub(r"\*\*\*(?=\S)([^*]+)(?<=\S)\*\*\*", r"<strong><em>\1</em></strong>", text)
    # 기울임 안의 맨 앞·맨 끝이 굵게인 경우: ***가** 나*, *가 **나***
    text = re.sub(r"(?<!\*)\*\*\*(?=\S)([^*]+)(?<=\S)\*\*(?!\*)([^*]+)(?<=\S)\*(?!\*)",
                  r"<em><strong>\1</strong>\2</em>", text)
    text = re.sub(r"(?<![\w*])\*(?=\S)([^*]+)\*\*(?=\S)([^*]+)(?<=\S)\*\*\*(?!\*)",
                  r"<em>\1<strong>\2</strong></em>", text)
    text = re.sub(r"(?<!\*)\*\*(?=\S)((?:(?!\*\*(?!\*)).)+)(?<=\S)\*\*(?!\*)", r"<strong>\1</strong>", text)
    text = re.sub(r"~~(?=\S)((?:(?!~~).)+)(?<=\S)~~", r"<del>\1</del>", text)
    no_italic = text
    text = re.sub(r"(?<![\w*])\*([^*\s](?:[^*\n]*[^*\s])?)\*(?![\w*])", r"<em>\1</em>", text)
    # '<b>a **b</b> c**' 처럼 서식이 엇갈리면 깨진 태그 대신 덜 꾸민 쪽을 쓴다.
    for candidate in (text, no_italic, bold_only):
        result = restore(candidate)
        if nested_well(result):
            return result
    return restore(plain_text)


def nested_well(fragment: str) -> bool:
    stack: list[str] = []
    for close, tag in re.findall(r"<(/?)(a|b|strong|em|del|code|span)\b[^>]*>", fragment):
        if not close:
            stack.append(tag)
        elif not stack or stack.pop() != tag:
            return False
    return not stack


# ── 블록 ─────────────────────────────────────────────────────────────────────
class Renderer:
    def __init__(self, lines: list[str], ctx: Context, collect: bool = True,
                 slug_at: dict[int, str] | None = None, in_item: bool = False):
        self.lines = lines
        self.ctx = ctx
        self.i = 0
        self.out: list[str] = []
        self.toc: list[dict] = []
        self.endpoints: list[dict] = []
        self.heading_paths: list[dict] = []  # 제목에 등장한 경로 토큰 (앵커 되찾기용)
        self.section: dict[int, str] = {}   # 제목 레벨 -> 그 레벨의 최근 섹션명
        self.collect = collect              # 인용문 안쪽 등 중첩 렌더러는 수집하지 않는다
        self.slug_at = slug_at or {}        # 줄 번호 -> 앵커 (본문 렌더러만 받는다)
        self.in_item = in_item              # 목록 항목의 첫 문단은 <p> 로 감싸지 않는다

    def inline(self, text: str) -> str:
        return inline(text, self.ctx)

    def is_table(self, i: int) -> bool:
        line = self.lines[i]
        if line.lstrip().startswith("|"):
            return True
        nxt = self.lines[i + 1] if i + 1 < len(self.lines) else ""
        return "|" in line and "|" in nxt and bool(DELIM.match(nxt))

    def starts_block(self, i: int) -> bool:
        line = self.lines[i]
        return bool(not line.strip() or opens(line) or HEADING.match(line) or RULE.match(line)
                    or QUOTE.match(line) or ITEM.match(line) or self.is_table(i))

    def run(self) -> str:
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if not line.strip():
                self.i += 1
            elif opens(line):
                self.code()
            elif HEADING.match(line):
                self.heading()
            elif RULE.match(line):          # '- - -' 를 목록보다 먼저 본다
                self.out.append('<hr class="rule">')
                self.i += 1
            elif self.is_table(self.i):
                self.table()
            elif QUOTE.match(line):
                self.quote()
            elif ITEM.match(line):
                self.list_block()
            else:
                self.paragraph()
        return "".join(self.out)

    def skip_toc(self) -> bool:
        """목차 제목과 바로 뒤의 내부 링크 줄만 걷어낸다. 그 밖의 내용(안내문·개정 이력)은 남긴다.
        내부 링크가 없으면 목차가 아니라 본문('## Contents' API 등)으로 보고 손대지 않는다."""
        end = self.i + 1
        while end < len(self.lines):
            line = self.lines[end]
            if line.strip() and "](#" not in line:
                # '- 1부' 처럼 하위 항목에만 링크가 있는 묶음 제목은 목차의 일부다
                nxt = self.lines[end + 1] if end + 1 < len(self.lines) else ""
                group = ITEM.match(line) and "](#" in nxt and width(nxt) > width(line)
                # 한 항목이 두 줄로 나뉜 경우의 둘째 줄
                wrapped = (end > self.i + 1 and self.lines[end - 1].strip() and width(line) > 0
                           and not self.starts_block(end))
                if not group and not wrapped:
                    break
            end += 1
        if not "".join(self.lines[self.i + 1:end]).strip():
            return False
        slug = self.slug_at.get(self.i)
        if slug:                             # 이 제목으로 오는 링크는 살려 둔다
            self.ctx.unclaimed.discard(slug)
            self.out.append(f'<span id="{html.escape(slug, quote=True)}"></span>')
        self.i = end
        return True

    def heading(self) -> None:
        m = HEADING.match(self.lines[self.i])
        level, raw = len(m.group(1)), m.group(2)

        label = plain(raw)
        # 본문의 '목차' 섹션은 우측 패널과 중복이라 HTML 에서는 싣지 않는다.
        if self.collect and level <= 3 and TOC_HEADING.match(label) and self.skip_toc():
            return

        slug = self.slug_at.get(self.i, slugify(raw))
        if slug in self.ctx.unclaimed and not self.ctx.quoting:
            self.ctx.unclaimed.discard(slug)
        else:                                # 목록·인용 안의 제목
            slug = self.ctx.unique(slugify(raw))
        slug = html.escape(slug, quote=True)
        self.i += 1

        # "3.2.6 POST `/decrypt/...` — 결재 승인" 형태면 메서드를 칩으로 뽑아낸다.
        m = EP_LEADING.match(raw)
        if m and level >= 2:
            num, method, rest = m.group(1) or "", m.group(2) or m.group(3) or m.group(4), m.group(5)
            prefix = f'<span class="hnum">{num}</span> ' if num else ""
            rendered = prefix + f'<span class="chip m-{method.lower()}">{method}</span> ' + self.inline(rest)
        else:
            rendered = self.inline(raw)

        self.out.append(
            f'<h{level} id="{slug}" class="h{level}">'
            f'<a class="anchor" href="#{slug}" aria-label="이 절 링크">#</a>'
            f"{rendered}</h{level}>"
        )
        if not self.collect:
            return

        if 2 <= level <= 4:
            self.toc.append({"level": level, "slug": slug, "text": label})

        # 좌측 패널 재료. 메서드+경로가 보이면 엔드포인트, 아니면 그룹 제목이 될 섹션이다.
        # h2 는 메서드로 시작할 때만 엔드포인트다 — 'GET /x 등 조회 API' 같은 묶음 제목과 구분한다.
        eps = list(EP_IN_HEADING.finditer(label)) if level >= 3 or re.match(r"(?:[\d.\-]+\s*)?\[?" + _M + r"\b", label) else []
        # 한 제목이 여러 엔드포인트를 묶어 설명하는 관용구가 흔하다:
        #   #### 3.2.4 POST `/x/request-approve` · 3.2.5 `/request-cancel` — 200 OK
        # 뒤쪽은 앞 경로의 꼬리만 적히므로, 제목에 나온 경로 토큰을 전부 모아 두었다가
        # 색인 표의 정식 경로를 여기로 되돌려 연결한다.
        tokens = {norm_path(t): set() for t in re.findall(r"`([^`]+)`", raw) if t.startswith("/")}
        found = []
        for m2 in eps:
            for method in re.findall(_M, m2.group(1)):
                for path in expand_alts(m2.group(2).strip("`")):
                    found.append((method, path))
                    tokens.setdefault(norm_path(path), set()).add(method)
        if tokens:
            self.heading_paths.append({"slug": slug, "tokens": tokens})

        if found:
            desc = describe(label, [m2.span() for m2 in eps])
            group = "" if level == 2 else self.section.get(level - 1) or self.section.get(2) or ""
            for method, path in found:
                self.endpoints.append({
                    "method": method, "path": path, "label": desc, "slug": slug, "group": group,
                })
        else:
            self.section[level] = label
        for deeper in [k for k in self.section if k > level]:
            del self.section[deeper]

    def code(self) -> None:
        opener = self.lines[self.i]
        mark = opens(opener)
        indent = len(opener) - len(opener.lstrip())
        lang = opener.strip()[len(mark):].strip() or "text"
        self.i += 1
        body: list[str] = []
        while self.i < len(self.lines) and not closes(self.lines[self.i], mark):
            row = self.lines[self.i]
            lead = len(row) - len(row.lstrip())
            body.append(row[min(indent, lead):])
            self.i += 1
        if self.i >= len(self.lines):
            self.ctx.warnings.append(f"닫히지 않은 코드펜스: {opener.strip()[:40]}")
        self.i += 1  # 닫는 펜스
        self.ctx.code_id += 1
        text = "\n".join(body)
        self.out.append(
            f'<div class="codewrap">'
            f'<div class="codebar"><span class="lang">{html.escape(lang)}</span>'
            f'<button class="copy" data-code="ui-c{self.ctx.code_id}" type="button">복사</button></div>'
            f'<pre class="code" id="ui-c{self.ctx.code_id}"><code>{html.escape(text)}</code></pre></div>'
        )

    def table(self) -> None:
        rows: list[str] = []
        piped = self.lines[self.i].lstrip().startswith("|")
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if not (line.lstrip().startswith("|") if piped else ("|" in line and line.strip())):
                break
            rows.append(line.strip())
            self.i += 1

        head = cells(rows[0])
        aligns = ["left"] * len(head)
        body_start = 1
        if len(rows) > 1 and DELIM.match(rows[1]):
            for idx, spec in enumerate(cells(rows[1])):
                if idx >= len(aligns):
                    break
                if spec.startswith(":") and spec.endswith(":"):
                    aligns[idx] = "center"
                elif spec.endswith(":"):
                    aligns[idx] = "right"
            body_start = 2

        out = ['<div class="tablewrap"><table><thead><tr>']
        for idx, cell in enumerate(head):
            out.append(f'<th style="text-align:{aligns[idx]}">{self.inline(cell)}</th>')
        out.append("</tr></thead><tbody>")
        for row in rows[body_start:]:
            cs = cells(row)
            if len(cs) > len(head):
                self.ctx.warnings.append(
                    f"표의 칸이 머리글보다 많음({len(cs)} > {len(head)}, 셀 안의 | 는 \\| 로 쓴다): {row[:60]}")
            cs += [""] * (len(head) - len(cs) if len(cs) > 1 else 0)
            out.append("<tr>")
            for idx, cell in enumerate(cs):
                align = aligns[idx] if idx < len(aligns) else "left"
                out.append(f'<td style="text-align:{align}">{self.inline(cell)}</td>')
            out.append("</tr>")
        out.append("</tbody></table></div>")
        self.out.append("".join(out))

    def quote(self) -> None:
        body: list[str] = []
        while self.i < len(self.lines) and QUOTE.match(self.lines[self.i]):
            body.append(re.sub(r"^\s*> ?", "", self.lines[self.i]))
            self.i += 1
        while body and not body[0].strip():
            body.pop(0)
        tone = "note"
        alert = re.match(r"^\[!(\w+)\]\s*$", body[0]) if body else None
        if alert and alert.group(1).upper() in CALLOUTS:
            tone = CALLOUTS[alert.group(1).upper()]
            body.pop(0)
        else:
            text = "\n".join(body)
            if text.startswith("⚠️") or "주의" in text[:40]:
                tone = "warn"
            elif text.startswith("❗") or text.startswith("🚫"):
                tone = "err"
        self.ctx.quoting += 1
        inner = Renderer(body, self.ctx, collect=False).run()
        self.ctx.quoting -= 1
        self.out.append(f'<blockquote class="callout {tone}">{inner}</blockquote>')

    def list_block(self) -> None:
        """같은 들여쓰기의 항목을 한 목록으로 묶는다. 항목에 딸린 줄(이어지는 문단·중첩 목록·
        들여쓴 표와 코드펜스)은 통째로 모아 중첩 렌더러에 넘기므로 어떤 줄도 버려지지 않는다."""
        m = ITEM.match(self.lines[self.i])
        base, marker = width(m.group(1)), m.group(2)
        ordered = marker[0].isdigit()
        kind = "ol" if ordered else "ul"
        start = int(marker[:-1]) if ordered else 1
        items: list[str] = []

        while self.i < len(self.lines):
            m = ITEM.match(self.lines[self.i])
            if (not m or width(m.group(1)) != base or RULE.match(self.lines[self.i])
                    or m.group(2)[0].isdigit() != ordered):
                break
            first = m.group(3) or ""
            offset = base + len(m.group(2)) + 1
            check = re.match(r"^\[([ xX])\]\s+", first)
            if check:
                first = ("☐ " if check.group(1) == " " else "☑ ") + first[check.end():]
            self.i += 1
            body = [first] + self.item_body(base, offset, opens(first, in_list=True))
            items.append(f"<li>{Renderer(body, self.ctx, collect=False, in_item=True).run()}</li>")

        attr = f' start="{start}"' if ordered and start != 1 else ""
        self.out.append(f"<{kind}{attr}>{''.join(items)}</{kind}>")

    def item_body(self, base: int, offset: int, mark: str) -> list[str]:
        body: list[str] = []
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if mark:                         # 항목 안에서 열린 펜스는 닫힐 때까지 항목의 것이다
                body.append(dedent(line, offset))
                if closes(line, mark):
                    mark = ""
                self.i += 1
                continue
            if not line.strip():
                j = self.i
                while j < len(self.lines) and not self.lines[j].strip():
                    j += 1
                nxt = ITEM.match(self.lines[j]) if j < len(self.lines) else None
                if j >= len(self.lines) or (width(self.lines[j]) <= base and not nxt):
                    break
                if nxt and width(nxt.group(1)) <= base:
                    self.i = j               # 빈 줄로 띄운 다음 항목 — 목록을 끊지 않는다
                    break
                body.extend([""] * (j - self.i))
                self.i = j
                continue
            if width(line) <= base and self.starts_block(self.i):
                break
            mark = opens(line, in_list=True)
            body.append(dedent(line, offset))
            self.i += 1
        return body

    def paragraph(self) -> None:
        body: list[str] = []
        first = self.in_item and not self.out
        while self.i < len(self.lines):
            line = self.lines[self.i]
            item = ITEM.match(line)
            # '2026. 12월 적용' 같은 줄이 문단 중간에 오면 목록이 아니다(GitHub 와 같은 규칙).
            prose = item and item.group(2)[0].isdigit() and int(item.group(2)[:-1]) != 1
            if body and not prose and self.starts_block(self.i):
                break
            hard = line.endswith("  ") or line.endswith("\\")
            body.append(line.strip().rstrip("\\") + ("<br>" if hard else ""))
            self.i += 1
        text = re.sub(r"<br>$", "", " ".join(body))
        self.out.append(self.inline(text) if first else f"<p>{self.inline(text)}</p>")


def width(text: str) -> int:
    """앞쪽 들여쓰기 폭. 탭은 4칸으로 센다."""
    lead = text[:len(text) - len(text.lstrip())]
    return len(lead.expandtabs(4))


def dedent(line: str, by: int) -> str:
    body = line.lstrip(" \t")
    return " " * max(0, width(line) - by) + body


def cells(row: str) -> list[str]:
    """표 한 줄을 칸으로 나눈다. GitHub 처럼 \\| 는 구분자가 아니라 글자다."""
    row = re.sub(r"(?<!\\)\|$", "", row.strip())
    row = row[1:] if row.startswith("|") else row
    return [c.strip().replace(r"\|", "|") for c in re.split(r"(?<!\\)\|", row)]


# ── 좌측 패널: 엔드포인트 색인 표 읽기 ────────────────────────────────────────
def scan_index(lines: list[str], warnings: list[str]) -> tuple[list[dict], bool]:
    """'엔드포인트 색인 / 전체 목록' 섹션의 표를 좌측 패널 항목으로 바꾼다.

    제목에 메서드를 적지 않는 문서(섹션은 '## 4. 요청 ID 기반 다운로드', 메서드는 표에만)가
    흔해서, 제목만 훑으면 패널이 비어 버린다."""
    found = headings(lines)
    mask = fence_mask(lines)
    entries: list[dict] = []
    missed = False
    done = -1
    for start in sorted(found):
        level, raw = found[start]
        if start < done or not 2 <= level <= 4 or not INDEX_HEADING.search(plain(raw)):
            continue
        done = next((i for i in sorted(found) if i > start and found[i][0] <= level), len(lines))
        # 연속된 표마다 따로 읽는다 — 하위 제목별로 나뉘거나 앞에 범례 표가 있어도 놓치지 않는다.
        group, block = "", []
        for i in range(start + 1, done + 1):
            if i < done and not mask[i] and "|" in lines[i] and i not in found:
                block.append(lines[i].strip())
                continue
            unread: list[str] = []
            parsed = parse_index_table(block, group, unread)
            warnings.extend(f"색인 행의 경로를 읽지 못함(/ 로 시작해야 한다): {row[:60]}" for row in unread)
            entries.extend(parsed)
            missed |= not parsed and any(re.search(r"\|[\s`*]*" + _M + r"\b", row) for row in block)
            block = []
            if i in found and i < done:
                group = plain(found[i][1])
    return entries, missed


def scan_mentions(lines: list[str], slug_at: dict[int, str]) -> dict[str, tuple[str, str]]:
    """제목에 경로를 안 적은 절('#### 3.1.3 SSO 로그인 (OTT 교환)')을 이어 줄 마지막 수단.
    경로 -> (메서드 또는 '', 앵커).

    절에서 **처음 나온** 경로만 그 절의 것으로 본다. 다른 절이 지나가며 언급한 경로까지 이으면
    엉뚱한 절로 링크된다. 제목에 경로가 있는 절과 색인 섹션은 제외한다."""
    result: dict[str, tuple[str, str]] = {}
    found = headings(lines)
    mask = fence_mask(lines)
    slug, index_level = "", 0
    for i, line in enumerate(lines):
        if i in found:
            level, raw = found[i]
            if index_level and level <= index_level:
                index_level = 0
            if INDEX_HEADING.search(plain(raw)):
                index_level = index_level or level
            has_path = EP_IN_HEADING.search(plain(raw)) or re.search(r"`/[^`]*`", raw)
            slug = "" if level < 3 or index_level or has_path else slug_at.get(i, "")
            continue
        if not slug or mask[i]:
            continue
        m = re.search(r"`(?:(" + _M + r")\s+)?(/[^`\s]*)`", line)
        if m:
            method = m.group(1) or ""
            if not method:
                near = re.search(r"\b" + _M + r"\b", line)
                method = near.group(0) if near else ""
            result.setdefault(norm_path(m.group(2)), (method, slug))
            slug = ""
    return result


def parse_index_table(rows: list[str], default_group: str = "",
                      unread: list[str] | None = None) -> list[dict]:
    if len(rows) < 2:
        return []

    head = [plain(c).lower() for c in cells(rows[0])]

    def find_col(*keys: str) -> int | None:
        for idx, name in enumerate(head):
            if any(k in name for k in keys):
                return idx
        return None

    mi = find_col("메서드", "메소드", "method", "http", "verb")
    pi = find_col("경로", "path", "url", "endpoint", "엔드포인트", "uri")
    li = find_col("설명", "내용", "기능", "description", "name")
    if mi is None or pi is None or mi == pi:
        return []
    if li is None and len(head) - 1 not in (mi, pi):
        li = len(head) - 1

    entries: list[dict] = []
    group = default_group
    for row in rows[1:]:
        if DELIM.match(row):
            continue
        cs = cells(row)
        filled = [plain(c) for c in cs if c]
        # "| **인증** |" 나 "| **인증** | | |" 처럼 한 칸만 찬 줄은 그룹 머리글이다.
        if len(filled) == 1 and filled[0].upper() not in METHODS and not filled[0].startswith("/"):
            group = filled[0]
            continue
        if mi >= len(cs) or pi >= len(cs):
            continue
        methods = [t.upper() for t in re.split(r"[^A-Za-z]+", plain(cs[mi])) if t.upper() in METHODS]
        path_m = re.search(r"(?:https?://[^/\s`]+)?(/[^\s`,]*)", plain(cs[pi]))
        if not methods or not path_m:
            if methods and unread is not None:
                unread.append(row)
            continue
        anchor = re.search(r"\]\(#([^)\s]+)\)", row)
        label = plain(cs[li]) if li is not None and li < len(cs) else ""
        for method in methods:
            for path in expand_alts(path_m.group(1)):
                entries.append({
                    "method": method,
                    "path": path,
                    "label": label,
                    "slug": unquote(anchor.group(1)) if anchor else "",
                    "group": group,
                })
    return entries


def resolve_slug(method: str, path: str, heading_paths: list[dict], taken: set[str],
                 mentions: dict[str, tuple[str, str]]) -> str:
    """정식 경로 하나로 제목을 찾아낸다. 정확히 같은 토큰이 없으면 꼬리 일치로 넓힌다
    ('/cancel' 은 여러 제목에 나오므로, 같은 제목의 다른 토큰과 앞부분이 가장 많이 겹치는 쪽을 고른다).

    메서드를 밝힌 제목은 그 메서드에만 잇는다 — GET /orders 를 POST /orders 절로 보내면 안 된다.
    그 자체로 완전한 엔드포인트인 토큰(`/login`)은 꼬리 일치에 쓰지 않는다 —
    안 막으면 `/auth/sso/login` 이 엉뚱하게 `/login` 절로 끌려간다."""
    n = norm_path(path)
    best_score, best_slug = 0, ""
    for h in heading_paths:
        if n in h["tokens"] and (not h["tokens"][n] or method in h["tokens"][n]):
            return h["slug"]
        for t in h["tokens"]:
            if len(t) > 1 and n != t and n.endswith(t) and t not in taken:
                score = len(t) + max(common_prefix(n, u) for u in h["tokens"])
                if score > best_score:
                    best_score, best_slug = score, h["slug"]
    if best_slug:
        return best_slug
    said, slug = mentions.get(n, ("", ""))
    return slug if said == method else ""   # 메서드 없이 언급만 된 경로는 그 절의 것이라 볼 수 없다


def merge_endpoints(from_index: list[dict], from_headings: list[dict],
                    heading_paths: list[dict], mentions: dict[str, tuple[str, str]],
                    ids: set[str]) -> list[dict]:
    """색인 표를 뼈대로 쓰고(그룹·순서가 문서 저자의 의도다), 표에 없는 제목 엔드포인트를 덧붙인다."""
    by_key = {(e["method"], norm_path(e["path"])): e for e in from_headings}
    taken = {norm_path(e["path"]) for e in from_index + from_headings}

    merged: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for e in from_index:
        key = (e["method"], norm_path(e["path"]))
        if key in seen:
            continue
        seen.add(key)
        item = dict(e)
        if item["slug"] not in ids:          # 링크가 없거나 색인의 링크가 죽어 있으면 직접 찾는다
            src = by_key.get(key)
            if src:
                item["slug"] = src["slug"]
                item["label"] = item["label"] or src["label"]
            else:
                item["slug"] = resolve_slug(e["method"], e["path"], heading_paths, taken, mentions)
        merged.append(item)

    for e in from_headings:
        key = (e["method"], norm_path(e["path"]))
        if key in seen:
            continue
        seen.add(key)
        merged.append(dict(e))

    # 그룹 이름은 문서 전체에서 한 가지 방식이어야 한다 — 색인 표에 그룹 행이 없으면(표만 있는 문서)
    # 표 항목이 통째로 무그룹이 되므로, 제목에서 온 몇 건의 섹션명과 섞지 말고 전부 경로 첫 마디로 묶는다.
    # 한 줄로 100개가 늘어서면 못 읽는다.
    if from_index and not any(e["group"] for e in from_index):
        for e in merged:
            e["group"] = ""
    for e in merged:
        if not e["group"]:
            seg = e["path"].strip("/").split("/")[0]
            e["group"] = "/" + seg if seg else ""
    return merged


def build_epnav(entries: list[dict]) -> str:
    if not entries:
        return ""
    parts = ['<nav id="ui-eplist">']
    current = None
    for e in entries:
        group = e.get("group") or ""
        if group != current:
            current = group
            if group:
                parts.append(f'<div class="epgroup">{html.escape(group)}</div>')
        chip = f'<span class="epchip m-{e["method"].lower()}">{e["method"]}</span>'
        path = f'<span class="eppath">{html.escape(e["path"])}</span>'
        label = e.get("label") or ""
        tip = html.escape(f'{e["method"]} {e["path"]}' + (f" — {label}" if label else ""), quote=True)
        find = html.escape(f'{e["method"]} {e["path"]} {label}', quote=True)
        if e.get("slug"):
            parts.append(
                f'<a class="epitem" href="#{e["slug"]}"'
                f' data-slug="{e["slug"]}" data-find="{find}" title="{tip}">'
                f"{chip}{path}</a>"
            )
        else:
            # 링크할 앵커를 못 찾은 항목도 지운다기보다 남긴다 — 목록에서 빠지면 누락으로 읽힌다.
            parts.append(f'<span class="epitem plain" data-find="{find}" title="{tip}">{chip}{path}</span>')
    parts.append("</nav>")
    return "".join(parts)


def build_toc(toc: list[dict]) -> str:
    if not toc:
        return ""
    parts = ['<nav id="ui-toc">']
    for item in toc:  # slug 는 heading() 에서 이미 이스케이프했다
        parts.append(
            f'<a class="tocitem lv{item["level"]}" href="#{item["slug"]}" data-slug="{item["slug"]}">'
            f'<span class="tlabel">{html.escape(item["text"])}</span></a>'
        )
    parts.append("</nav>")
    return "".join(parts)


def inspect(page: str, lines: list[str], index_missed: bool, endpoints: list[dict]) -> list[str]:
    """사람이 눈으로 놓치는 문제를 생성할 때마다 잡는다."""
    problems: list[str] = []
    prose = "\n".join(ln for ln, fenced in zip(lines, fence_mask(lines)) if not fenced)
    body = re.sub(r"<script>.*?</script>", "", page, flags=re.S)
    ids = [html.unescape(x) for x in re.findall(r'<[a-z][^<>]*? id="([^"]*)"', body)]
    known = set(ids)
    for dup in sorted({x for x in ids if ids.count(x) > 1} if len(known) != len(ids) else []):
        problems.append(f"id 중복: {dup}")
    dead = {html.unescape(h) for h in re.findall(r'href="#([^"]+)"', body)}
    for slug in sorted(d for d in dead if d not in known and unquote(d) not in known):
        problems.append(f"죽은 내부 링크: #{slug}")
    if index_missed:
        problems.append("색인 섹션에 읽지 못한 표가 있음 (머리글에 메서드·경로 열이 필요)")
    if endpoints:
        if not re.search(r"(베이스|기본|서버|base|server|api)[\s_-]*(url|uri|주소)|호스트|\bhosts?\b", prose, re.I):
            problems.append("베이스 URL 섹션이 없음")
    if re.search(r"<(tbd|todo|미정)>", prose, re.I):
        problems.append("자리표시자(<TBD> 등)가 남아 있음")
    return problems


def inherited(out: Path, before: str, default: str) -> str:
    """옵션을 생략하면 기존 HTML 의 값을 잇는다. 생성기를 프로젝트에 두지 않으므로, 옵션을 기억하는
    곳은 산출물뿐이다 — 잇지 않으면 다시 만들 때마다 부제가 조용히 사라진다."""
    if not out.is_file():
        return default
    m = re.search(re.escape(before) + r'([^<>"]*)[<"]', out.read_text(encoding="utf-8", errors="replace"))
    return html.unescape(m.group(1)) if m else default


def convert(src: Path, out: Path, args) -> tuple[str, list[str], list[str], str]:
    md = src.read_text(encoding="utf-8-sig").replace("\x00", "")
    lines = md.split("\n")
    if lines[0].strip() == "---":            # front matter
        end = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---"), 0)
        keys = [ln for ln in lines[1:end] if re.match(r"^[A-Za-z0-9_.\-]+\s*:", ln)]
        if keys and all(ln in keys or re.match(r"^(\s|- |$)", ln) for ln in lines[1:end]):
            lines = lines[end + 1:]

    rel_prefix = args.rel_prefix
    if rel_prefix is None:
        rel_prefix = inherited(out, '<meta name="spec-rel-prefix" content="', "auto")
    if rel_prefix == "auto":
        rel = os.path.relpath(src.resolve().parent, out.resolve().parent).replace(os.sep, "/")
        prefix = "" if rel == "." else rel + "/"
    else:
        prefix = rel_prefix
    ctx = Context(prefix)
    lines = strip_comments(lines, ctx.notes)
    found = headings(lines)
    slug_at = {i: ctx.unique(slugify(found[i][1])) for i in sorted(found)}
    ctx.unclaimed = set(slug_at.values())

    # 최상단 h1 은 헤더 브랜드로 올리고 본문에서는 뺀다(그리로 오는 링크를 위해 앵커는 남긴다).
    title, top = src.stem, ""
    first = next((i for i in sorted(found) if found[i][0] == 1), None)
    if first is not None:
        title = re.sub(r"^[^\w(\[<「『【\"']+", "", plain(found[first][1])).strip() or title
        top = f'<span id="{html.escape(slug_at[first], quote=True)}"></span>'
        ctx.unclaimed.discard(slug_at[first])
        lines[first] = ""

    index_entries, index_missed = scan_index(lines, ctx.warnings)
    renderer = Renderer(lines, ctx, slug_at=slug_at)
    content = top + renderer.run()
    endpoints = merge_endpoints(index_entries, renderer.endpoints, renderer.heading_paths,
                                scan_mentions(lines, slug_at), set(slug_at.values()) | ctx.explicit)

    values = {
        "TITLE": html.escape(title),
        "SUBTITLE": html.escape(inherited(out, '<div class="blabel">', "") if args.subtitle is None else args.subtitle),
        "MARK": html.escape(inherited(out, '<div class="mark">', "API") if args.mark is None else args.mark),
        "RELPREFIX": html.escape(rel_prefix, quote=True),
        "EPNAV": build_epnav(endpoints),
        "TOC": build_toc(renderer.toc),
        "CONTENT": content,
        "TOCDATA": json.dumps([html.unescape(t["slug"]) for t in renderer.toc],
                              ensure_ascii=False).replace("<", "\\u003c"),
    }
    # 한 번에 치환한다 — 차례로 바꾸면 본문에 적힌 {{...}} 예시까지 치환된다.
    tpl = Path(__file__).with_name("shell.html").read_text(encoding="utf-8")
    page = re.sub(r"\{\{(" + "|".join(values) + r")\}\}", lambda m: values[m.group(1)], tpl)

    problems = ctx.warnings + inspect(page, lines, index_missed, endpoints)
    unlinked = sum(1 for e in endpoints if not e["slug"])
    summary = (f"{len(renderer.toc)} toc entries, {len(endpoints)} endpoints "
               f"[색인표 {len(index_entries)} · 제목 {len(renderer.endpoints)} · 상세 절 없음 {unlinked}]")
    return page, problems, ctx.notes, summary


def main() -> int:
    args = _parse_args(sys.argv[1:])
    src, out = args.src, args.out
    if src.resolve() == out.resolve():
        print("오류: 원본과 출력이 같은 파일입니다.", file=sys.stderr)
        return 2
    try:
        page, problems, notes, summary = convert(src, out, args)
    except RecursionError:
        print(f"오류: {src} 의 목록이나 인용 중첩이 너무 깊습니다.", file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        print(f"오류: {src} 가 UTF-8 이 아닙니다. UTF-8 로 저장한 뒤 다시 실행하세요.", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"오류: {e.filename or src} 를 읽을 수 없습니다 ({e.strerror}).", file=sys.stderr)
        return 2

    if args.check:
        current = out.read_text(encoding="utf-8", errors="replace") if out.is_file() else None
        if current != page:
            problems.insert(0, f"{out} 이 없거나 {src} 와 다름 — 같은 옵션으로 다시 생성하세요")
    else:
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            with open(out, "w", encoding="utf-8", newline="\n") as f:
                f.write(page)
        except OSError as e:
            print(f"오류: {out} 에 쓸 수 없습니다 ({e.strerror}).", file=sys.stderr)
            return 2
    for note in notes:
        print(f"참고: {note}", file=sys.stderr)
    for problem in problems:
        print(f"경고: {problem}", file=sys.stderr)
    print(f"{'checked' if args.check else 'wrote'} {out} ({len(page):,} chars, {summary}, 경고 {len(problems)}건)")
    return 1 if args.check and problems else 0


if __name__ == "__main__":
    sys.exit(main())
