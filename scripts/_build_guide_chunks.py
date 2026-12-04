#!/usr/bin/env python3
"""수검 가이드 전사본(data/guides/kins-2022/pages) → 점검 항목 단위 청크 (2026-11-27).
+ KINS 이용자지원간행물(data/guides/pubs/*) → 절 단위 청크 (2026-12-03, pub_rows).

산출 = data/chunks/guide_chunks.jsonl. 법령 청크(law_chunk_versions.jsonl)와 **섞지 않는다** — 지침은
구속력이 없는 실무 안내라 자료 등급(document_type=guide)으로 따로 검색한다.
쪼개는 단위: 편(Part) > 장(Ⅰ~Ⅳ) > 절(숫자 제목) > 소절(가. 나. · 그 밖의 제목). 한 절이 길면 '○' 항목 경계에서 나눈다.
제목 깊이는 '#' 개수가 아니라 글 모양으로 정한다(전사한 묶음마다 '#' 깊이가 달랐다).
"""
import glob, json, os, re, sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
PAGES = f'{ROOT}/data/guides/kins-2022/pages'
OUT = f'{ROOT}/data/chunks/guide_chunks.jsonl'
GUIDE = '방사선분야 정기검사 수검 가이드(2022년 개정)'
PARTS = [(9, 41, 'Part 1 RI등 허가사용자 정기검사'), (45, 60, 'Part 2 업무대행자 정기검사'),
         (63, 75, 'Part 3 방사성물질등 포장 및 운반 정기검사')]
MAX, MIN = 1600, 200
ROMAN = re.compile(r'^(Ⅰ|Ⅱ|Ⅲ|Ⅳ|IV|III|II|I)\s+(\S.*)$')
NUM = re.compile(r'^(\d{1,2})\s+([가-힣].*)$')
SUB = re.compile(r'^([가-하])\.\s+(\S.*점검사항.*)$')
CITE = re.compile(r'(원자력안전법\s*시행령|원자력안전법\s*시행규칙|원자력안전법|시행령|시행규칙|법|영|규칙)[\]」\s]*제\s?(\d+)조(의\s?\d+)?')


def law_of(n):
    n = re.sub(r'\s', '', n)
    if '시행령' in n or n == '영':
        return '원자력안전법 시행령'
    if '시행규칙' in n or n == '규칙':
        return '원자력안전법 시행규칙'
    return '원자력안전법'


def cites(text, bare=False):
    """지침이 인용한 조문. 「법/영/규칙」 약칭은 원자력안전법 계열로 본다(이 문서의 용례).
    bare: 행정처분 기준 장은 "제53조(…)" 처럼 법 이름 없이 적는다 — 원자력안전법 조문이다."""
    got = []
    if bare:
        for m in re.finditer(r'(?<![가-힣] )(?<![가-힣])제(\d+)조(의\d+)?(?=[(제를 ]|$)', text):
            c = f"원자력안전법 제{m.group(1)}조{m.group(2) or ''}"
            if c not in got:
                got.append(c)
    for m in CITE.finditer(text):
        c = f"{law_of(m.group(1))} 제{m.group(2)}조" + (re.sub(r'\s', '', m.group(3)) if m.group(3) else '')
        if c not in got:
            got.append(c)
    return got


PUBLISHED = '2022-10-31'      # 개정 6판 발행 2022년 10월(판권 쪽) — 이 뒤의 개정은 지침에 반영되지 않았다
LAWS = f'{ROOT}/data/chunks/law_chunk_versions.jsonl'


def law_status(today, published=PUBLISHED):
    """(법령명, 조) → {'amended': 발간 뒤 마지막 개정일, 'upcoming': 시행예정 변경일}.
    법령(law): 현행 판본 본문의 <개정 …> 꼬리표 기준 — 조 단위로 안다.
    고시(admin_rule): 조문에 꼬리표가 없다. 현행 판본의 발령일이 발간 뒤면 '고시가 개정됐다'까지만 안다
    (어느 조가 바뀌었는지는 모른다) → 'whole': True 를 달아 "개정 의심 — 확인 필요"로 표시한다."""
    cur, up, rule = {}, {}, {}
    for line in open(LAWS, encoding='utf-8'):
        d = json.loads(line)
        m = d['metadata']
        if m.get('document_type') not in ('law', 'admin_rule'):
            continue
        k = (m['law_title'], m['article'])
        if d['effective_from'] <= today and (d['effective_to'] is None or d['effective_to'] > today):
            cur.setdefault(k, []).append(d['content'])
            if m['document_type'] == 'admin_rule':
                rule[k] = max(str(m.get('promulgate_date') or ''), d['effective_from']) if m.get('status') != '제정' else ''
            if d['effective_to']:
                up[k] = min(up.get(k, '9999'), d['effective_to'])
        elif d['effective_from'] > today:
            up[k] = min(up.get(k, '9999'), d['effective_from'])
    out = {}
    for k, bodies in cur.items():
        tags = ' '.join(t for b in bodies for t in re.findall(r'<(?:개정|신설|본조신설|전문개정)[^>]*>', b))
        ds = [f'{y}-{int(mo):02d}-{int(dd):02d}' for y, mo, dd in re.findall(r'(20\d\d)\.\s?(\d+)\.\s?(\d+)', tags)]
        last = max(ds, default='')
        whole = False
        if k in rule and not ds:
            last, whole = rule[k], True
        if last > published or k in up:
            out[k] = {'amended': last if last > published else None, 'upcoming': up.get(k)}
            if whole and last > published:
                out[k]['whole'] = True
    return out, set(cur)


PUBS = f'{ROOT}/data/guides/pubs'
ANY_CITE = re.compile(r'「?([가-힣][가-힣 ·ㆍ]*?(?:법 시행령|법 시행규칙|법|규정|기준))」?\s*제\s?(\d+)조(의\s?\d+)?')


def pub_rows(today):
    """KINS 이용자지원간행물(짧은 지침·안내자료) → 청크. data/guides/pubs/<이름>/{meta.json, pages/pNNN.md}.
    수검 가이드와 달리 조문 번호를 적지 않는 자료가 많다 — 기대는 조문은 meta.json 의 basis 에 사람이 지정한다.
    쪼개는 단위는 '## ' 제목. 짧은 조각은 앞 조각에 붙인다. part 는 비운다(수검 가이드의 편 거르기와 겹치지 않게)."""
    rows = []
    for meta_path in sorted(glob.glob(f'{PUBS}/*/meta.json')):
        meta = json.load(open(meta_path, encoding='utf-8'))
        # law_as_of: 자료가 반영한 법령 기준일. 개정을 설명하는 안내문은 배포일이 시행일보다 앞선다 —
        # 배포일로 견주면 자료가 설명하는 바로 그 개정이 '배포 뒤 개정'으로 잘못 잡힌다.
        status, known = law_status(today, meta.get('law_as_of') or meta['published'])
        secs, cur = [], None
        for pg in sorted(glob.glob(f'{os.path.dirname(meta_path)}/pages/p*.md')):
            n = int(re.search(r'p(\d+)\.md$', pg).group(1))
            for raw in open(pg, encoding='utf-8').read().split('\n'):
                if raw.startswith('<!--') or raw.startswith('# '):     # 쪽 표시·전사 주석·문서 제목
                    continue
                h = re.match(r'^##\s+(.*)$', raw)
                if h:
                    cur = {'sec': h.group(1).strip(), 'lines': [], 'pages': [n]}
                    secs.append(cur)
                elif cur is None:
                    continue                 # 첫 제목 앞(문서 제목·작성 부서 줄)은 버린다
                else:
                    cur['lines'].append(raw + '\n')
                    if n not in cur['pages']:
                        cur['pages'].append(n)
        merged = []
        for c in secs:
            body = ''.join(c['lines']).strip()
            if not body:
                continue
            if merged and len(body) < MIN:
                merged[-1]['lines'] += [f"\n{c['sec']}\n"] + c['lines']
                merged[-1]['sec'] += f" · {c['sec']}"
                merged[-1]['pages'] += [p for p in c['pages'] if p not in merged[-1]['pages']]
            else:
                merged.append(c)
        basis = [b['cite'] for b in meta.get('basis', [])]
        for i, c in enumerate(merged, 1):
            body = re.sub(r'\n{3,}', '\n\n', ''.join(c['lines'])).strip()
            cs = list(basis)
            for m in ANY_CITE.finditer(body):
                x = f"{m.group(1).strip()} 제{m.group(2)}조" + (re.sub(r'\s', '', m.group(3)) if m.group(3) else '')
                if x not in cs and (x.rsplit(' ', 1)[0], x.rsplit(' ', 1)[1]) in known:
                    cs.append(x)
            changed = []
            for c_ in cs:
                law, art = c_.rsplit(' ', 1)
                if (law, art) not in known:
                    changed.append({'cite': c_, 'amended': None, 'upcoming': None, 'gone': True})
                elif (law, art) in status:
                    changed.append({'cite': c_, **status[(law, art)]})
            pages = f"{c['pages'][0]}" + (f"~{c['pages'][-1]}" if len(c['pages']) > 1 else '')
            rows.append({
                'chunk_id': f"{meta['guide_id']}#{i:02d}", 'effective_from': meta['published'], 'effective_to': None,
                'content': f"「{meta['title']}」 {c['sec']} (p.{pages})\n\n{body}",
                'metadata': {'document_type': 'guide', 'guide_id': meta['guide_id'], 'law_title': meta['title'], 'short': meta.get('short', meta['title']),
                             'publisher': meta['publisher'], 'edition': meta['edition'], 'binding': False,
                             'published': meta['published'], 'published_label': meta['published_label'],
                             'part': '', 'chapter': '', 'section': c['sec'], 'subsection': '',
                             'pdf_pages': c['pages'], 'printed_pages': pages, 'cites': cs, 'cites_changed': changed,
                             'basis': meta.get('basis', [])}})
    return rows


PREP = f'{ROOT}/data/guides/prep/items.json'
FINDINGS = f'{ROOT}/data/guides/findings'
PREP_CITE = re.compile(r'([가-힣][가-힣 ·ㆍ]*?(?:법 시행령|법 시행규칙|법|규정|기준|규칙))(?:\([^)]*\))?\s*제\s?(\d+)조(의\s?\d+)?')
PREP_SKIP = ('판매분야', '생산분야')       # 챗봇 이용자는 병원(RI등 허가사용자) — 판매·생산 전용 항목은 넣지 않는다


def prep_rows(today):
    """회원 앱의 수검 준비 항목(사본 data/guides/prep/items.json) + KINS 방사선안전공지의 지적·권고 사례
    (data/guides/findings/*.json) → 항목 하나에 조각 하나. 답을 생성하는 자료가 아니라 「관련 수검 준비 항목」
    카드로 원문 그대로 보인다(document_type='prep' — 지침 답 검색에서는 뺀다). 사례의 관련근거 조문이
    공지 배포 뒤 개정됐으면 사례마다 changed 에 적는다(법령 이름은 띄어쓰기를 무시하고 맞춘다 — 못 맞추면 표시하지 않는다)."""
    if not os.path.exists(PREP):
        return []
    items = [i for i in json.load(open(PREP, encoding='utf-8'))['items'] if i['category'] not in PREP_SKIP]
    slugs = {i['slug'] for i in items}
    by_item, terms = {}, {}     # terms: 사례별 검색용 낱말(원문이 아니라 화면에 내보내지 않는다)
    for fp in sorted(glob.glob(f'{FINDINGS}/*.json'), reverse=True):        # 최근 공지가 앞에 오게
        src = json.load(open(fp, encoding='utf-8'))
        status, known = law_status(today, src['published'])
        nospace = {(re.sub(r'\s', '', k[0]), k[1]): k for k in known}
        for c in src['cases']:
            changed = []
            # '동법 시행령'·'동 법' 은 이 공지들에서 원자력안전법을 가리킨다
            for m in PREP_CITE.finditer(re.sub(r'동\s?법', '원자력안전법', c.get('basis', ''))):
                k = nospace.get((re.sub(r'\s', '', m.group(1)), f"제{m.group(2)}조" + (re.sub(r'\s', '', m.group(3)) if m.group(3) else '')))
                if k and k in status and f'{k[0]} {k[1]}' not in [x['cite'] for x in changed]:
                    changed.append({'cite': f'{k[0]} {k[1]}', **status[k]})
            case = {'id': c['id'], 'kind': c['kind'], 'year': c.get('year', src['inspection_year']), 'category': c['category'], 'title': c['title'],
                    'text': c['text'], 'basis': c.get('basis', ''), 'lesson': c.get('lesson', ''), 'changed': changed,
                    'source': src['short'], 'source_title': src['title'], 'published': src['published']}
            terms[c['id']] = c.get('terms', '')
            for s in c['items']:
                if s not in slugs:
                    sys.exit(f"지적 사례 {c['id']} 가 가리키는 수검 준비 항목이 없음: {s}")
                by_item.setdefault(s, []).append(case)
    rows, seen = [], set()
    meta = lambda extra: {'document_type': 'prep', 'guide_id': 'radsafety-prep', 'law_title': 'RadSafety 수검 준비 목록',   # noqa: E731
                          'publisher': 'RadSafety', 'binding': False, 'part': '', 'cites': [], 'cites_changed': [], **extra}
    for i in items:
        cases = by_item.get(i['slug'], [])
        topics = [t if len(t) <= 140 else t[:140] + '…' for t in i['topics']]
        card = {'slug': i['slug'], 'title': i['title'], 'category': i['category'], 'url': i['url'], 'docs': i['docs']}
        # 항목 조각: 제목·준비 서류·점검 주제. 내용이 제목뿐인 항목은 넣지 않는다(짧은 글은 아무 질문에나 가깝게 나온다).
        if i['docs'] or topics:
            parts = [f"수검 준비 항목: {i['title']}" + (f" ({i['category']})" if i['category'] else '')]
            if i['docs']:
                parts.append('준비 서류\n' + '\n'.join(f'- {d}' for d in i['docs']))
            if topics:
                parts.append('점검 주제\n' + '\n'.join(f'- {t}' for t in topics))
            rows.append({'chunk_id': f"radsafety-prep#{i['slug']}", 'effective_from': '2022-01-01', 'effective_to': None,
                         'content': '\n\n'.join(parts), 'metadata': meta({**card, 'topics': topics, 'cases': cases})})
        # 사례 조각: 사례 하나에 하나(여러 항목에 걸친 사례는 첫 항목에 단다) — 항목 글에 섞으면 검색이 흐려진다.
        # 머리말에 '정기검사'를 넣지 않는다 — 모든 사례가 '정기검사 ○○' 질문에 가깝게 나온다(2026-12-04 측정).
        for c in cases:
            if c['id'] in seen:
                continue
            seen.add(c['id'])
            rows.append({'chunk_id': f"radsafety-prep#case-{c['id']}", 'effective_from': c['published'], 'effective_to': None,
                         'content': f"{c['kind']} 사례 — {c['title']}" + (f"\n찾는 말: {terms[c['id']]}" if terms.get(c['id']) else '')
                                    + f"\n\n{c['text']}\n\n교훈: {c['lesson']}\n\n관련 수검 준비 항목: {i['title']}",
                         'metadata': meta({**card, 'topics': [], 'cases': [c], 'case_id': c['id']})})
    return rows


SOS = f'{ROOT}/data/guides/sos/items.json'
# 규제해석 SOS 를 표에 올릴지. 카드 전용 검색 함수(sql/003_lawbot_card_match.sql)가 DB 에 적용된 뒤에만 True —
# 그 전에 올리면 lawbot_guide_match 가 돌려주는 10행을 SOS 가 차지해 지침 답이 밀려난다.
SOS_LIVE = True


def sos_rows(today):
    """RASIS 방사선규제해석 SOS(원자력안전위원회 유권해석 사례) → 글 하나에 조각 하나(document_type='sos').
    답으로 다시 쓰지 않고 「관련 규제해석」 카드로 원문 그대로 보인다. 검색 글 = 제목 + 간략설명(없으면 법령해석 앞부분).
    해석은 공개 당시 법령 기준이다 — 본문·관련규정이 든 조문이 공개일 뒤 바뀌었으면 changed 에 적는다."""
    if not os.path.exists(SOS):
        return []
    src = json.load(open(SOS, encoding='utf-8'))
    cache, rows = {}, []
    for i in src['items']:
        if i['published'] not in cache:
            status, known = law_status(today, i['published'])
            cache[i['published']] = (status, {(re.sub(r'\s', '', k[0]), k[1]): k for k in known})
        status, nospace = cache[i['published']]
        changed = []
        for m in PREP_CITE.finditer(re.sub(r'[‘’“”「」\'"]', '', re.sub(r'동\s?법', '원자력안전법', i['refs'] + '\n' + i['interpretation']))):
            k = nospace.get((re.sub(r'\s', '', m.group(1)), f"제{m.group(2)}조" + (re.sub(r'\s', '', m.group(3)) if m.group(3) else '')))
            if k and k in status and f'{k[0]} {k[1]}' not in [x['cite'] for x in changed]:
                changed.append({'cite': f'{k[0]} {k[1]}', **status[k]})
        lead = i['summary'] or i['interpretation'][:400]
        rows.append({
            'chunk_id': f"kins-sos#{i['mng_no']}", 'effective_from': i['published'], 'effective_to': None,
            'content': f"규제해석 SOS {i['mng_no']} ({' · '.join([i['category']] + i['keywords'])})\n질의: {i['title']}\n\n{lead}",
            'metadata': {'document_type': 'sos', 'guide_id': 'kins-sos', 'law_title': '방사선규제해석 SOS', 'publisher': '원자력안전위원회(KINS 공개)',
                         'binding': False, 'part': '', 'mng_no': i['mng_no'], 'title': i['title'], 'published': i['published'],
                         'category': i['category'], 'keywords': i['keywords'], 'summary': i['summary'],
                         'interpretation': i['interpretation'], 'refs': i['refs'], 'url': src['url'],
                         'changed': changed, 'cites': [], 'cites_changed': []}})
    return rows


ART = re.compile(r'제\s?(\d+)조(의\s?\d+)?(?:\s?\(([^()]{2,40})\))?')
_nt = lambda s: re.sub(r'[\s·ㆍ,.]', '', s or '')   # noqa: E731
RENUM = f'{ROOT}/data/guides/renumbered.json'   # 확인된 조문 번호 이동표(법령 부칙으로 시행일까지 확인한 것)
MOVED_MIN = 2          # 같은 이동을 가리키는 자료가 이만큼은 있어야 믿는다(한 곳뿐이면 원문의 오타일 수 있다)


def mark_moved(rows, today):
    """조문 번호 이동 표시. 법 개정으로 조문이 끼어들면 번호가 밀린다(예: 원자력안전법 제53조의2 방사선안전관리자 →
    2026-11-20 제53조의3, 제53조의2 는 다른 내용의 새 조문). 옛 번호는 현행법에 '있고' 개정 꼬리표도 없어 개정 대조로는 못 잡는다.
    잡는 법: 자료가 "제53조의2(방사선안전관리자)"처럼 조문 제목을 함께 적었는데 현행 그 번호의 제목이 다르고,
    같은 법령에 그 제목의 조문이 꼭 하나 있으면 그리로 옮겨 간 것으로 본다. 원문 오타(제53조를 제59조로 적은 것 등)를
    이동으로 잘못 읽지 않도록 서로 다른 자료 MOVED_MIN 곳 이상이 같은 이동을 가리킬 때만 받아들인다.
    그렇게 알게 된 (법령, 옛 번호)는 증거가 나온 가장 늦은 날짜까지의 자료에서 번호만 적은 인용에도 적용한다.
    법령 이름은 같은 줄에서 그 조문 앞에 가장 가까이 적힌 것("…시행령 제82조의3(…), 제84조(…)"의 제84조도 시행령)."""
    titles, by_title = {}, {}
    for line in open(LAWS, encoding='utf-8'):
        d = json.loads(line)
        m = d['metadata']
        if m.get('document_type') in ('law', 'admin_rule') and d['effective_from'] <= today and (d['effective_to'] is None or d['effective_to'] > today):
            titles[(m['law_title'], m['article'])] = m.get('article_title') or ''
    for (law, art), ti in titles.items():
        if ti:
            by_title.setdefault((law, _nt(ti)), set()).add(art)
    names = sorted({l for l, _ in titles}, key=len, reverse=True)
    name_re = re.compile('|'.join(r'\s?'.join(map(re.escape, re.sub(r'\s', '', n))) for n in names))
    by_ns = {_nt(n): n for n in names}

    def cited(text, default=None):
        """글에 적힌 조문 → [(법령, 조, 제목 또는 None)]. 법령을 알 수 없는 조문은 버린다(default 가 있으면 그것으로)."""
        out = []
        for line in re.sub(r'[‘’“”「」\'"`]', '', re.sub(r'동\s?법', '원자력안전법', text)).split('\n'):
            spans = [(m.end(), by_ns[_nt(m.group(0))]) for m in name_re.finditer(line)]
            for m in ART.finditer(line):
                law = next((n for e, n in reversed(spans) if e <= m.start()), default)
                if law:
                    out.append((law, f"제{m.group(1)}조" + (re.sub(r'\s', '', m.group(2)) if m.group(2) else ''), (m.group(3) or '').strip() or None))
        return out

    def texts(r):
        """(글, 날짜, 표시를 적을 목록, 법령 이름이 없는 조문을 볼 법령) — 조각 종류마다 자리가 다르다."""
        m = r['metadata']
        if m['document_type'] == 'sos':
            return [(m['refs'] + '\n' + m['interpretation'], m['published'], m['changed'], None)]
        if m['document_type'] == 'prep':
            return [(c['basis'] + '\n' + c['text'], c['published'], c['changed'], None) for c in m['cases']]
        # 수검 가이드의 행정처분 장은 "제53조의2(…)"처럼 법 이름 없이 적는다 — 원자력안전법 조문이다(cites(bare=True) 와 같은 용례)
        return [(r['content'], m.get('published') or PUBLISHED, m['cites_changed'],
                 '원자력안전법' if '위반에 따른 행정처분' in (m.get('chapter') or '') else None)]

    ev = {}                                      # (법령, 옛 번호, 새 번호, 제목) → {증거가 나온 조각}, 가장 늦은 날짜
    for r in rows:
        for text, pub, _, default in texts(r):
            for law, art, ti in cited(text, default):
                cur, cand = titles.get((law, art)), by_title.get((law, _nt(ti)), set()) if ti else set()
                if not ti or not cur or _nt(cur) == _nt(ti) or len(cand) != 1 or art in cand:
                    continue
                e = ev.setdefault((law, art, next(iter(cand)), ti), {'who': set(), 'until': pub})
                e['who'].add(r['chunk_id'].split('#case-')[0] if r['metadata']['document_type'] == 'prep' else r['chunk_id'])
                e['until'] = max(e['until'], pub)
    # 확인된 이동표가 먼저다 — 시행일 전에 나온 자료가 옛 번호를 쓰면 번호만 적었어도 표시한다(제목 대조는 표에 없는 것만)
    table = {(x['law'], x['old']): x for x in json.load(open(RENUM, encoding='utf-8'))['items']} if os.path.exists(RENUM) else {}
    for (law, old), x in table.items():
        if titles.get((law, x['new'])) is None:
            sys.exit(f"조문 번호 이동표의 새 번호가 현행 법령에 없음: {law} {x['new']}")
    found, weak = {}, []
    for (law, art, new, ti), e in sorted(ev.items(), key=lambda kv: -len(kv[1]['who'])):
        if (law, art) in table:
            continue
        if len(e['who']) >= MOVED_MIN and (law, art) not in found:
            found[(law, art)] = {'new': new, 'title': ti, 'until': e['until'], 'n': len(e['who'])}
        elif (law, art) not in found:
            weak.append(f'{law} {art}({ti})→{new} [{", ".join(sorted(e["who"]))}]')
    n, cache = 0, {}
    for r in rows:
        for text, pub, changed, default in texts(r):
            here = {(l, a) for l, a, _ in cited(text, default)}
            for (law, art), x in table.items():
                if pub >= x['effective'] or (law, art) not in here:
                    continue
                if pub not in cache:
                    cache[pub] = law_status(today, pub)[0]
                st = cache[pub].get((law, x['new']), {'amended': None, 'upcoming': None})
                changed[:] = [c for c in changed if c['cite'] != f'{law} {art}'] + [
                    {'cite': f'{law} {art}', **st, 'moved': x['new'], 'moved_title': x['title'], 'moved_date': x['effective']}]
                n += 1
            for (law, art), f in found.items():
                if pub > f['until'] or (law, art) not in here:
                    continue
                if pub not in cache:
                    cache[pub] = law_status(today, pub)[0]
                st = cache[pub].get((law, f['new']), {'amended': None, 'upcoming': None})
                changed[:] = [x for x in changed if x['cite'] != f'{law} {art}'] + [{'cite': f'{law} {art}', **st, 'moved': f['new'], 'moved_title': f['title']}]
                n += 1
    for (law, old), x in table.items():
        found[(law, old)] = {'new': x['new'], 'title': x['title'], 'until': x['effective'], 'n': '표'}
    return found, n, weak


def main():
    import datetime
    # 한국 날짜 기준(CI 는 UTC 로 돈다 — 시행일 0시 경계에서 하루 어긋나지 않게)
    kst = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()
    today = next((a.split('=', 1)[1] for a in sys.argv if a.startswith('--today=')), kst)   # --today 는 시험용
    out_path = next((a.split('=', 1)[1] for a in sys.argv if a.startswith('--out=')), OUT)
    status, known = law_status(today)
    unknown = set()
    chunks, cur = [], None
    path = {'part': '', 'chap': '', 'sec': '', 'sub': '', 'sub2': ''}

    def flush():
        nonlocal cur
        if cur and ''.join(cur['lines']).strip():
            chunks.append(cur)
        cur = None

    def start(page):
        nonlocal cur
        flush()
        cur = {'path': dict(path), 'lines': [], 'pages': [page]}

    for part_from, part_to, part in PARTS:
        path.update(part=part, chap='', sec='', sub='', sub2='')
        for n in range(part_from, part_to + 1):
            for raw in open(f'{PAGES}/p{n:03d}.md', encoding='utf-8').read().split('\n'):
                if raw.startswith('<!-- page') or raw.strip() == '[빈 쪽]':
                    continue
                head = re.match(r'^#{1,4}\s+(.*)$', raw)
                t = re.sub(r'\*\*', '', head.group(1)).strip() if head else None
                if t and ROMAN.match(t):
                    path.update(chap=t, sec='', sub='', sub2='')
                    start(n)
                elif t and NUM.match(t):
                    path.update(sec=t, sub='', sub2='')
                    start(n)
                elif t and SUB.match(t):
                    path.update(sub=t, sub2='')
                    start(n)
                elif t:                      # 그 밖의 제목(수검근거·원자력안전법·수검 준비 자료 등)
                    path.update(sub2=re.sub(r'\s+', ' ', t) if len(t) > 9 else t.replace(' ', ''))   # 분야(가. 나.) 아래에 둔다
                    start(n)
                else:
                    if cur is None:
                        start(n)
                    if re.match(r'^(○ |[①-⑳] )', raw) and sum(len(x) for x in cur['lines']) > MAX * 0.6:
                        start(n)             # 긴 절은 '○' 항목·①② 표 제목 경계에서 나눈다
                    elif raw.startswith('- ') and sum(len(x) for x in cur['lines']) > MAX * 1.1:
                        start(n)             # '○' 가 없는 긴 절은 맨 앞 '-' 항목에서
                    cur['lines'].append(raw + '\n')
                    if n not in cur['pages']:
                        cur['pages'].append(n)
    flush()

    # 짧은 조각은 같은 절의 앞 조각에 붙인다
    merged = []
    for c in chunks:
        body = ''.join(c['lines']).strip()
        if merged and len(body) < MIN and merged[-1]['path'] == c['path']:
            merged[-1]['lines'] += ['\n'] + c['lines']
            merged[-1]['pages'] += [p for p in c['pages'] if p not in merged[-1]['pages']]
        else:
            merged.append(c)

    seen, rows = {}, []
    for c in merged:
        p = c['path']
        body = re.sub(r'\n{3,}', '\n\n', ''.join(c['lines'])).strip()
        crumbs = [x for x in (p['part'], p['chap'], p['sec'], p['sub'], p['sub2']) if x]
        key = 'kins2022#' + '/'.join(re.sub(r'[^0-9A-Za-z가-힣ⅠⅡⅢⅣ]', '', x)[:14] for x in crumbs[:1] + crumbs[1:])
        seen[key] = seen.get(key, 0) + 1
        cid = key if seen[key] == 1 else f'{key}_p{seen[key]}'
        cs = cites(body, bare='위반에 따른 행정처분' in p['chap'])
        changed = []
        for c_ in cs:
            law, art = c_.rsplit(' ', 1)
            if (law, art) not in known:
                unknown.add(c_)      # 현행 법령에 그 조가 없다 — 삭제·이동. 가장 큰 변경이라 표시에 넣는다
                changed.append({'cite': c_, 'amended': None, 'upcoming': None, 'gone': True})
            elif (law, art) in status:
                changed.append({'cite': c_, **status[(law, art)]})
        printed = f"{c['pages'][0] - 6}" + (f"~{c['pages'][-1] - 6}" if len(c['pages']) > 1 else '')
        rows.append({
            'chunk_id': cid, 'effective_from': '2022-01-01', 'effective_to': None,
            'content': f"「{GUIDE}」 {' > '.join(crumbs)} (p.{printed})\n\n{body}",
            'metadata': {'document_type': 'guide', 'guide_id': 'kins2022', 'law_title': GUIDE,
                         'publisher': '한국원자력안전기술원(KINS)', 'edition': '2022', 'binding': False,
                         'part': p['part'], 'chapter': p['chap'], 'section': p['sec'], 'subsection': ' > '.join(x for x in (p['sub'], p['sub2']) if x),
                         'pdf_pages': c['pages'], 'printed_pages': printed, 'cites': cs, 'cites_changed': changed}})
    pubs = pub_rows(today)
    rows += pubs
    prep = prep_rows(today)
    rows += prep
    sos = sos_rows(today)
    if SOS_LIVE or '--with-sos' in sys.argv:
        rows += sos
    moved, moved_n, moved_weak = mark_moved(rows, today)
    ids = [r['chunk_id'] for r in rows]
    if len(ids) != len(set(ids)):
        sys.exit('chunk_id 중복 — 산출하지 않음')
    with open(out_path, 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    src = sum(len(re.sub(r'\s', '', open(x, encoding='utf-8').read())) for x in glob.glob(f'{PAGES}/p*.md'))
    out = sum(len(re.sub(r'\s', '', ''.join(c['lines']))) for c in merged)
    print(f'청크 {len(rows)} · 본문 {out:,}자(공백 제외) / 전사본 전체 {src:,}자 · 최장 {max(len(r["content"]) for r in rows)} · 최단 {min(len(r["content"]) for r in rows)}')
    print(f'인용 조문 중 발간(2022-10) 뒤 개정·변경예정이 있는 청크 {sum(bool(r["metadata"]["cites_changed"]) for r in rows)} · 현행 법령에서 못 찾은 인용(삭제·이동) {sorted(unknown)}')
    if pubs:
        print(f'간행물 청크 {len(pubs)} ({len({r["metadata"]["guide_id"] for r in pubs})}종) · 기대는 조문이 발간 뒤 개정·변경예정인 청크 {sum(bool(r["metadata"]["cites_changed"]) for r in pubs)}'
              f' · 현행에 없는 조문 {sorted({c["cite"] for r in pubs for c in r["metadata"]["cites_changed"] if c.get("gone")})}')
    if prep:
        case_rows = [r for r in prep if r['metadata'].get('case_id')]
        print(f'수검 준비 청크 {len(prep)} (항목 {len(prep) - len(case_rows)} · 지적·권고 사례 {len(case_rows)})'
              f' · 근거 조문이 공지 뒤 바뀌었거나 바뀔 예정인 사례 {sum(bool(r["metadata"]["cases"][0]["changed"]) for r in case_rows)}')
    if sos:
        print(f'규제해석 SOS 청크 {len(sos)} ({"표에 올림" if SOS_LIVE or "--with-sos" in sys.argv else "대기 — SOS_LIVE=False"})'
              f' · 관련 조문이 공개 뒤 바뀌었거나 바뀔 예정인 글 {sum(bool(r["metadata"]["changed"]) for r in sos)}')
    if moved:
        print('조문 번호 이동 ' + ', '.join(f"{l} {a}→{f['new']}({f['title']}, 증거 {f['n']}곳, ~{f['until']})" for (l, a), f in sorted(moved.items())) + f' · 표시한 곳 {moved_n}')
    if moved_weak:
        print('  이동일 수도 오타일 수도(증거 1곳 — 표시하지 않음): ' + ' / '.join(moved_weak))
    if unknown and os.environ.get('GITHUB_ACTIONS'):
        print(f'::warning::수검 가이드가 인용한 조문이 현행 법령에 없습니다: {sorted(unknown)}')
    if '-v' in sys.argv:
        for r in rows:
            print(f"{len(r['content']):5d} {r['chunk_id']}  cites={len(r['metadata']['cites'])}")


if __name__ == '__main__':
    main()
