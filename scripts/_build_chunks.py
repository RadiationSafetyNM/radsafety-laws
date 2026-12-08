#!/usr/bin/env python3
"""법령·고시 → 조(條) 단위 RAG 청크(JSONL). 딥리서치 계층청킹 설계 구현.

설계 권위: vault [[방사선안전법령RAG전수조사계획_딥리서치_2026-06]] §3.
- 청크 단위 = 조(條). 긴 조(>MAXCHARS)는 항(①②…)으로 분할하되 조 헤더 context 유지.
- content = 「법령명」 제N조(제목) prefix + 본문 (임베딩 문맥 보강).
- 메타 스키마: law_id·jurisdiction·legal_hierarchy·domain_tag·document_type·associated_*.
- 링크: 조→별표(parsed 별표 md frontmatter delegating_articles) · 조→서식(본문 '별지 제N호서식').
- 임베딩 없음(제공자 미결정 — Voyage/OpenAI/Gemini). content+metadata 레코드까지가 경계.
  다운스트림(radsafety-pwa)이 이 JSONL 을 임베딩→pgvector upsert.

법령(##### 제N조 헤딩)·고시(제N조( 라인시작) 두 구조 모두 처리.

── 조문 판본 (결정 4, 2026-11-20) ──────────────────────────────────────────
행의 단위는 "조문"이 아니라 **조문의 한 판본**이고, 각 행이 자기 시행일을 갖는다.
  effective_from  이 본문이 효력을 갖기 시작하는 날
  effective_to    효력이 끝나는 날(다음 판본 시행일, 배타). None = 열림
법령은 data/laws-effective/ 의 시행일 기준 스냅샷(_collect_eflaw.py)을 시행일 순으로 훑어,
앞 스냅샷과 본문이 같은 조문은 행을 잇고 달라진 조문만 새 행을 만든다.

산출물 둘:
  law_chunk_versions.jsonl  전 판본(현행 + 시행예정 + 지나간 것). 키 = (chunk_id, effective_from).
                            DB 인입의 원천.
  law_chunks.jsonl          기준일(--as-of, 기본 한국 날짜 오늘)에 시행 중인 판본만.
                            chunk_id 가 고유해 평가·검증 도구가 종전대로 읽는다.
  ⚠️ 첫 스냅샷에서 나온 행의 effective_from 은 "그 조문이 처음 시행된 날"이 아니라
     **우리가 가진 가장 이른 스냅샷의 시행일**이다(과거는 소급하지 않는다). "언제부터"로
     보여 주지 말 것 — 뜻이 있는 날짜는 시행예정 행의 effective_from 과 effective_to 뿐이다.
  법령 별표도 판본을 가른다(2026-11-20) — data/attachments-effective/manifest.json
  (_collect_attachments_effective.py 산출)의 판본마다 청크를 만들고 그 시행일·종료일을 붙인다.
  고시 본문도 판본을 가른다(2026-11-21) — data/admin-rules-effective/(_collect_admrul_effective.py,
  admrule-kr 커밋 이력)를 법령과 같은 연쇄로 훑는다. 판본 폴더에 없는 고시만 미러 최신본 1개.
  고시 별표도 판본을 가른다(2026-11-22) — data/attachments-effective/admin-manifest.json
  (_collect_admrul_attachments_effective.py, 지문 = 첨부파일 flSeq).

사용: python3 scripts/_build_chunks.py [--as-of YYYY-MM-DD] [laws] [admin] [parsed] [out.jsonl]
"""
import sys, os, re, json, glob, datetime
from collections import Counter, defaultdict
ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

_argv = sys.argv[1:]
AS_OF = (datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
         .strftime('%Y-%m-%d'))
if '--as-of' in _argv:
    _i = _argv.index('--as-of')
    AS_OF = _argv[_i + 1]
    del _argv[_i:_i + 2]
LAWS = _argv[0] if len(_argv) > 0 else 'data/laws'
ADMIN = _argv[1] if len(_argv) > 1 else 'data/admin-rules'
PARSED = _argv[2] if len(_argv) > 2 else 'data/attachments-parsed'
OUT = _argv[3] if len(_argv) > 3 else 'data/chunks/law_chunks.jsonl'
# 시행일 기준 스냅샷 폴더 — LAWS 옆에 둔다. 없으면 종전대로 미러(LAWS)만 쓴다.
EFFECTIVE = os.environ.get('LAWS_EFFECTIVE',
                           os.path.join(os.path.dirname(LAWS.rstrip('/')) or '.', 'laws-effective'))
# 고시 판본 폴더(_collect_admrul_effective.py, 2026-11-21) — ADMIN 옆. 없으면 미러(ADMIN)만.
ADMIN_EFFECTIVE = os.environ.get('ADMIN_EFFECTIVE',
                                 os.path.join(os.path.dirname(ADMIN.rstrip('/')) or '.', 'admin-rules-effective'))
OUT_VERSIONS = os.path.join(os.path.dirname(OUT), 'law_chunk_versions.jsonl')

MAXCHARS = 1800   # 이보다 긴 조는 항 단위로 분할

JURIS = {'원자력안전위원회': 'NSSC', '질병관리청': 'KDCA', '보건복지부': 'MOHW',
         '식품의약품안전처': 'MFDS', '고용노동부': 'MoEL', '과학기술정보통신부': 'MSIT',
         '국무총리': 'PMO'}
HIER = {'법률': 'Act', '대통령령': 'Decree', '총리령': 'Rule', '보건복지부령': 'Rule',
        '부령': 'Rule', '고시': 'Notification', '예규': 'Notification', '훈령': 'Notification'}
CIRCLED = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'


def split_front_body(path):
    t = open(path, encoding='utf-8').read()
    m = re.match(r'^---\n(.*?)\n---\n?(.*)$', t, re.S)
    return (m.group(1), m.group(2)) if m else ('', t)


def fval(fm, key):
    m = re.search(rf'^{key}:\s*[\'"]?(.+?)[\'"]?\s*$', fm, re.M)
    return m.group(1).strip() if m else ''


def flist_first(fm, key):
    """YAML 리스트 첫 항목 (예: 소관부처:\\n- 보건복지부)."""
    m = re.search(rf'^{key}:\s*\n\s*-\s*[\'"]?(.+?)[\'"]?\s*$', fm, re.M)
    if m:
        return m.group(1).strip()
    return fval(fm, key)


def norm_article(s):
    """'제4조제6항' → '제4조' (조 번호까지만; 조의N 유지)."""
    m = re.match(r'(제\d+조(?:의\d+)?)', s)
    return m.group(1) if m else s


# ── 별표 링크맵: parsed 별표 md frontmatter(parent_law·delegating_articles) → (parent, 제N조) → [md] ──
att_map = defaultdict(list)
# ⚠️ sorted() 필수 — glob 은 파일시스템 순서를 그대로 준다. kimbi(ext4)와 CI(ubuntu)에서
# 순서가 달라져 `associated_attachments` 목록의 **정렬만** 바뀐 diff 가 매 CI 마다 생겼다
# (2026-08-03 첫 실전 CI 에서 11개 청크가 그렇게 바뀌었다 — 내용은 동일). 산출물이
# 결정적이어야 "이번에 진짜 뭐가 바뀌었나"를 diff 로 판별할 수 있다.
for mdp in sorted(glob.glob(os.path.join(PARSED, '*.md'))):
    fm, _ = split_front_body(mdp)
    parent = fval(fm, 'parent_law')
    arts = fval(fm, 'delegating_articles')      # "[제2조제4호]" 형태
    stem = os.path.basename(mdp)[:-3]
    for a in re.findall(r'제\d+조(?:의\d+)?', arts):
        att_map[(parent, a)].append(stem)


def article_chunks_law(body):
    """법령: ##### 제N조 (제목) 헤딩 기준 분할."""
    pat = re.compile(r'^#{3,6}\s*(제\d+조(?:의\d+)?)\s*(?:\(([^)]*)\))?\s*$', re.M)
    return _slice(body, pat)


def article_chunks_admin(body):
    """고시: 미러 형식이 **두 가지**라 헤딩형을 먼저 시도하고 라인시작형으로 폴백한다.

    ⚠️ 2026-07-05 커밋(`dd06c7f`)에서 admrule-kr 이 고시 본문을 `제N조(제목)` 라인시작에서
    법령과 같은 `##### 제N조 (제목)` 헤딩으로 바꿨다. 라인시작 패턴만 보던 구 코드는 그 뒤로
    **조문 0개를 반환**했고, 청크 파일에 남아 있던 고시 375청크는 07-05 이전 산출물이었다
    (3주 넘게 stale). 파싱 실패가 예외가 아니라 빈 결과로 나타나 조용히 지나간 사례다.
    → 아래 `empty_docs` 가드가 같은 침묵을 막는다.
    """
    out = article_chunks_law(body)                      # ① 신형: ##### 제N조
    if out:
        return out
    pat = re.compile(r'^(제\d+조(?:의\d+)?)\(([^)]*)\)', re.M)   # ② 구형: 제N조(
    return _slice(body, pat)


# 부칙 경계 — `## 부칙` 헤딩 또는 `부칙 <제12345호,…>` 줄. 실측(2026-08-04): 43개 문서 중
# 17개가 이 마커를 갖고, **전부 마지막 조 헤딩보다 뒤**에 있다(형식 일관).
SUPPL = re.compile(r'(?m)^(?:#{1,6}\s*부\s*칙\s*$|부\s*칙\s*<)')


def _slice(body, pat):
    """조 헤딩 기준 분할. 마지막 조는 **부칙 앞에서 끊는다.**

    ⚠️ 2026-08-04 수리 — 종전에는 마지막 조의 끝을 `len(body)` 로 잡아 **부칙 전체를
    마지막 조가 삼켰다.** 그 텍스트를 `split_long` 이 항(②③…) 단위로 쪼개는데 부칙마다
    ②③④ 가 다시 나오니 같은 `{law_id}#{art}_{sub}` 가 최대 27번 만들어졌다.
    결과는 두 가지 손상이었다:
      ① `chunk_id` 충돌 569행 — Supabase 는 chunk_id 가 primary key 라 조용히 덮어쓴다.
      ② 라벨 오염 — 「약사법」 제98조(과태료) ② 인데 본문이 *담배사업법 개정문* 인 청크가
         검색 코퍼스에 섞였다(2026-08-01 이후 recall 측정에도 이 노이즈가 들어 있었다).
    부칙은 시행일·경과조치라 조문 검색의 대상이 아니므로 청크에서 제외한다.
    """
    ms = list(pat.finditer(body))
    if not ms:
        return []
    cut = len(body)
    sm = SUPPL.search(body, ms[-1].end())      # 마지막 조 **뒤**의 부칙만 경계로 인정
    if sm:
        cut = sm.start()
    out = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else cut
        art = m.group(1)
        title = (m.group(2) or '').strip()
        text = body[m.end():end].strip()
        out.append((art, title, text))
    return out


HO = re.compile(r'(?m)^\s*(\d+)\\?\.\s')   # 호 마커: 줄 시작 "N." 또는 "N\."(법령 이스케이프)


def _pack_ho(text):
    """호(1. 2. …)를 MAXCHARS 이하로 greedy 패킹 → [(라벨, 조각)]. 호<2 면 []."""
    om = list(HO.finditer(text))
    if len(om) < 2:
        return []
    raw = []
    if om[0].start() > 0:
        head = text[:om[0].start()].strip()
        if head:
            raw.append((None, head))
    for i, m in enumerate(om):
        end = om[i + 1].start() if i + 1 < len(om) else len(text)
        raw.append((m.group(1), text[m.start():end].strip()))
    parts, cur, nums, clen = [], [], [], 0

    def flush():
        if not cur:
            return
        ns = [n for n in nums if n]
        lab = (f'제{ns[0]}호~제{ns[-1]}호' if len(ns) > 1
               else (f'제{ns[0]}호' if ns else ''))
        parts.append((lab, '\n'.join(cur).strip()))

    for num, seg in raw:
        if cur and clen + len(seg) > MAXCHARS:
            flush()
            cur, nums, clen = [], [], 0
        cur.append(seg)
        nums.append(num)
        clen += len(seg)
    flush()
    return parts


def split_long(text):
    """긴 조 분할 — (subunit라벨, 조각) 리스트.
    ① 항(①②…) 있으면 각 항이 한 청크. 오버사이즈 항은 내부 호로 재분할(항+호 라벨).
    ② 항 없고 호만 있으면 호를 MAXCHARS 이하로 패킹.
    ③ 둘 다 없으면 통짜."""
    hm = list(re.finditer(rf'(?:\*\*)?([{CIRCLED}])(?:\*\*)?', text))
    if len(hm) >= 2:
        segs = []
        if hm[0].start() > 0:
            head = text[:hm[0].start()].strip()
            if head:
                segs.append(('', head))
        for i, m in enumerate(hm):
            end = hm[i + 1].start() if i + 1 < len(hm) else len(text)
            segs.append((m.group(1), text[m.start():end].strip()))
        out = []
        for lab, seg in segs:                 # 오버사이즈 항은 호로 재분할
            if len(seg) > MAXCHARS:
                ho = _pack_ho(seg)
                if len(ho) >= 2:
                    out.extend((f'{lab} {hl}'.strip(), hs) for hl, hs in ho)
                    continue
            out.append((lab, seg))
        return out
    ho = _pack_ho(text)
    return ho if ho else [('', text)]


# ── 별표 청킹 (2026-07-31 신설) ────────────────────────────────────────────
# 왜: 별표는 "부칙 같은 형식 조항"이 아니라 **기준·수치가 실제로 사는 곳**이다.
# 지금까지 별표는 조문 청크의 associated_attachments 링크로만 존재해, "선량한도가
# 얼마인가" 같은 질문에 검색이 조문("별표 2와 같다")에서 멈췄다. 별표 자체를 청크로 만든다.
#
# 두 종류가 섞여 있어 단위가 하나로 안 된다(실측 84건):
#   · 서술형 — 본문 중앙값 1,760자. 통째로 1청크가 맞다.
#   · 데이터 테이블형 — 최대 232,030자(핵종별 수천 행). 행 단위로 쪼개야 검색이 닿는다.
# 그래서 MAXCHARS(조문과 동일 기준) 이하면 통짜, 넘으면 표 행 단위로 패킹한다.
# **패킷마다 표 헤더를 반복**해 넣는다 — 안 그러면 `1E+06` 같은 숫자만 남아 무엇의 값인지 잃는다.
#
# HTML 표(pandoc 산출, 84건 중 70건)는 태그가 임베딩 노이즈라 ` | ` 구분 평문으로 편다.
import html as _html

TABLE_RE = re.compile(r'<table.*?</table>', re.S | re.I)
TR_RE = re.compile(r'<tr.*?</tr>', re.S | re.I)
CELL_RE = re.compile(r'<t[dh][^>]*>(.*?)</t[dh]>', re.S | re.I)
# 태그는 글자로 시작하고 한 줄 안에서 닫힌다. 예전 `<[^>]+>` 는 본문의 부등호까지 태그로 보아
# "에너지 < 10 keV … > 20 MeV" 사이를 통째로 지웠다(방사선 가중치 별표, 2026-11-27 보존 검사에서 발견).
TAG_RE = re.compile(r'</?[A-Za-z가-힣!][^>\n]*>')


def _cell(s):
    return re.sub(r'\s+', ' ', _html.unescape(TAG_RE.sub(' ', s))).strip()


def _plain(s):
    return re.sub(r'\n{3,}', '\n\n', _html.unescape(TAG_RE.sub('', s))).strip()


_TBL_TOK = re.compile(r'(<table[^>]*>|</table>)', re.I)


def _unnest(body):
    """표 안에 표가 든 경우 **바깥 표의 껍데기만 벗긴다**(2026-11-27). 한글 별표는 문서 전체를 한 칸짜리 표로
    감싸고 그 안에 진짜 표를 두는 일이 많다(선량한도 별표). 껍데기를 그대로 두면 안쪽 표의 첫 칸 속성(rowspan)을
    바깥 칸의 것으로 잘못 읽어 머리글이 한 칸씩 밀린다."""
    while True:
        toks, depth, start, nested, spans = _TBL_TOK.split(body), 0, None, False, []
        for i, t in enumerate(toks):
            if t.lower().startswith('<table'):
                if depth == 0:
                    start, nested = i, False
                else:
                    nested = True
                depth += 1
            elif t.lower() == '</table>' and depth:
                depth -= 1
                if depth == 0 and nested:
                    spans.append((start, i))
        if not spans:
            return body
        for a, b in spans:
            toks[a] = toks[b] = '\n'
            d = 0
            for i in range(a + 1, b):
                t = toks[i]
                if t.lower().startswith('<table'):
                    d += 1
                elif t.lower() == '</table>':
                    d -= 1
                elif d == 0:                       # 바깥 표에 직접 속한 글 — 행·칸 태그만 지운다
                    toks[i] = re.sub(r'</?t[rdh][^>]*>|</?t(?:body|head)[^>]*>', '\n', t, flags=re.I)
        body = ''.join(toks)


WIDE_COLS = 12         # 열 압축 뒤에도 이보다 넓으면 가로 병합을 되풀이하지 않는다
FILL_MAX = 40          # 병합 칸을 되풀이해 채우는 값의 최대 길이(이름표로 보는 한계)
CELLA_RE = re.compile(r'<t[dh]([^>]*)>(.*?)</t[dh]>', re.S | re.I)
_span = lambda attr, name: int((re.search(name + r'\s*=\s*"?(\d+)', attr, re.I) or [0, 1])[1])


def _grid(tbl):
    """표 → 칸을 다 채운 격자 [[(칸번호, 값)…]…]. **병합 칸(rowspan·colspan)을 풀어 걸친 자리마다 같은 칸을 둔다**(2026-11-27).

    왜: 병합 칸을 그대로 두면 행마다 칸 수가 달라 "이 값이 어느 열의 값인가"를 잃는다.
      · 머리글이 두세 줄인 표(교육 시간표: 신규교육 > 기본교육/직장교육)는 값과 열 제목의 짝이 풀리고,
      · 첫 열이 여러 행에 걸친 표는 조각 경계에서 이름 없는 행이 남는다.
    한글 표는 눈에 안 보이는 잔 열 수십 개 위에 그려진 것이 많다(colspan 19 같은 값) — 그대로 펴면 같은 값이
    수십 번 되풀이된다. 그래서 **어느 행에서도 나뉘지 않는 이웃 열은 하나로 합친다**(_rows 의 열 압축)."""
    grid, carry, cid = [], {}, 0             # carry: 열 번호 → (칸, 아래로 남은 행 수)
    for tr in TR_RE.findall(tbl):
        row, c, cells = [], 0, iter(CELLA_RE.findall(tr))
        while True:
            if c in carry:
                cell, n = carry[c]
                row.append(cell)
                if n > 1:
                    carry[c] = (cell, n - 1)
                else:
                    del carry[c]
                c += 1
                continue
            nxt = next(cells, None)
            if nxt is None:
                later = [k for k in carry if k > c]
                if not later:
                    break
                row += [(None, '')] * (min(later) - c)      # 이월 칸 앞의 빈 자리
                c = min(later)
                continue
            attr, txt = nxt
            cid += 1
            cell, rs = (cid, _cell(txt)), _span(attr, 'rowspan')
            for _ in range(_span(attr, 'colspan')):
                row.append(cell)
                if rs > 1:
                    carry[c] = (cell, rs - 1)
                c += 1
        if any(v for _, v in row):
            grid.append(row)
    return grid


def _rows(tbl):
    grid = _grid(tbl)
    if not grid:
        return []
    width = max(len(r) for r in grid)
    grid = [r + [(None, '')] * (width - len(r)) for r in grid]
    # 열 압축 — 모든 행에서 왼쪽 이웃과 같은 칸인 열은 실제로 나뉜 적이 없는 열이다
    keep = [c for c in range(width) if c == 0 or any(r[c][0] != r[c - 1][0] or r[c][0] is None for r in grid)]
    # 압축하고도 열이 많은 표는 한 <table> 안에 구획마다 열 나눔이 다른 표가 여럿 든 것이다(특수의료장비 품질관리
    # 검사기준: 잔 열 60여 개). 가로로 되풀이해도 열이 맞지 않고 분량만 는다 — 가로 병합은 한 번만 적는다.
    wide = len(keep) > WIDE_COLS
    out, seen_above = [], set()
    for r in grid:
        cells = [r[c] for c in keep]
        if wide:
            cells = [x for n, x in enumerate(cells) if n == 0 or x[0] is None or x[0] != cells[n - 1][0]]
            while cells and not cells[-1][1]:
                cells.pop()
        ids = {i for i, v in cells if v}
        if len(ids) == 1 and all(i in ids or not v for i, v in cells):
            v = next(v for _, v in cells if v)
            if next(iter(ids)) not in seen_above or len(v) <= FILL_MAX:
                out.append(v)                # 표 너비 전체에 걸친 칸(제목·비고) — 한 번만 적는다
            seen_above |= ids
            continue
        line, prev = [], None
        for i, v in cells:
            # 되풀이하는 것은 이름표 같은 짧은 칸뿐 — 긴 칸(설명문)은 처음 한 번만 적고 뒤는 비운다
            again = i is not None and (i == prev or i in seen_above)
            line.append('' if again and len(v) > FILL_MAX else v)
            prev = i
        seen_above |= {i for i, _ in cells if i is not None}
        out.append(' | '.join(line))
    return out


def _plain_tables(s):
    """짧은 별표용 — 표는 행 단위(` | `)로 펴고 나머지는 평문. 전에는 태그만 지워 칸마다 한 줄이 됐다
    (표 있는 별표 84건 중 59건이 값과 열 제목의 짝을 잃고 있었다 — 2026-11-27)."""
    parts, pos = [], 0
    for m in TABLE_RE.finditer(s):
        parts += [_plain(s[pos:m.start()]), '\n'.join(_rows(m.group(0)))]
        pos = m.end()
    parts.append(_plain(s[pos:]))
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(x for x in parts if x)).strip()


def _seg_index(header, lines):
    """표 조각 맨 앞에 붙일 '수록 항목' 색인 — 첫 열(핵종·항목명) 나열.

    값 조회형 별표(핵종별 A1/A2·연간섭취한도 등)는 한 조각에 수십 행이 들어가, 찾는 핵종이
    조각 안에 *있는데도* 신호가 희석돼 검색에서 밀린다(2026-08-01 Q36 I-131 실측: 답이 든
    조각이 @5 밖). 첫 열을 조각 머리에 모아두면 그 항목의 tf 가 오르고 제목 옆에 붙어
    어휘·벡터 양쪽에서 잡히기 쉬워진다. 내용 추가가 아니라 **이미 있는 값의 재배치**다."""
    keys = []
    for ln in lines:
        c = ln.split('|')[0].strip()
        if c and len(c) <= 20 and c not in keys:
            keys.append(c)
    return f'[수록 항목] {", ".join(keys)}' if len(keys) >= 3 else ''


def attachment_segments(body):
    """[(subunit라벨, 조각)] — 표는 행 패킹 + 헤더 반복, 표 밖 텍스트는 그대로."""
    body = _unnest(body)
    if len(_plain(body)) <= MAXCHARS and len(body) <= MAXCHARS * 3:
        return [('', _plain_tables(body))]    # 서술형·짧은 표 → 통짜(표는 행 단위로)
    segs, pos, tidx = [], 0, 0
    for m in TABLE_RE.finditer(body):
        pre = _plain(body[pos:m.start()])
        if pre:
            segs.append(('', pre))
        tidx += 1
        rows = _rows(m.group(0))
        # 머리글 = **처음 나오는 여러 칸짜리 행**(+ 첫 칸이 이어지는 다단 머리글, 최대 4행). 그 앞의 한 칸짜리 행은
        # 표 위에 얹힌 글(제목·일반기준)이다. 전에는 무조건 첫 행을 머리글로 삼아, 과태료·처분기준 별표처럼
        # 표가 긴 「일반기준」 글로 시작하면 그 1,500자가 조각마다 되풀이되고 진짜 열 제목(1차·2차·3차 위반)은
        # 첫 조각에만 남았다 — 조각들이 서로 닮아 검색이 안 되고 금액이 어느 차수인지도 잃었다(2026-11-27).
        h = next((i for i, r in enumerate(rows) if ' | ' in r), None)
        if h is None:
            if rows:
                segs.append(('', '\n'.join(rows)))
            rows = []
        elif h:
            segs.append(('', '\n'.join(rows[:h])))
            rows = rows[h:]
        if rows:
            first = lambda r: r.split(' | ')[0]
            k = 1
            while k < min(4, len(rows) - 1) and ' | ' in rows[k] and (
                    first(rows[k]) == first(rows[k - 1]) or first(rows[k]) == first(rows[k + 1])):
                k += 1
            header, data = '\n'.join(rows[:k]), rows[k:]
            # 표 바로 위의 "(단위: 만원)" 은 표의 일부다 — 머리글에 붙여 조각마다 따라가게 한다.
            # 떼어 두면 금액 행만 든 조각에서 "300" 이 무엇의 300 인지 잃는다(과태료 별표, 2026-11-27).
            above = (segs[-1][1] if segs else '')[-80:] + '\n' + pre[-80:]
            unit = re.findall(r'[(（]\s*단위\s*[:：][^)）\n]{1,30}[)）]', above)
            if unit and unit[-1] not in header:
                header = unit[-1] + '\n' + header
            if not data:                       # 헤더뿐인 표
                segs.append((f'표{tidx}', header))
            def _pack(lines, a, b):
                idx = _seg_index(header, lines)
                body_ = header + '\n' + '\n'.join(lines)
                return (f'표{tidx} 행{a}~{b}', (idx + '\n' + body_) if idx else body_)

            # 색인 길이를 패킹 예산에 포함 — 뒤에 붙이면 조각이 MAXCHARS 를 넘고, 임베딩
            # 단계의 CAP 절단에서 꼬리 행이 잘려 나간다(색인 도입 시 통짜초과 15→32개였다).
            cur, start, clen = [], 1, len(header)
            for i, line in enumerate(data, start=1):
                if cur and clen + len(line) + len(_seg_index(header, cur)) > MAXCHARS:
                    segs.append(_pack(cur, start, i - 1))
                    cur, start, clen = [], i, len(header)
                cur.append(line)
                clen += len(line)
            if cur:
                segs.append(_pack(cur, start, len(data)))
        pos = m.end()
    tail = _plain(body[pos:])
    if tail:
        segs.append(('', tail))
    return segs or [('', _plain_tables(body))]


# ⚠️ 닫는 괄호가 **전각 ］(U+FF3D)** 인 별표가 있다(HWP 원문 그대로). 반각만 받으면 번호
# 추출이 실패해 att_no 가 '별표' 로 뭉치고, 한 법령의 서로 다른 별표 3건이 같은 chunk_id 로
# 충돌한다(2026-08-04 실측: 특수의료장비 품질관리검사기관 규정 별표2·3·4). 양쪽 다 받는다.
ATT_NO_RE = re.compile(r'\\?[\[［]\s*별표\s*(\d+)(?:\s*의\s*(\d+))?\s*\\?[\]］]')


def build_attachment(path, parent_meta):
    """parsed 별표 md 1건 → 청크들. 모법 메타(law_id·소관·위계)를 상속한다."""
    fm, body = split_front_body(path)
    base = os.path.basename(path)[:-3]
    parent = fval(fm, 'parent_law')
    pm = parent_meta.get(parent)
    if not pm:
        # 폴백 — 파싱기가 `parent_law` 를 못 채운 경우가 있다(파일명 괄호 중첩:
        # "…(교육훈련 포함)의 내용…" 처럼 모법명 안에 괄호가 또 있으면 추출이 어긋난다).
        # 파일명에 모법 stem 이 그대로 들어가므로 **가장 긴 일치**로 되찾는다.
        cand = [k for k in parent_meta if k and k in base]
        if cand:
            pm = parent_meta[max(cand, key=len)]
        else:
            att_orphan.append(base)
            return []
    plain = _plain(TABLE_RE.sub(' ', body))
    if len(plain) < 120 and '삭제' in plain:   # "삭제 <2009.4.29>" 뿐 — 벡터 노이즈
        att_deleted[0] += 1
        return []

    title = fval(fm, 'title') or os.path.basename(path)[:-3]
    m = ATT_NO_RE.search(body[:400])
    att_no = ('별표' + str(int(m.group(1))) + (f'의{int(m.group(2))}' if m.group(2) else '')
              if m else '별표')
    arts = list(dict.fromkeys(re.findall(r'제\d+조(?:의\d+)?', fval(fm, 'delegating_articles'))))

    recs = []
    # 라벨 없는 조각(표 사이·표 뒤의 평문)은 sub 가 '' 라 한 별표에서 여러 개 나오면 전부
    # 같은 chunk_id 가 된다(2026-08-04 실측: 의료분야 기술기준 별표1 에서 6개). 두 번째부터
    # `_p2`·`_p3` 를 붙여 가른다 — 첫 조각은 접미 없이 두어 기존 ID 를 보존한다.
    plain_seq = 0
    for sub, seg in attachment_segments(body):
        if not seg.strip():
            continue
        head = f'「{pm["title"]}」 {att_no} {title}'
        if sub:
            head += f' [{sub}]'
        else:
            plain_seq += 1
        suffix = (f'_{sub.replace(" ", "")}' if sub
                  else ('' if plain_seq <= 1 else f'_p{plain_seq}'))
        recs.append({
            'chunk_id': f'{pm["law_id"]}#{att_no}' + suffix,
            # 별표는 아직 판본을 가르지 않는다 — 모법 현행 스냅샷의 시행일을 물려받는다.
            'effective_from': pm['enforce'], 'effective_to': None,
            'content': head + '\n\n' + seg,
            'metadata': {
                'law_id': pm['law_id'], 'law_mst': pm['mst'], 'law_title': pm['title'],
                'jurisdiction': pm['juris'], 'legal_hierarchy': pm['hier'],
                'document_type': 'attachment',
                'article': arts[0] if arts else '',      # 위임 조문(대표)
                'article_title': title, 'subunit': sub,
                'attachment_no': att_no,
                'delegating_articles': arts,             # 조↔별표 양방향의 별표 쪽
                # 파싱 품질 플래그(math_loss·corrected·char_diverge…). 검색·인용 단계에서
                # "이 청크는 파싱 손실 의심" 을 알 수 있어야 하므로 청크까지 끌고 온다.
                'parse_note': fval(fm, 'parse_note'),
                'enforce_date': pm['enforce'], 'promulgate_date': pm['promul'],
                'status': pm['status'],
                'associated_attachments': [], 'referenced_forms': [],
                'source': pm['source'],
            },
        })
    return recs


def build(path, doctype, register=True):
    """문서 1건 → 청크들.

    register=False 는 '현행이 아닌 스냅샷'용이다 — 별표가 상속할 모법 메타(parent_meta)와
    삭제 조 통계를 건드리지 않는다. 스냅샷 파일명은 `<법령>_<종류>@<시행일>_<MST>` 이고,
    별표 링크·모법 메타의 키는 `@` 앞의 기본 stem 이다(미러 파일명과 같다).
    """
    fm, body = split_front_body(path)
    stem = os.path.basename(path)[:-3].split('@')[0]
    if doctype == 'law':
        title = fval(fm, '제목')
        law_id = fval(fm, '법령ID') or fval(fm, '법령MST')
        mst = fval(fm, '법령MST')
        gubun = fval(fm, '법령구분')
        dept = flist_first(fm, '소관부처')
        enforce, promul = fval(fm, '시행일자'), fval(fm, '공포일자')
        status = fval(fm, '상태')
        chunks = article_chunks_law(body)
    else:
        title = fval(fm, '행정규칙명')
        law_id = fval(fm, '행정규칙ID')
        mst = fval(fm, '행정규칙일련번호')
        gubun = fval(fm, '행정규칙종류')
        dept = fval(fm, '소관부처명')
        enforce, promul = fval(fm, '시행일자'), fval(fm, '발령일자')
        status = fval(fm, '제개정구분')
        chunks = article_chunks_admin(body)
    if not chunks:
        # 파싱 실패는 예외가 아니라 '빈 결과'로 나타난다 — 조용히 지나가면 청크가 stale 해진다.
        empty_docs.append(os.path.basename(path))
    source = fval(fm, '출처')
    juris = JURIS.get(dept, dept)
    hier = HIER.get(gubun, gubun)
    # 별표 청크가 모법 메타를 상속하도록 stem 기준으로 보관
    # (parsed 별표의 frontmatter `parent_law` 값 = 모법 md 파일 stem)
    if register:
        parent_meta[stem] = {'law_id': law_id, 'mst': mst, 'title': title, 'juris': juris,
                             'hier': hier, 'enforce': enforce, 'promul': promul,
                             'status': status, 'source': source}

    recs = []
    for art, atitle, text in chunks:
        if not text:
            continue
        # 삭제된 조(내용 0 — 벡터 노이즈) 제외
        if re.match(r'^삭제\s*(&lt;.*?&gt;|<[^>]*>)?\s*$', text):
            if register:
                deleted[0] += 1
            continue
        art_no = norm_article(art)
        atts = att_map.get((stem, art_no), [])
        forms = list(dict.fromkeys(re.findall(r'별지 제\d+호(?:의\d+)?서식', text)))
        # 긴 조는 항→호 순으로 분할(MAXCHARS 이하)
        segs = split_long(text) if len(text) > MAXCHARS else [('', text)]
        for sub, seg in segs:
            head = f'「{title}」 {art}' + (f'({atitle})' if atitle else '')
            if sub:
                head += f' {sub}'
            content = head + '\n\n' + seg
            cid = f'{law_id}#{art}' + (f'_{sub}' if sub else '')
            recs.append({
                'chunk_id': cid,
                'effective_from': enforce, 'effective_to': None,
                'content': content,
                'metadata': {
                    'law_id': law_id, 'law_mst': mst, 'law_title': title,
                    'jurisdiction': juris, 'legal_hierarchy': hier,
                    'document_type': doctype, 'article': art,
                    'article_title': atitle, 'subunit': sub,
                    'enforce_date': enforce, 'promulgate_date': promul,
                    'status': status,
                    'associated_attachments': atts,
                    'referenced_forms': forms,
                    'source': source,
                },
            })
    return recs


# ── 실행 ──
deleted = [0]
empty_docs = []
att_deleted = [0]
att_orphan = []
parent_meta = {}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
allrecs = []


def _snap_key(path):
    """`…@2027-01-01_286119.md` → ('2027-01-01', 286119)"""
    m = re.search(r'@(\d{4}-\d{2}-\d{2})_(\d+)\.md$', path)
    return (m.group(1), int(m.group(2)))


_sq = lambda t: re.sub(r'\s+', '', t)


def versioned(paths, doctype='law'):
    """한 법령(또는 고시)의 스냅샷들(시행일 순) → 조문 판본 행.

    앞 스냅샷과 본문이 같은 조문은 행을 그대로 잇고(새 행 없음), 달라졌거나 새로 생긴 조문만
    그 스냅샷의 시행일을 effective_from 으로 새 행을 만든다. 사라진 조문(삭제, 또는 길어져
    항 단위로 다시 쪼개진 경우)은 그 날짜로 닫는다.
    비교는 공백을 지우고 한다 — 법제처 본문은 판본마다 빈 줄·띄어쓰기가 조금씩 다르다.
    """
    snaps = sorted(paths, key=_snap_key)
    dates = [_snap_key(p)[0] for p in snaps]
    live = [i for i, d in enumerate(dates) if d <= AS_OF]
    cur = live[-1] if live else 0
    if not live:
        no_current.append(os.path.basename(snaps[0]).split('@')[0])
    out, opened = [], {}
    for i, p in enumerate(snaps):
        d = dates[i]
        seen = set()
        for r in build(p, doctype, register=(i == cur)):
            cid = r['chunk_id']
            seen.add(cid)
            o = opened.get(cid)
            if o is not None and _sq(o['content']) == _sq(r['content']):
                continue
            if o is not None:
                o['effective_to'] = d
            r['effective_from'], r['effective_to'] = d, None
            out.append(r)
            opened[cid] = r
        for cid in [c for c in opened if c not in seen]:
            opened.pop(cid)['effective_to'] = d
    return out


# 빈 판본 파일이 하나라도 있으면 멈춘다 — 빈 판본이 '현행'으로 잡히면 그 법령의 조문이 통째로 사라진
# 조각 파일이 만들어지고, 그대로 챗봇 DB 에 들어간다(2026-12-08 원자력안전법 시행규칙 207조각 소실).
_empty = [p for d in (EFFECTIVE, ADMIN_EFFECTIVE) if os.path.isdir(d)
          for p in glob.glob(os.path.join(d, '*@*.md')) if os.path.getsize(p) < 200]
if _empty:
    sys.exit('⛔ 빈 판본 파일 — 수집이 중간에 실패한 흔적이다. 지우고 다시 수집할 것:\n  ' + '\n  '.join(_empty))

no_current, mirror_only = [], []
eff_groups = defaultdict(list)
if os.path.isdir(EFFECTIVE):
    for p in glob.glob(os.path.join(EFFECTIVE, '*@*.md')):
        eff_groups[os.path.basename(p).split('@')[0]].append(p)
mirror_stems = ({fn[:-3] for fn in os.listdir(LAWS) if fn.endswith('.md')}
                if os.path.isdir(LAWS) else set())
for stem in sorted(set(eff_groups) | mirror_stems):
    if stem in eff_groups:
        allrecs.extend(versioned(eff_groups[stem]))
    else:
        # 시행일 기준 스냅샷이 없는 법령 — 종전대로 미러 최신 공포본 1개(시행 전일 수 있다).
        mirror_only.append(stem)
        allrecs.extend(build(os.path.join(LAWS, stem + '.md'), 'law'))
# 고시도 같은 판본 연쇄(2026-11-21). 판본 폴더에 없는 고시만 미러 최신본 1개로.
adm_groups = defaultdict(list)
if os.path.isdir(ADMIN_EFFECTIVE):
    for p in glob.glob(os.path.join(ADMIN_EFFECTIVE, '*@*.md')):
        adm_groups[os.path.basename(p).split('@')[0]].append(p)
admin_stems = ({fn[:-3] for fn in os.listdir(ADMIN) if fn.endswith('.md')}
               if os.path.isdir(ADMIN) else set())
admin_mirror_only = []
for stem in sorted(set(adm_groups) | admin_stems):
    if stem in adm_groups:
        allrecs.extend(versioned(adm_groups[stem], 'admin_rule'))
    else:
        admin_mirror_only.append(stem)
        allrecs.extend(build(os.path.join(ADMIN, stem + '.md'), 'admin_rule'))

# 별표 청크는 모법 메타를 상속하므로 반드시 본문 처리 *뒤에* 돈다.
# 법령 별표 = manifest.json · 고시 별표 = admin-manifest.json (둘 다 시행일 판본). 둘 다 없는 문서만 미러 파싱본.
MANIFEST = os.path.join(os.path.dirname(PARSED), 'attachments-effective', 'manifest.json')
att_versions = json.load(open(MANIFEST, encoding='utf-8')) if os.path.exists(MANIFEST) else []
# 고시 별표 판본(2026-11-22, _collect_admrul_attachments_effective.py) — 같은 행 형식, 같은 처리.
ADMIN_MANIFEST = os.path.join(os.path.dirname(MANIFEST), 'admin-manifest.json')
if os.path.exists(ADMIN_MANIFEST):
    att_versions += json.load(open(ADMIN_MANIFEST, encoding='utf-8'))
att_stems = {v['stem'] for v in att_versions}
for v in att_versions:
    for r in build_attachment(os.path.join(ROOT_DIR, v['md']), parent_meta):
        r['effective_from'], r['effective_to'] = v['effective_from'], v['effective_to']
        allrecs.append(r)
for mdp in sorted(glob.glob(os.path.join(PARSED, '*.md'))):
    if any(mdp.endswith(f'({st}).md') for st in att_stems):
        continue        # 판본 manifest 가 맡은 법령의 별표 — 미러 파싱본은 쓰지 않는다
    allrecs.extend(build_attachment(mdp, parent_meta))

# ── chunk_id 고유성 가드 (2026-08-04 신설) ────────────────────────────────
# chunk_id 는 Supabase `lawbot_chunks` 의 primary key 다. 중복이 섞이면 인입 배치의
# upsert 가 서로를 **조용히 덮어쓴다** — 에러 없이 행이 사라지고, 검색만 나빠진다.
# 부칙 삼킴 버그(§_slice)로 실제 569행이 이 경로로 사라질 뻔했다. 여기서 막는다.
# 산출물을 쓰지 않고 실패시키는 이유: 깨진 청크 파일이 남으면 다음 단계가 그걸 그대로 먹는다.
# 판본 도입(2026-11-20) 뒤로 키가 둘이다: 전 판본은 (chunk_id, effective_from),
# 기준일 현행본은 chunk_id. 둘 다 고유해야 한다.
versions = allrecs
_vdup = {k: n for k, n in Counter((r['chunk_id'], r['effective_from']) for r in versions).items() if n > 1}
if _vdup:
    print(f'⛔ (chunk_id, effective_from) 중복 {len(_vdup)}개 — 산출 없이 중단합니다. 예: {list(_vdup.items())[:5]}')
    sys.exit(1)
_bad = [r['chunk_id'] for r in versions if not re.match(r'\d{4}-\d{2}-\d{2}$', r['effective_from'] or '')]
if _bad:
    print(f'⛔ 시행일 없는 행 {len(_bad)}개 — 산출 없이 중단합니다. 예: {_bad[:5]}')
    sys.exit(1)
allrecs = [r for r in versions
           if r['effective_from'] <= AS_OF and (r['effective_to'] is None or r['effective_to'] > AS_OF)]
_dup = {cid: n for cid, n in Counter(r['chunk_id'] for r in allrecs).items() if n > 1}
if _dup:
    _by_law = Counter(r['metadata']['law_title'] for r in allrecs if r['chunk_id'] in _dup)
    print(f'⛔ chunk_id 중복 {len(_dup)}개 (사본 {sum(_dup.values()) - len(_dup)}행) — '
          f'{OUT} 를 쓰지 않고 중단합니다.')
    print(f'   영향 문서: {dict(_by_law.most_common(8))}')
    print(f'   예: {list(_dup.items())[:5]}')
    sys.exit(1)

with open(OUT, 'w', encoding='utf-8') as f:
    for r in allrecs:
        f.write(json.dumps(r, ensure_ascii=False) + '\n')
with open(OUT_VERSIONS, 'w', encoding='utf-8') as f:
    for r in versions:
        f.write(json.dumps(r, ensure_ascii=False) + '\n')

# ── 통계 ──
by_dt = Counter(r['metadata']['document_type'] for r in allrecs)
by_j = Counter(r['metadata']['jurisdiction'] for r in allrecs)
by_h = Counter(r['metadata']['legal_hierarchy'] for r in allrecs)
w_att = sum(1 for r in allrecs if r['metadata']['associated_attachments'])
w_form = sum(1 for r in allrecs if r['metadata']['referenced_forms'])
split = sum(1 for r in allrecs if r['metadata']['subunit'])
lens = [len(r['content']) for r in allrecs]
avg = sum(lens) // max(len(allrecs), 1)
over = sum(1 for x in lens if x > MAXCHARS + 400)   # 분할 후에도 큰 청크(항/호 없는 통짜)
print(f'청크 {len(allrecs)}개 → {OUT} (기준일 {AS_OF} 현행 · 삭제 조 {deleted[0]}개 · 삭제 별표 {att_deleted[0]}개 제외)')
_up = [r for r in versions if r['effective_from'] > AS_OF]
_closing = [r for r in allrecs if r['effective_to']]
_past = [r for r in versions if r['effective_to'] and r['effective_to'] <= AS_OF]
print(f'  판본 {len(versions)}행 → {OUT_VERSIONS} (현행 {len(allrecs)} · 시행예정 {len(_up)} · 지나간 것 {len(_past)})')
print(f'  현행 중 바뀔 예정인 청크 {len(_closing)}개 · 시행예정일 {len({r["effective_from"] for r in _up})}개 '
      f'· 스냅샷 법령 {len(eff_groups)}건')
if mirror_only:
    print(f'  ⚠️ 시행일 기준 스냅샷 없는 법령 {len(mirror_only)}건 — 미러 최신 공포본 사용(시행 전일 수 있음): {mirror_only[:3]}')
if admin_mirror_only:
    print(f'  ⚠️ 판본 폴더에 없는 고시 {len(admin_mirror_only)}건 — 미러 최신본 사용: {admin_mirror_only[:3]}')
if no_current:
    print(f'  ⛔ 기준일에 시행 중인 스냅샷이 없는 법령 {len(no_current)}건 — _collect_eflaw.py 재실행 필요: {no_current[:3]}')
print(f'  document_type: {dict(by_dt)}')
print(f'  jurisdiction:  {dict(by_j)}')
print(f'  legal_hierarchy: {dict(by_h)}')
print(f'  별표 연결 청크: {w_att} · 서식 참조 청크: {w_form} · 항/호 분할 청크: {split}')
print(f'  평균 content 길이: {avg}자 · 최대 {max(lens)}자 · MAXCHARS+400 초과(통짜) {over}개')
att = [r for r in allrecs if r['metadata']['document_type'] == 'attachment']
srcs = len({r['metadata']['attachment_no'] + r['metadata']['law_title'] for r in att})
print(f'  별표 청크: {len(att)}개 (원본 별표 {srcs}건 · 표 분할 '
      f"{sum(1 for r in att if r['metadata']['subunit'])}개)")
noted = Counter(r['metadata']['parse_note'] for r in att if r['metadata']['parse_note'])
if noted:
    print(f'  파싱 플래그 붙은 별표 청크: {dict(noted)}')

# ── 별표 원본 ↔ 파싱본 짝 검사 ──────────────────────────────────────────────
# 별표 파싱은 LibreOffice 가 필요해 CI 에서 못 돈다(로컬 수동). 그래서 개정으로 새 별표가
# 수집됐는데 파싱본이 없으면 그 별표는 *조용히* 청크에서 빠진다 — 없는 줄도 모른다.
# 여기서 짝을 맞춰 ⛔ 로 알린다(워크플로가 chunks.log 의 ⛔ 를 이슈에 얹는다).
ATT_SRC = os.path.join(os.path.dirname(PARSED) or '.', 'attachments')
src_stems = {os.path.splitext(f)[0] for f in os.listdir(ATT_SRC)
             if f.startswith('[별표]') and f.lower().endswith(('.hwp', '.hwpx'))} \
    if os.path.isdir(ATT_SRC) else set()
parsed_stems = {os.path.basename(p)[:-3] for p in glob.glob(os.path.join(PARSED, '*.md'))}
# 판본 manifest 가 맡은 법령은 미러 원본을 쓰지 않으므로 짝 검사에서 뺀다(manifest 쪽은
# _collect_attachments_effective.py 가 파싱본 누락을 exit 3 으로 막는다).
src_stems = {s for s in src_stems if not any(s.endswith(f'({st})') for st in att_stems)}
unparsed = sorted(src_stems - parsed_stems)
orphaned = sorted(parsed_stems - src_stems)
if unparsed:
    print(f'  ⛔ 파싱본 없는 별표 원본 {len(unparsed)}건 — 청크에서 누락됩니다. '
          f'도구 갖춘 로컬에서 _parse_attachments.py 실행 후 커밋 필요: {unparsed[:3]}')
if orphaned:
    print(f'  ⚠️ 원본 없는 파싱본 {len(orphaned)}건 — 별표가 폐지됐을 수 있습니다: {orphaned[:3]}')
if empty_docs:
    print(f'  ⛔ 조문 0개로 파싱된 문서 {len(empty_docs)}건 — 형식 변경 의심: {empty_docs[:5]}')
if att_orphan:
    print(f'  ⚠️ 모법 미매칭 별표 {len(att_orphan)}건: {att_orphan[:3]}')
