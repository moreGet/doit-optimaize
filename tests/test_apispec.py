"""apispec 생성기 회귀 테스트. 외부 의존성 없이 `python3 -m unittest discover tests` 로 돈다."""
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path

TOOL = Path(__file__).parent.parent / "skills/apispec/template/md2html.py"
VOID = {"br", "hr", "meta", "input", "img", "link"}


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.stack, self.broken, self.ids, self.hrefs, self.external = [], [], [], [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag not in VOID:
            self.stack.append(tag)
        if "id" in a:
            self.ids.append(a["id"])
        if tag == "a":
            self.hrefs.append(a.get("href", ""))
        if a.get("src") or (tag == "link" and a.get("href")):
            self.external.append(a)

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()
        else:
            self.broken.append(tag)


class ApiSpec(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def cli(self, *args):
        return subprocess.run([sys.executable, str(TOOL), *map(str, args)],
                              capture_output=True, text=True, encoding="utf-8")

    def build(self, md, *opts):
        src, out = self.dir / "S.md", self.dir / "docs/S.html"
        src.write_bytes(md.encode("utf-8"))
        r = self.cli(src, out, *opts)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.log, self.html = r.stderr, out.read_text(encoding="utf-8")
        self.page = Page(self.html)
        self.assertEqual((self.page.broken, self.page.stack), ([], []), "태그 균형")
        self.assertEqual(len(self.page.ids), len(set(self.page.ids)), "id 중복")
        self.assertEqual(self.page.external, [], "외부 리소스")
        doc = re.search(r'<div class="doc">(.*)</div></main>', self.html, re.S).group(1)
        return re.sub(r'<a class="anchor".*?</a>', "", doc)

    def endpoints(self):
        nav = re.search(r'<aside id="ui-nav">(.*?)</aside>', self.html, re.S).group(1)
        found = re.findall(r'<(?:a class="epitem" href="#([^"]*)"|span class="epitem plain").*?>'
                           r'<span class="epchip[^>]*>(\w+)</span><span class="eppath">(.*?)</span>', nav)
        return [(m, p, slug) for slug, m, p in found]

    def groups(self):
        return re.findall(r'<div class="epgroup">(.*?)</div>', self.html)

    # ── 내용 유실 ──
    def test_list_items_survive(self):
        doc = self.build("1. 토큰\n   ```bash\n   # a\n   ```\n   - 만료\n2. 요청\n3. 확인\n")
        self.assertEqual(doc.count("<ol"), 1)
        for word in ("토큰", "만료", "요청", "확인"):
            self.assertIn(word, doc)
        doc = self.build("  - a\n- b\n")
        self.assertIn("a</li>", doc)
        self.assertIn("b</li>", doc)

    def test_ordered_numbers(self):
        self.assertEqual(self.build("1. 가\n\n2. 나\n\n3. 다\n").count("<ol"), 1)
        doc = self.build("1. 가\n```\nx\n```\n2. 나\n")
        self.assertIn('<ol start="2"><li>나', doc)

    def test_nested_list(self):
        self.assertIn("<ul><li>a<ul><li>b<ul><li>c</li></ul></li></ul></li><li>d</li></ul>",
                      self.build("- a\n  - b\n    - c\n- d\n"))
        self.assertIn("<li>둘<ul><li>안</li></ul></li></ol>", self.build("1. 하나\n2. 둘\n  - 안\n"))

    def test_escaped_pipe(self):
        doc = self.build('| 필드 | 타입 | 필수 |\n|---|---|---|\n| s | `"A" \\| "B"` | Y |\n|| 1 | 2 |\n')
        self.assertIn("<code>&quot;A&quot; | &quot;B&quot;</code></td>", doc)
        self.assertEqual(doc.count("<td"), 6)

    def test_title_ignores_code_comment(self):
        doc = self.build("```bash\n# 토큰 발급\ncurl x\n```\n")
        self.assertIn("<title>S</title>", self.html)
        self.assertIn("# 토큰 발급", doc)

    def test_bom_crlf(self):
        doc = self.build("\ufeff# (주)도잇 API\r\n\r\n## 개요\r\n본문\r\n")
        self.assertIn("<title>(주)도잇 API</title>", self.html)
        self.assertNotIn("\r", doc)

    def test_fences(self):
        doc = self.build("````md\n```json\n{}\n```\n````\n\n~~~sh\n# 주석\n~~~\n")
        self.assertEqual(doc.count("<pre"), 2)
        self.assertNotIn("<h1", doc)
        self.build("```\n열림\n")
        self.assertIn("닫히지 않은", self.log)

    def test_placeholders_in_body(self):
        doc = self.build("`{{TOCDATA}}` `{{CONTENT}}` {{baseUrl}}\n")
        for word in ("{{TOCDATA}}", "{{CONTENT}}", "{{baseUrl}}"):
            self.assertIn(word, doc)

    def test_html_comment_removed(self):
        doc = self.build("앞 <!-- 내부\n메모 --> 뒤\n\n`<!-- 코드 -->`\n\n```\n<!-- 펜스 -->\n```\n")
        self.assertNotIn("메모", doc)
        for word in ("앞", "뒤", "코드", "펜스"):
            self.assertIn(word, doc)

    def test_fence_on_list_marker_line(self):
        doc = self.build("1. ```bash\n   # 토큰 발급\n   ```\n2. 둘\n\n<!-- 비밀 -->\n## 색인\n"
                         "| 메서드 | 경로 |\n|---|---|\n| GET | /a |\n")
        self.assertIn("<title>S</title>", self.html)
        self.assertIn("# 토큰 발급", doc)
        self.assertNotIn("비밀", doc)
        self.assertEqual(self.endpoints(), [("GET", "/a", "")])

    def test_fence_in_nested_list_marker(self):
        for item in ("1. 가\n   - ```bash\n     x\n     ```\n2. 나\n", "- - ```\n    x\n    ```\n"):
            self.build(item + "\n## 결제\n### POST `/pay`\n")
            self.assertEqual([e[:2] for e in self.endpoints()], [("POST", "/pay")])

    def test_contents_section_is_not_toc(self):
        doc = self.build("## Contents\n- 필수\n- 30일 보관\n### GET `/contents`\n")
        self.assertIn("30일 보관", doc)
        self.assertIn("비고", self.build("## 목차\n- [가](#가)\n- 비고: 대외비\n## 가\n"))

    def test_quoted_heading_keeps_anchor_of_body(self):
        doc = self.build("# 요청\n> ## 요청\n> ## 로그인\n\n## 로그인\n")
        self.assertRegex(doc, r'</blockquote><h2 id="로그인"')

    def test_comment_in_quoted_fence(self):
        doc = self.build("> ```xml\n> <!-- 예시 -->\n> <!-- 열림\n> ```\n\n본문 <!-- 비밀 --> 끝\n")
        for word in ("예시", "열림", "본문", "끝"):
            self.assertIn(word, doc)
        self.assertNotIn("비밀", doc)
        self.assertNotIn("비밀", self.build("> ```\n> 닫지 않음\n\n<!-- 비밀 -->\n"))

    def test_comment_swallowing_structure_is_noted(self):
        self.build("<!-- 메모\n## 절\n본문\n```\nA --> B\n```\n")
        self.assertIn("참고: HTML 주석이", self.log)

    def test_wrapped_toc_item(self):
        doc = self.build("## 목차\n- [가](#가) 긴\n  설명 줄\n- [나](#나)\n\n안내\n## 가\n## 나\n")
        self.assertNotIn("설명 줄", doc)
        self.assertIn("안내", doc)

    def test_toc_keeps_other_content(self):
        doc = self.build("## 목차\n- [가](#가)\n  - [나](#나)\n\n대외비 문서\n\n| 버전 |\n|---|\n| 1.0 |\n## 가\n## 나\n")
        self.assertNotIn("<li>", doc)
        self.assertIn("대외비 문서", doc)
        self.assertIn("1.0", doc)
        doc = self.build("## 2. Contents\n### GET `/contents` — 목록\n본문\n")
        self.assertIn("본문", doc)
        self.assertEqual(self.endpoints(), [("GET", "/contents", "get-contents--목록")])

    def test_front_matter(self):
        self.assertNotIn("draft", self.build("---\ntitle: x\ndraft: true\n---\n# T\n본문\n"))
        self.build("---\n# 결제 API\n---\n본문\n")
        self.assertIn("<title>결제 API</title>", self.html)

    def test_number_in_paragraph(self):
        self.assertNotIn("<ol", self.build("시행일은\n2026. 12월이다\n"))

    # ── 앵커와 링크 ──
    def test_duplicate_headings(self):
        self.build("## A\n#### 요청\n## B\n#### 요청\n[둘째](#요청-1)\n")
        self.assertIn("요청-1", self.page.ids)
        self.assertNotIn("죽은", self.log)

    def test_github_slugs(self):
        self.build("## 🚀 시작하기\n## `List<String>` 응답\n## [1.2.0](https://a.io/x) 변경\n"
                   "#### 3.2.6 POST `/a/b` — 승인\n")
        for slug in ("-시작하기", "liststring-응답", "120-변경", "326-post-ab--승인"):
            self.assertIn(slug, self.page.ids)

    def test_links_to_removed_headings(self):
        self.build("# 문서 제목\n## 📋 목차\n- 1부\n  - [끝](#끝)\n## 끝\n[위](#문서-제목) [목차](#-목차)\n")
        self.assertNotIn("죽은", self.log)
        self.assertNotIn("<li>", self.html)

    def test_dead_link_reported(self):
        self.build("[x](#없음)\n")
        self.assertIn("죽은 내부 링크: #없음", self.log)

    def test_ui_id_collision(self):
        self.build("## Search\n## Print\n## Constructor\n## c1\n```\nx\n```\n")

    def test_link_escaping(self):
        doc = self.build('[a](https://x.io/?a=1&b=2) [b](javascript:alert(1)) [c](R(1).md "t") https://y.io/z.\n')
        self.assertIn('href="https://x.io/?a=1&amp;b=2"', doc)
        self.assertNotIn("javascript:", doc)
        self.assertIn('href="../R(1).md"', doc)
        self.assertIn('href="https://y.io/z"', doc)

    def test_no_nested_links(self):
        doc = self.build("[https://a.io/v1](https://a.io/v1) [![B](https://b.io/s.svg)](https://c.io) ![그](x.png)\n")
        self.assertEqual(doc.count("<a "), 3)
        self.assertNotRegex(doc, r"<a [^>]*>[^<]*<a ")

    def test_explicit_anchor(self):
        self.build('<a id="custom"></a>\n### 절\n[x](#custom)\n')
        self.assertNotIn("죽은", self.log)

    def test_explicit_anchor_variants(self):
        self.build('<a id="overview"></a>\n## Overview\n### <a name=\'q\'></a>GET `/q`\n### POST <a id="p"/>`/p`\n'
                   '<a id="s" name="s"></a><a id="s"></a>\n[1](#overview) [2](#q) [3](#s) [4](#p)\n## Base URL\nx\n')
        self.assertEqual(self.log, "")
        self.build("## 색인\n| 메서드 | 경로 | 상세 |\n|---|---|---|\n| GET | /u | [보기](#u-detail) |\n"
                   '## 상세\n<a id="u-detail"></a>\n### 사용자 조회\n')
        self.assertEqual(self.endpoints(), [("GET", "/u", "u-detail")])

    def test_italic_at_end_of_bold(self):
        doc = self.build("**중요** 와 **굵게 *기울임*** 그리고 ~~삭제~~\n")
        self.assertIn("<strong>중요</strong>", doc)
        self.assertIn("<strong>굵게 <em>기울임</em></strong>", doc)
        self.assertIn("<del>삭제</del>", doc)

    def test_bold_at_edge_of_italic(self):
        doc = self.build("**앞** ***주의** 본문*\n\n**뒤** *기울임 **굵게***\n")
        self.assertIn("<strong>앞</strong> <em><strong>주의</strong> 본문</em>", doc)
        self.assertIn("<strong>뒤</strong> <em>기울임 <strong>굵게</strong></em>", doc)

    def test_path_variable_styles_merge(self):
        self.build("## 색인\n| 메서드 | 경로 |\n|---|---|\n| GET | /u/{id} |\n## 상세\n### GET /u/<int:id> 조회\n")
        self.assertEqual([e[:2] for e in self.endpoints()], [("GET", "/u/{id}")])
        self.assertTrue(self.endpoints()[0][2])

    def test_crossed_emphasis_stays_valid(self):
        doc = self.build("<b>a **b</b> c** · ***둘*** · **굵 `x` 게** · ~~지움~~\n\n**가** <b>나</b> ***다*** ~~라~~\n")
        for tag in ("<strong>가</strong>", "<b>나</b>", "<strong><em>다</em></strong>", "<del>라</del>"):
            self.assertIn(tag, doc)

    def test_angle_word_in_heading_label(self):
        self.build("## <id> 규칙\n")
        self.assertIn('<span class="tlabel">&lt;id&gt; 규칙</span>', self.html)

    def test_repeated_symbols_are_fast(self):
        n = 20000
        started = time.monotonic()
        self.build("\n\n".join(["### " + "GET/" * n, "<b>a" * n, "~~a " * n, "**a " * n, "*" * n, "***a " * n, "*a **b " * n]) + "\n")
        self.assertLess(time.monotonic() - started, 10)

    def test_heading_inside_list(self):
        self.build("- 항목\n  ### 소제목\n\n[x](#소제목)\n")
        self.assertNotIn("죽은", self.log)

    def test_raw_html_escaped(self):
        doc = self.build("<script>x</script> <img src=x onerror=y> <Base64 파일> a<br>b <b>c</b> <b>d\n")
        self.assertIn("&lt;script&gt;", doc)
        self.assertIn("a<br>b <b>c</b> &lt;b&gt;d", doc)

    def test_quote_code_ids(self):
        self.assertEqual(self.build("```\nA\n```\n> ```\n> B\n> ```\n").count("<pre"), 2)

    # ── 엔드포인트 패널 ──
    def test_index_table(self):
        self.build("## 색인\n| 범례 | 뜻 |\n|---|---|\n| x | y |\n\n| 메소드 | 경로 | 설명 |\n|---|---|---|\n"
                   "| **인증** | | |\n| POST | `/login` | 로그인 |\n| HEAD | `/f/{id}` | |\n| GET | `/health` | |\n"
                   "## 상세\n### POST `/login`\n먼저 `/health` 를 확인\n### HEAD `/f/:fid`\n")
        self.assertEqual(self.endpoints(), [("POST", "/login", "post-login"),
                                            ("HEAD", "/f/{id}", "head-ffid"), ("GET", "/health", "")])
        self.assertEqual(self.groups(), ["인증"])

    def test_index_split_by_heading(self):
        self.build("## 엔드포인트 목록\n### 주문\n| 메서드 | 경로 |\n|---|---|\n| GET | /o |\n"
                   "```\n# 예\n```\n### 회원\n| 경로 | 메서드 |\n|---|---|\n| /u | GET |\n")
        self.assertEqual([e[:2] for e in self.endpoints()], [("GET", "/o"), ("GET", "/u")])
        self.assertEqual(self.groups(), ["주문", "회원"])

    def test_method_mismatch_not_linked(self):
        self.build("## 색인\n| 메서드 | 경로 |\n|---|---|\n| GET | /o |\n| POST | /o |\n## 상세\n### POST `/o`\n")
        self.assertEqual(self.endpoints(), [("GET", "/o", ""), ("POST", "/o", "post-o")])

    def test_section_without_path_in_title(self):
        self.build("## 색인\n| 메서드 | 경로 |\n|---|---|\n| POST | /sso |\n## 상세\n### SSO 로그인\n`POST /sso` 로 교환\n")
        self.assertEqual(self.endpoints(), [("POST", "/sso", "sso-로그인")])

    def test_heading_styles(self):
        self.build("## GET /a\n### 통계 — `GET /b`\n### [PUT] /c\n### `GET` `/d`\n### GET/HEAD `/e`\n"
                   "### POST `/x/request` · `/cancel`\n")
        self.assertEqual([e[:2] for e in self.endpoints()],
                         [("GET", "/a"), ("GET", "/b"), ("PUT", "/c"), ("GET", "/d"), ("GET", "/e"),
                          ("HEAD", "/e"), ("POST", "/x/request")])

    def test_h2_endpoints(self):
        self.build("## 베이스 URL\nx\n## GET /users — 목록\n## `POST /users`\n## **PUT** /users\n")
        self.assertEqual([e[:2] for e in self.endpoints()], [("GET", "/users"), ("POST", "/users"), ("PUT", "/users")])
        self.assertEqual(self.groups(), ["/users"])

    def test_unread_index_reported(self):
        self.build("## 색인\n| 종류 | 위치 |\n|---|---|\n| GET | /a |\n")
        self.assertIn("읽지 못한 표", self.log)
        self.build("## 색인\n| 메서드 | 경로 |\n|---|---|\n| GET | users |\n")
        self.assertIn("경로를 읽지 못함", self.log)
        self.build("## DB 색인\n| 이름 | 열 |\n|---|---|\n| ix | id |\n")
        self.assertEqual(self.log, "")

    # ── CLI ──
    def test_refuses_to_overwrite_source(self):
        src = self.dir / "S.md"
        src.write_text("# x\n", encoding="utf-8")
        self.assertEqual(self.cli(src, src).returncode, 2)
        self.assertEqual(src.read_text(encoding="utf-8"), "# x\n")

    def test_bad_input(self):
        self.assertEqual(self.cli(self.dir / "none.md", self.dir / "o.html").returncode, 2)
        (self.dir / "c.md").write_bytes("한글".encode("cp949"))
        r = self.cli(self.dir / "c.md", self.dir / "o.html")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_options_inherited_from_output(self):
        self.build("# t\n", "--subtitle", "A & B", "--mark", "X")
        self.build("# t2\n")
        self.assertIn('<div class="blabel">A &amp; B</div>', self.html)
        self.assertIn('<div class="mark">X</div>', self.html)
        self.assertEqual(self.cli(self.dir / "S.md", self.dir / "docs/S.html", "--check").returncode, 0)
        self.build("[r](R.md)\n", "--rel-prefix", "https://git.x/")
        self.assertIn('href="https://git.x/R.md"', self.build("[r](R.md)\n"))
        self.assertIn('href="../R.md"', self.build("[r](R.md)\n", "--rel-prefix", "auto"))
        self.build("# t2\n", "--subtitle", "")
        self.assertIn('<div class="blabel"></div>', self.html)

    def test_too_deep(self):
        (self.dir / "d.md").write_text(">" * 5000 + " x\n", encoding="utf-8")
        r = self.cli(self.dir / "d.md", self.dir / "o.html")
        self.assertNotIn("Traceback", r.stderr)

    def test_check_mode(self):
        self.build("# t\n## 베이스 URL\nx\n### GET `/a`\n")
        src, out = self.dir / "S.md", self.dir / "docs/S.html"
        self.assertEqual(self.cli(src, out, "--check").returncode, 0)
        src.write_text("# t\n## 베이스 URL\ny\n### GET `/a`\n", encoding="utf-8")
        before = out.read_text(encoding="utf-8")
        self.assertEqual(self.cli(src, out, "--check").returncode, 1)
        self.assertEqual(out.read_text(encoding="utf-8"), before)

    def test_base_url_warning(self):
        self.build("### GET `/a`\n")
        self.assertIn("베이스 URL", self.log)
        for ok in ("**Base URL**: https://api.acme.io/v1\n", "## 서버 URL\nx\n"):
            self.build(ok + "### GET `/a`\n```xml\n<todo>1</todo>\n```\n")
            self.assertEqual(self.log, "")

    @unittest.skipUnless(shutil.which("node"), "node 없음")
    def test_script_syntax(self):
        self.build("## </script> 제목\n")
        js = self.dir / "a.js"
        js.write_text(re.findall(r"<script>(.*?)</script>", self.html, re.S)[-1], encoding="utf-8")
        self.assertEqual(subprocess.run(["node", "--check", str(js)]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
